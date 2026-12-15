#!/usr/bin/env python3
"""Nimmt eingereichte Gimbo-Bench-Ergebnisse auf (läuft in der GitHub-Action dieses Repos).

Ablauf:
  * Eingang (seit Gimbo Bench 1.2): Die App schickt Ergebnisse mit einem Klick an den Cloudflare-Worker (Ordner worker/),
    ohne Konto. Dieses Skript holt dort die Warteschlange ab (Geheimnis INBOX_KEY), prüft jedes Ergebnis wie unten,
    nimmt es auf und quittiert erst nach dem Hochladen. Entfernen geht über den geheimen Schlüssel, den nur die App kennt:
    gespeichert ist nur owner = sha256("<schlüssel>:<id>").
  * Jedes offene Issue mit Gimbo-Bench-Daten („GB1.…“) wird geprüft: Format, Testversion, jeder Punktwert wird aus
    dem Messwert nachgerechnet, Art und Bereiche müssen zusammenpassen. Gültige Ergebnisse landen in
    results/<id>.json, index.json wird neu gebaut, das Issue bekommt eine Antwort und wird geschlossen.
  * Ein Kommentar „/entfernen“ oder „/remove“ vom Verfasser (oder vom Besitzer des Repos) nimmt das Ergebnis wieder heraus.
  * Es werden immer alle offenen Issues abgearbeitet: läuft die Action mehrfach kurz hintereinander, geht nichts verloren.

Issue-Texte sind fremde Eingaben: sie werden nur hier in Python gelesen, nie in eine Shell gegeben.

In der Action:  python accept.py            (alle offenen Ergebnis-Issues und Entfernen-Wünsche abarbeiten)
                python accept.py markieren  (bei einem Kommentar: „/entfernen“ als Label vormerken)
Ohne GitHub (zum Testen):  python accept.py --offline <datei-mit-issue-text> [--user name]
"""
import base64, datetime as dt, gzip, hashlib, hmac, json, math, os, re, subprocess, sys, time, urllib.error, urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
RESULTS = os.path.join(ROOT, 'results')
INDEX = os.path.join(ROOT, 'index.json')
SCORING = json.load(open(os.path.join(ROOT, 'tools', 'scoring.json'), encoding='utf-8'))
CONFIG = json.load(open(os.path.join(ROOT, 'tools', 'config.json'), encoding='utf-8'))

BLOB = re.compile(r'GB1\.([A-Za-z0-9_-]{20,})')
KINDS = {'all': {'Cpu', 'Gpu', 'Memory', 'Disk'}, 'cpu': {'Cpu'}, 'gpu': {'Gpu'}, 'mem': {'Memory'}, 'disk': {'Disk'}}
PREFIX = {'cpu.': 'Cpu', 'gpu.': 'Gpu', 'mem.': 'Memory', 'disk.': 'Disk'}
# \Z statt $: $ ließe in Python einen Zeilenumbruch am Ende durch (Kennung „…\n“ wäre neu und ein ungültiger Dateiname)
GUID = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z')
REMOVE = {'/entfernen', '/remove'}
GONE = os.path.join(ROOT, 'removed.json')  # Kennungen entfernter Ergebnisse: sie sind öffentlich und dürfen nicht neu eingereicht werden


class Rejected(Exception):
    """Ergebnis nicht aufgenommen; der Text geht zweisprachig als Antwort ins Issue."""

    def __init__(self, de, en):
        super().__init__(en)
        self.de, self.en = de, en


# ---------------------------------------------------------------------------------------------- Prüfen

def decode(body):
    m = BLOB.search(body or '')
    if not m:
        raise Rejected('Keine Gimbo-Bench-Daten gefunden. Bitte das Ergebnis direkt aus Gimbo Bench teilen (Ergebnisse → Online teilen).',
                       'No Gimbo Bench data found. Please share the result straight from Gimbo Bench (Results → Share online).')
    raw = m.group(1)
    if len(raw) > 200_000:
        raise Rejected('Die Daten sind zu groß.', 'The data is too large.')
    try:
        packed = base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4))
        with gzip.GzipFile(fileobj=__import__('io').BytesIO(packed)) as f:
            text = f.read(2_000_001)
        if len(text) > 2_000_000:
            raise ValueError('too large')
        obj = json.loads(text.decode('utf-8'))
        # einzelne Ersatzzeichen („\ud800“) lassen sich nicht als UTF-8 speichern: sonst stürzte store() ab und hielte den Eingang 14 Tage auf
        json.dumps(obj, ensure_ascii=False).encode('utf-8')
        return obj
    except Exception:
        raise Rejected('Die Daten sind beschädigt (beim Kopieren abgeschnitten?). Bitte noch einmal aus Gimbo Bench teilen.',
                       'The data is damaged (cut off while copying?). Please share again from Gimbo Bench.')


def cut(v, n):
    return v[:n] if isinstance(v, str) else ''


def safe(v, n=60):
    """Fremder Text für Antworten und das öffentliche Protokoll: keine Zeilenumbrüche, kein @ oder Markdown."""
    return re.sub(r'[^\w.-]', '_', cut(v, n))


def items_of(v):
    return v if isinstance(v, list) else []


def num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def geomean(values):
    vals = [v for v in values if v > 0]
    return math.exp(sum(math.log(v) for v in vals) / len(vals)) if vals else 0.0


def check(run):
    """Prüft ein Ergebnis und gibt eine bereinigte Fassung zurück (nur bekannte Felder, Texte gekürzt)."""
    try:
        return _check(run)
    except Rejected:
        raise
    except Exception:
        # fremde Daten mit unerwarteten Typen: ablehnen statt den ganzen Lauf (und damit jeden weiteren) abbrechen
        raise Rejected('Unbekanntes Format.', 'Unknown format.')


def _check(run):
    if not isinstance(run, dict):
        raise Rejected('Unbekanntes Format.', 'Unknown format.')
    rid = run.get('Id')
    if not isinstance(rid, str) or not GUID.match(rid) or rid.strip('0-') == '':
        raise Rejected('Dem Ergebnis fehlt seine Kennung.', 'The result has no ID.')
    tv = run.get('TestVersion')
    refs = SCORING['versions'].get(str(tv)) if isinstance(tv, int) else None
    if refs is None:
        raise Rejected(f'Testversion {tv} wird hier (noch) nicht angenommen. Bitte Gimbo Bench aktualisieren und neu messen.',
                       f'Test version {tv} is not accepted here (yet). Please update Gimbo Bench and measure again.')
    # ab Testversion 3 meldet Gimbo Bench, ob mit den Standard-Messeinstellungen gemessen wurde (kürzer gäbe zu viele Punkte)
    if tv >= 3 and run.get('StandardSettings') is not True:
        raise Rejected('Gemessen mit verkürzten Einstellungen. Für die Online-Liste bitte mit den Standardwerten messen.',
                       'Measured with shortened settings. For the online list please measure with the default values.')
    kind = run.get('Kind')
    if not isinstance(kind, str) or kind not in KINDS:
        raise Rejected('Unbekannte Art von Test.', 'Unknown kind of test.')
    when = run.get('When')
    try:
        stamp = dt.datetime.fromisoformat(str(when)[:19])
    except Exception:
        raise Rejected('Das Datum der Messung fehlt.', 'The date of the measurement is missing.')
    if stamp > dt.datetime.now() + dt.timedelta(days=2) or stamp.year < 2026:
        raise Rejected('Das Datum der Messung ist nicht plausibel.', 'The date of the measurement is not plausible.')

    tests = run.get('Tests')
    if not isinstance(tests, list) or not 1 <= len(tests) <= 60:
        raise Rejected('Das Ergebnis enthält keine Tests.', 'The result contains no tests.')
    clean_tests, seen = [], set()
    base = SCORING['base']
    for t in tests:
        if not isinstance(t, dict):
            raise Rejected('Unbekanntes Format.', 'Unknown format.')
        tid = t.get('Id')
        if not isinstance(tid, str) or tid not in refs or tid in seen:
            raise Rejected(f'Unbekannter oder doppelter Test: {safe(tid)}', f'Unknown or duplicate test: {safe(tid)}')
        seen.add(tid)
        cat = next(c for p, c in PREFIX.items() if tid.startswith(p))
        if t.get('Category') != cat:
            raise Rejected(f'Test {tid} steht im falschen Bereich.', f'Test {tid} is in the wrong area.')
        metrics = t.get('Metrics')
        if not isinstance(metrics, list) or not metrics or not isinstance(metrics[0], dict):
            raise Rejected(f'Test {tid} hat keinen Messwert.', f'Test {tid} has no measured value.')
        value, score = num(metrics[0].get('Value')), num(t.get('Score'))
        if value is None or value <= 0 or score is None or score <= 0:
            raise Rejected(f'Test {tid} hat keinen gültigen Messwert.', f'Test {tid} has no valid measured value.')
        ref = refs[tid]
        expect = base * ref / value if tid in SCORING['lowerIsBetter'] else base * value / ref
        if abs(score / expect - 1) > 0.002:
            raise Rejected(f'Die Punkte von Test {tid} passen nicht zum Messwert.', f'The points of test {tid} do not match the measured value.')
        # mehr als das 40-Fache oder weniger als ein Tausendstel des Bezugs-PCs ist kein echter PC (die App prüft dasselbe vor dem Teilen;
        # schwache Grafik im Prozessor oder eine Festplatte im 4K-Test liegen bei 100 bis 200)
        if not 10 <= score <= 400_000:
            raise Rejected(f'Der Wert von Test {tid} ist nicht plausibel.', f'The value of test {tid} is not plausible.')
        clean_metrics = []
        for m in metrics[:20]:
            if not isinstance(m, dict) or num(m.get('Value')) is None:
                continue
            clean_metrics.append({'Key': cut(m.get('Key'), 60), 'De': cut(m.get('De'), 80), 'En': cut(m.get('En'), 80),
                                  'Value': num(m.get('Value')), 'Unit': cut(m.get('Unit'), 20),
                                  'HigherIsBetter': m.get('HigherIsBetter') is not False})
        sec = num(t.get('Seconds'))
        clean_tests.append({'Id': tid, 'Category': cat, 'De': cut(t.get('De'), 120), 'En': cut(t.get('En'), 120),
                            'Score': score, 'Metrics': clean_metrics, 'Seconds': sec if sec and 0 < sec < 3600 else 0})

    cats = {t['Category'] for t in clean_tests}
    if cats != KINDS[kind]:
        raise Rejected('Die Tests passen nicht zur Art des Laufs (z. B. ein Komplett-Test ohne alle vier Bereiche).',
                       'The tests do not match the kind of run (e.g. a full benchmark without all four areas).')
    # ein Bereich zählt nur vollständig: alle Tests, die Gimbo Bench in dieser Version dafür hat
    for c in cats:
        need = {k for k in refs if next(v for p, v in PREFIX.items() if k.startswith(p)) == c}
        if not need <= seen:
            raise Rejected('Ein Bereich ist nicht vollständig gemessen.', 'One area was not measured completely.')

    # Mehrkern-Tests mit allen Threads, sonst wäre der Prozessor schlechter dargestellt, als er ist
    threads = None
    for g in items_of(run.get('Setup')):
        if isinstance(g, dict) and g.get('Key') == 'cpu':
            for r in items_of(g.get('Rows')):
                m = re.match(r'^\s*\d{1,4}\s*/\s*(\d{1,4})\s*$', str(r.get('Value', ''))) if isinstance(r, dict) and r.get('De') == 'Kerne / Threads' else None
                if m:
                    threads = int(m.group(1))
    for t in clean_tests:
        if t['Id'].startswith('cpu.') and t['Id'].endswith('.n'):
            used = next((m['Value'] for m in t['Metrics'] if m['Key'] == 'threads'), None)
            if threads and used and used < threads:
                raise Rejected(f'Die Mehrkern-Tests liefen mit {used:.0f} von {threads} Threads. Für die Online-Liste bitte mit allen Threads messen.',
                               f'The multi-core tests ran with {used:.0f} of {threads} threads. For the online list please measure with all threads.')

    setup = []
    for g in items_of(run.get('Setup'))[:40]:
        if not isinstance(g, dict):
            continue
        rows = []
        for r in items_of(g.get('Rows'))[:60]:
            if isinstance(r, dict):
                row = {'De': cut(r.get('De'), 80), 'En': cut(r.get('En'), 80), 'Value': cut(r.get('Value'), 300), 'Advanced': r.get('Advanced') is True}
                if isinstance(r.get('Section'), str):
                    row['Section'] = cut(r.get('Section'), 40)
                rows.append(row)
        if rows and cut(g.get('Key'), 20) != 'net':
            setup.append({'Key': cut(g.get('Key'), 20), 'De': cut(g.get('De'), 80), 'En': cut(g.get('En'), 80),
                          'Headline': cut(g.get('Headline'), 200), 'Rows': rows})

    return {
        'Id': rid.lower(), 'When': stamp.isoformat(), 'Kind': kind, 'AppVersion': cut(run.get('AppVersion'), 40),
        'Cpu': cut(run.get('Cpu'), 200), 'Gpu': cut(run.get('Gpu'), 200), 'Ram': cut(run.get('Ram'), 200), 'Os': cut(run.get('Os'), 200),
        'Note': '', 'TestVersion': tv, 'Setup': setup, 'Imported': True, 'Tests': clean_tests,
    }


def summary(run, meta):
    """Eine Zeile im Index: Eckdaten und Punkte, das ganze Ergebnis lädt die App erst beim Vergleichen."""
    w = SCORING['weights']
    cats = {}
    for c in w:
        s = geomean(t['Score'] for t in run['Tests'] if t['Category'] == c)
        if s > 0:
            cats[c] = s
    total = math.exp(sum(w[c] * math.log(s) for c, s in cats.items()) / sum(w[c] for c in cats)) if cats else 0
    board = next((g['Headline'] for g in run['Setup'] if g['Key'] == 'board'), '')
    return {
        'id': run['Id'], 'when': run['When'][:16], 'kind': run['Kind'], 'tv': run['TestVersion'], 'app': run['AppVersion'],
        'cpu': run['Cpu'], 'gpu': run['Gpu'], 'ram': run['Ram'], 'os': run['Os'], 'board': board,
        'total': round(total), 'cat': {c: round(s) for c, s in cats.items()},
        'user': meta['user'], 'issue': meta['issue'], 'added': meta['added'],
    }


def build_index():
    entries = []
    for name in sorted(os.listdir(RESULTS)) if os.path.isdir(RESULTS) else []:
        if name.endswith('.json'):
            data = json.load(open(os.path.join(RESULTS, name), encoding='utf-8'))
            entries.append(summary(data['run'], data['meta']))
    entries.sort(key=lambda e: e['added'], reverse=True)
    index = {'v': 1, 'api': CONFIG.get('api', ''), 'updated': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'count': len(entries), 'results': entries}
    with open(INDEX, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(index, f, ensure_ascii=False, separators=(',', ':'))
    return index


def store(run, user, issue, owner=None):
    os.makedirs(RESULTS, exist_ok=True)
    meta = {'user': user, 'issue': issue, 'added': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
    if owner:
        meta['owner'] = owner
    with open(os.path.join(RESULTS, run['Id'] + '.json'), 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'meta': meta, 'run': run}, f, ensure_ascii=False, separators=(',', ':'))
    return meta


def gone():
    try:
        return set(json.load(open(GONE, encoding='utf-8')))
    except FileNotFoundError:
        return set()


def forget(rid, known):
    """Ergebnis löschen und seine Kennung merken."""
    os.remove(os.path.join(RESULTS, rid + '.json'))
    del known[rid]
    ids = gone() | {rid}
    with open(GONE, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(sorted(ids), f)


def existing():
    """Kennung → (Benutzer, Issue, aufgenommen) aller aufgenommenen Ergebnisse."""
    out = {}
    for name in os.listdir(RESULTS) if os.path.isdir(RESULTS) else []:
        if name.endswith('.json'):
            meta = json.load(open(os.path.join(RESULTS, name), encoding='utf-8'))['meta']
            out[name[:-5]] = meta
    return out


def fmt(n):
    return f'{n:,.0f}'.replace(',', ' ')


# ---------------------------------------------------------------------------------------------- GitHub

API = 'https://api.github.com'


def gh(method, path, body=None):
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None)
    req.add_header('Authorization', 'Bearer ' + os.environ['GITHUB_TOKEN'])
    req.add_header('Accept', 'application/vnd.github+json')
    req.add_header('X-GitHub-Api-Version', '2022-11-28')
    if body is not None:
        req.add_header('Content-Type', 'application/json')
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
                return json.loads(data) if data else None
        except urllib.error.HTTPError as e:
            if e.code in (502, 503, 504) and attempt < 3:
                time.sleep(2 + attempt * 3)
                continue
            raise


def answer(repo, number, de, en, close, labels=None):
    text = f'**Deutsch:** {de}\n\n**English:** {en}'
    gh('POST', f'/repos/{repo}/issues/{number}/comments', {'body': text})
    if labels:
        gh('POST', f'/repos/{repo}/issues/{number}/labels', {'labels': labels})
    if close:
        gh('PATCH', f'/repos/{repo}/issues/{number}', {'state': 'closed', 'state_reason': 'completed' if close == 'ok' else 'not_planned'})


def git(*args):
    subprocess.run(['git', '-C', ROOT, *args], check=True)


class PushConflict(Exception):
    """Jemand hat inzwischen etwas hochgeladen: alles verwerfen und auf dem neuen Stand noch einmal."""


def publish(message):
    git('add', '-A', 'results', 'index.json', *(['removed.json'] if os.path.exists(GONE) else []))
    if subprocess.run(['git', '-C', ROOT, 'diff', '--cached', '--quiet']).returncode == 0:
        return
    git('commit', '-q', '-m', message)
    if subprocess.run(['git', '-C', ROOT, 'push', '-q']).returncode != 0:
        raise PushConflict()


def recent_count(known, user, hours=24):
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    return sum(1 for m in known.values() if m['user'] == user and dt.datetime.fromisoformat(m['added'].replace('Z', '+00:00')) > since)


def open_issues(repo):
    issues = []
    for page in range(1, 11):
        got = gh('GET', f'/repos/{repo}/issues?state=open&per_page=100&page={page}&sort=created&direction=asc')
        issues += [i for i in got if 'pull_request' not in i]
        if len(got) < 100:
            break
    return issues


def accept(repo, owner, issues, known):
    """Offene Ergebnis-Issues prüfen und gültige Ergebnisse speichern. Gibt die Antworten zurück (erst nach dem Hochladen senden)."""
    done = []
    for issue in issues:
        body, number, user = issue.get('body') or '', issue['number'], issue['user']['login']
        labels = {l['name'] for l in issue.get('labels', [])}
        if 'GB1.' not in body and 'ergebnis' not in labels:
            continue  # normale Frage oder Meldung
        if 'entfernen' in labels:
            continue  # vor der Aufnahme zurückgezogen: beantwortet und geschlossen wird es in removals()
        if CONFIG.get('freigabe') and 'freigegeben' not in labels:
            if 'wartet auf Freigabe' not in labels:
                done.append((number, 'Danke! Das Ergebnis wird aufgenommen, sobald es freigegeben ist.',
                             'Thanks! The result will be added once it has been approved.', None, ['wartet auf Freigabe'], False))
            continue
        try:
            run = check(decode(body))
            if run['Id'] in known:
                raise Rejected('Dieses Ergebnis ist schon aufgenommen.', 'This result has already been added.')
            if run['Id'] in gone():
                raise Rejected('Dieses Ergebnis wurde entfernt.', 'This result has been removed.')
            limit = int(CONFIG.get('maxProTag', 20))
            if user != owner and recent_count(known, user) >= limit:
                raise Rejected(f'Höchstens {limit} Ergebnisse pro Tag und Konto. Bitte morgen noch einmal öffnen.',
                               f'At most {limit} results per day and account. Please reopen tomorrow.')
            meta = store(run, user, number)
            known[run['Id']] = meta
            total = fmt(summary(run, meta)['total'])
            done.append((number,
                         f'Aufgenommen: {total} Punkte. In Gimbo Bench unter *Online* zu sehen, sobald die Liste neu geladen ist. Zum Entfernen hier `/entfernen` kommentieren.',
                         f'Added: {total} points. Shows up in Gimbo Bench under *Online* once the list has been reloaded. To remove it, comment `/remove` here.',
                         'ok', ['aufgenommen'], False))
        except Rejected as e:
            done.append((number, 'Nicht aufgenommen: ' + e.de, 'Not added: ' + e.en, 'no', ['abgelehnt'], False))
    return done


# ---------------------------------------------------------------------------------------------- Eingang (Worker)

HEX64 = re.compile(r'^[0-9a-f]{64}\Z')


def owner_of(secret, rid):
    """So steht der Besitzer im Ergebnis: Hash aus geheimem Schlüssel und Kennung (je Ergebnis anders, nicht verknüpfbar)."""
    return hashlib.sha256(f'{secret}:{rid}'.encode()).hexdigest()


def removal_ok(meta, item, rid):
    """Entfernen erlaubt? Der Worker rechnet den Hash schon selbst („proof“) und speichert den Schlüssel der App nicht;
    „secret“ kam von Workern vor 1.5.2 und läuft mit den alten Einträgen nach 14 Tagen aus."""
    owner = (meta or {}).get('owner')
    if not owner:
        return False
    proof, secret = item.get('proof'), item.get('secret')
    if isinstance(proof, str):
        return hmac.compare_digest(owner, proof)
    return isinstance(secret, str) and hmac.compare_digest(owner, owner_of(secret, rid))


def worker(method, path, body=None):
    api, secret = CONFIG.get('api', '').rstrip('/'), os.environ.get('INBOX_KEY', '')
    req = urllib.request.Request(api + path, method=method, data=json.dumps(body).encode() if body is not None else None)
    req.add_header('Authorization', 'Bearer ' + secret)
    req.add_header('User-Agent', 'gimbo-bench-action')
    if body is not None:
        req.add_header('Content-Type', 'application/json')
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b'null')


def inbox_items():
    """Warteschlange des Workers; leer, solange api oder INBOX_KEY fehlen (dann läuft nur der Weg über Issues)."""
    if not CONFIG.get('api', '').startswith('https://') or len(os.environ.get('INBOX_KEY', '')) < 32:
        return []
    got = worker('GET', '/eingang')
    return [i for i in (got or {}).get('items', []) if isinstance(i, dict) and isinstance(i.get('key'), str)]


def take_inbox(items, known, keep=None):
    """Eingang in der Reihenfolge des Eingangs abarbeiten (Schlüssel „q:<ms>:<id>“ bzw. „r:<ms>:<id>“), damit
    Teilen und gleich wieder Entfernen auch im selben Lauf richtig ausgehen.
    Gibt (aufgenommen, entfernt, Protokoll, abgelehnt) zurück; abgelehnt = [(Schlüssel, Zeit ms)] für Entfernen bekannter Ergebnisse
    mit falschem Schlüssel (siehe refused_plan)."""
    def when(i):
        parts = i['key'].split(':')
        return int(parts[1]) if len(parts) > 2 and parts[1].isdigit() else 0
    added, removed, log, refused = 0, 0, [], []
    for it in sorted(items, key=when):
        k = it['key']
        if k.startswith('r:'):
            rid = str(it.get('id', '')).lower()
            if rid in known and removal_ok(known[rid], it, rid):
                forget(rid, known)
                removed += 1
                log.append(f'{k}: entfernt')
            else:
                log.append(f'{k}: nicht entfernt (unbekannt oder falscher Schlüssel)')
                if rid in known:
                    refused.append((k, when(it)))
                if keep is not None and rid not in known:
                    keep.add(k)
            continue
        owner = str(it.get('owner', '')).lower()
        try:
            if not HEX64.match(owner):
                raise Rejected('Besitzer fehlt.', 'Owner missing.')
            run = check(decode(str(it.get('data', ''))))
            if run['Id'] in gone():
                raise Rejected('Dieses Ergebnis wurde entfernt.', 'This result has been removed.')
            if run['Id'] in known:
                same = hmac.compare_digest(known[run['Id']].get('owner', ''), owner)
                log.append(f'{k}: ' + ('schon aufgenommen' if same else 'abgelehnt: Kennung schon vergeben'))
                continue
            meta = store(run, '', 0, owner)
            known[run['Id']] = meta
            added += 1
            log.append(f"{k}: aufgenommen, {fmt(summary(run, meta)['total'])} Punkte")
        except Rejected as e:
            log.append(f'{k}: abgelehnt: {e.de}')
    return added, removed, log, refused


def index_updated():
    try:
        u = json.load(open(INDEX, encoding='utf-8'))['updated']
        return dt.datetime.strptime(u, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None


def refused_plan(refused, updated, now):
    """Abgelehntes Entfernen: die App erkennt das Scheitern erst an einer Liste, die mehr als 20 min nach dem Entfernen (nach ihrer Uhr)
    erneuert wurde. Dafür höchstens einmal je Stunde neu bauen (sonst könnte jeder mit öffentlichen Kennungen Commits auslösen) und die
    Aufträge bis dahin im Eingang liegen lassen, höchstens 20. Gibt (neu bauen?, liegen lassen) zurück.
    Hier 30/35 statt 20 min: ab 1.5.2 stempelt die App mit der Server-Zeit; ältere Versionen und Antworten ohne Date-Kopf nehmen die
    PC-Uhr, eine bis 10 min vorgehende passt so noch."""
    def settled(ms, upd):
        return upd is not None and upd > dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc) + dt.timedelta(minutes=30)
    open_ = [(k, ms) for k, ms in refused if not settled(ms, updated)]
    due = [k for k, ms in open_ if now >= dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc) + dt.timedelta(minutes=35)]
    rebuild = bool(due) and (updated is None or now - updated >= dt.timedelta(minutes=60))
    after = now if rebuild else updated
    return rebuild, [k for k, ms in open_ if not settled(ms, after)][:20]


def mark_removal(repo, owner, event):
    """Kommentar „/entfernen“: nur ein Label setzen. Das eigentliche Entfernen macht der Hauptlauf (immer nur einer schreibt)."""
    comment, issue = event['comment'], event['issue']
    if comment['body'].strip().lower() not in REMOVE:
        return False
    who = comment['user']['login']
    if who != issue['user']['login'] and who != owner:
        return False
    gh('POST', f'/repos/{repo}/issues/{issue["number"]}/labels', {'labels': ['entfernen']})
    return True


def removals(repo, known):
    """Issues mit Label „entfernen“: Ergebnis löschen. Gibt die Antworten zurück."""
    done = []
    for issue in gh('GET', f'/repos/{repo}/issues?state=all&labels=entfernen&per_page=100'):
        number = issue['number']
        hit = [rid for rid, m in known.items() if m['issue'] == number]
        for rid in hit:
            forget(rid, known)
        if hit:
            done.append((number, 'Entfernt. Es verschwindet aus der Liste, sobald sie neu geladen ist.',
                         'Removed. It disappears from the list once it has been reloaded.', None, ['entfernt'], True))
        elif issue.get('state') == 'open' and ('GB1.' in (issue.get('body') or '') or 'ergebnis' in {l['name'] for l in issue.get('labels', [])}):
            # noch nicht aufgenommen: gar nicht erst aufnehmen und schließen (sonst nähme es der nächste Lauf doch auf)
            done.append((number, 'Vor der Aufnahme zurückgezogen: Das Ergebnis wird nicht aufgenommen.',
                         'Withdrawn before it was added: the result will not be added.', 'no', ['entfernt'], True))
        else:
            done.append((number, 'Zu diesem Issue ist kein Ergebnis gespeichert.', 'No result is stored for this issue.', None, [], True))
    return done


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == '--offline-inbox':
        # Eingang ohne Worker: JSON-Datei mit {"items":[…]} wie von GET /eingang
        items = json.load(open(sys.argv[2], encoding='utf-8'))['items']
        known = existing()
        added, removed, log, _ = take_inbox(items, known)
        build_index()
        print(json.dumps({'added': added, 'removed': removed, 'log': log}, ensure_ascii=False))
        return
    if len(sys.argv) >= 3 and sys.argv[1] == '--offline':
        body = open(sys.argv[2], encoding='utf-8').read()
        user = sys.argv[4] if len(sys.argv) >= 5 and sys.argv[3] == '--user' else 'test'
        try:
            run = check(decode(body))
        except Rejected as e:
            print('ABGELEHNT:', e.de)
            sys.exit(2)
        store(run, user, 0)
        idx = build_index()
        print('OK', json.dumps(summary(run, {'user': user, 'issue': 0, 'added': ''}), ensure_ascii=False))
        print('Index:', idx['count'], 'Ergebnisse')
        return
    repo = os.environ['GITHUB_REPOSITORY']
    owner = repo.split('/')[0]
    if sys.argv[1:] == ['markieren']:
        # Kommentar-Ereignis: nur markieren; ob danach der Hauptlauf nötig ist, steht in der Ausgabe „marked“
        event = json.load(open(os.environ['GITHUB_EVENT_PATH'], encoding='utf-8'))
        marked = mark_removal(repo, owner, event)
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as f:
            f.write('marked=' + ('true' if marked else 'false') + '\n')
        return
    issues = open_issues(repo)
    # Notschalter „freigabe“ gilt auch für den Eingang der App: liegen lassen, nicht quittieren (bleibt 14 Tage im Worker)
    items = [] if CONFIG.get('freigabe') else inbox_items()
    for attempt in range(4):
        known = existing()
        # ein früher „/entfernen“ wird in removals() als „zurückgezogen“ beantwortet und geschlossen, accept() überspringt es
        rem = removals(repo, known)
        # die Issue-Liste ist älter als die Entfernen-Wünsche: schon als zurückgezogen beantwortete nicht doch aufnehmen
        answered = {d[0] for d in rem}
        done = rem + accept(repo, owner, [i for i in issues if i['number'] not in answered], known)
        keep = set()
        in_added, in_removed, log, refused = take_inbox(items, known, keep)
        added = sum(1 for d in done if d[3] == 'ok') + in_added
        removed = sum(1 for d in done if d[4] == ['entfernt'] and d[3] != 'no') + in_removed  # zurückgezogen ist nichts entfernt
        now = dt.datetime.now(dt.timezone.utc)
        stale, hold = refused_plan(refused, now if (added or removed) else index_updated(), now)
        try:
            if added or removed or stale:
                build_index()
                parts = ([f'{added} Ergebnis(se) aufgenommen'] if added else []) + ([f'{removed} entfernt'] if removed else [])
                publish(', '.join(parts) or 'Liste erneuert (Entfernen abgelehnt)')
            break
        except PushConflict:
            # neuer Stand auf GitHub: eigene Änderungen verwerfen und von vorn
            git('fetch', '-q', 'origin')
            git('reset', '-q', '--hard', 'origin/main')
            time.sleep(3)
    else:
        raise RuntimeError('push failed')
    for line in log:
        print('Eingang', line)
    if items:
        # erst jetzt quittieren: ist der Lauf vorher abgebrochen, holt der nächste alles noch einmal ab
        # Eingang voll (der Worker liefert je Art höchstens 200): ein Entfernen, dessen Ergebnis noch nicht abgeholt ist, liegen lassen,
        # sonst wäre es quittiert und das Ergebnis käme im nächsten Lauf trotzdem online
        full = sum(1 for i in items if i['key'].startswith('q:')) >= 200
        worker('POST', '/erledigt', {'keys': [i['key'] for i in items if not (full and i['key'] in keep) and i['key'] not in hold]})
    for number, de, en, close, labels, unmark in done:
        answer(repo, number, de, en, close, labels)
        if unmark:
            gh('DELETE', f'/repos/{repo}/issues/{number}/labels/entfernen')


if __name__ == '__main__':
    main()
