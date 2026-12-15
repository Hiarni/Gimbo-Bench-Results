#!/usr/bin/env python3
"""Gegenproben für accept.py: ein gültiges Ergebnis muss durchgehen, jede Fälschung abgelehnt werden.

Aufruf:  python -X utf8 tools/test_accept.py
Arbeitet in einer Kopie des Repos (das echte results/ und index.json bleiben unberührt).
tools/sample-issue.md ist ein echtes, von Gimbo Bench erzeugtes Formular (Test OnlineTests.EncodedRunRoundTrips mit GIMBO_BLOB_OUT).
"""
import base64, copy, gzip, io, json, os, re, shutil, subprocess, sys, tempfile, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(HERE, 'sample-issue.md'), encoding='utf-8').read()
blob = re.search(r'GB1\.([A-Za-z0-9_-]+)', src).group(1)
run = json.loads(gzip.decompress(base64.urlsafe_b64decode(blob + '=' * (-len(blob) % 4))))


def enc(r):
    b = io.BytesIO()
    with gzip.GzipFile(fileobj=b, mode='wb') as f:
        f.write(json.dumps(r).encode())
    return 'GB1.' + base64.urlsafe_b64encode(b.getvalue()).decode().rstrip('=')


def setfirst(key, factor):
    def mut(r):
        r['Tests'][0]['Metrics'][0]['Value'] *= factor if key == 'both' else 1
        r['Tests'][0]['Score'] *= factor
    return mut


def threads(r):
    for t in r['Tests']:
        for m in t['Metrics']:
            if m['Key'] == 'threads':
                m['Value'] = 8


CASES = [
    ('gültig', lambda r: None, None, 'OK'),
    ('Punkte gefälscht', setfirst('score', 1.5), None, 'passen nicht zum Messwert'),
    ('unplausibel hoch', setfirst('both', 50), None, 'nicht plausibel'),
    ('Test fehlt', lambda r: r.update(Tests=[t for t in r['Tests'] if t['Id'] != 'disk.rnd.q1.write']), None, 'nicht vollständig'),
    ('falscher Bereich', lambda r: r['Tests'][0].update(Category='Gpu'), None, 'falschen Bereich'),
    ('weniger Threads', threads, None, 'Threads'),
    ('Testversion', lambda r: r.update(TestVersion=99), None, 'Testversion 99'),
    ('Kennung mit Umbruch', lambda r: r.update(Id=r['Id'] + '\n'), None, 'Kennung'),
    ('verkürzt gemessen', lambda r: r.update(TestVersion=3, StandardSettings=False), None, 'verkürzten'),
    ('Art passt nicht', lambda r: r.update(Kind='cpu'), None, 'Art des Laufs'),
    ('Datum in der Zukunft', lambda r: r.update(When='2031-01-01T00:00:00'), None, 'Datum'),
    ('unbekannter Test', lambda r: r['Tests'].append(dict(r['Tests'][0], Id='cpu.evil.n')), None, 'Unbekannter'),
    ('doppelter Test', lambda r: r['Tests'].append(copy.deepcopy(r['Tests'][0])), None, 'doppelter'),
    ('NaN', lambda r: r['Tests'][0]['Metrics'][0].update(Value='NaN'), None, 'keinen gültigen'),
    ('abgeschnitten', None, '### Daten\n\nGB1.' + blob[:len(blob) // 2], 'beschädigt'),
    ('keine Daten', None, 'Hallo, wie geht das?', 'Keine Gimbo-Bench-Daten'),
    ('Unsinn', None, 'GB1.' + 'A' * 400, 'beschädigt'),
    ('Art als Liste', lambda r: r.update(Kind=[]), None, 'Unbekannte Art'),
    ('Test-Id als Liste', lambda r: r['Tests'][0].update(Id=['x']), None, 'Unbekannter'),
    ('Zeilen als Zahl', lambda r: r['Setup'][0].update(Rows=5), None, 'OK'),
    ('Setup als Zahl', lambda r: r.update(Setup=7), None, 'OK'),
    ('einzelnes Ersatzzeichen', lambda r: r.update(Cpu='\ud800'), None, 'beschädigt'),
    ('Test-Id mit Umbruch', lambda r: r['Tests'][0].update(Id='x\n::error::@hiarni'), None, 'x___error___hiarni'),
]


def inbox_cases(work, repo):
    """Eingang über den Worker: aufnehmen, doppelt, fremde Kennung, Entfernen nur mit dem richtigen Schlüssel."""
    import hashlib
    secret, rid = 'k' * 43, str(uuid.uuid4())
    owner = hashlib.sha256(f'{secret}:{rid}'.encode()).hexdigest()
    r = copy.deepcopy(run)
    r['Id'] = rid
    good = enc(r)
    rid2 = str(uuid.uuid4())
    owner2 = hashlib.sha256(f'{secret}:{rid2}'.encode()).hexdigest()
    r2 = copy.deepcopy(run)
    r2['Id'] = rid2
    bad = copy.deepcopy(r)
    bad['Id'] = str(uuid.uuid4())
    setfirst('score', 1.5)(bad)
    steps = [
        ('Eingang gültig', [{'key': 'q:1:a', 'data': good, 'owner': owner}], (1, 0, 'aufgenommen')),
        ('Eingang doppelt', [{'key': 'q:2:a', 'data': good, 'owner': owner}], (0, 0, 'schon aufgenommen')),
        ('Eingang fremde Kennung', [{'key': 'q:3:a', 'data': good, 'owner': 'f' * 64}], (0, 0, 'schon vergeben')),
        ('Eingang gefälscht', [{'key': 'q:4:b', 'data': enc(bad), 'owner': owner}], (0, 0, 'passen nicht')),
        ('Eingang ohne Besitzer', [{'key': 'q:5:c', 'data': good, 'owner': 'x'}], (0, 0, 'Besitzer fehlt')),
        ('Entfernen falsch', [{'key': 'r:6:a', 'id': rid, 'secret': 'z' * 43}], (0, 0, 'nicht entfernt')),
        ('Entfernen richtig', [{'key': 'r:7:a', 'id': rid, 'secret': secret}], (0, 1, 'entfernt')),
        ('Eingang nach Entfernen', [{'key': 'q:8:a', 'data': good, 'owner': 'e' * 64}], (0, 0, 'wurde entfernt')),
        ('Eingang zweites', [{'key': 'q:9:d', 'data': enc(r2), 'owner': owner2}], (1, 0, 'aufgenommen')),
        ('Entfernen Hash falsch', [{'key': 'r:10:d', 'id': rid2, 'proof': 'f' * 64}], (0, 0, 'nicht entfernt')),
        ('Entfernen mit Hash', [{'key': 'r:11:d', 'id': rid2, 'proof': owner2}], (0, 1, 'entfernt')),
        ('Eingang kaputt', [{'key': 'q:12:e', 'data': enc({'Id': str(uuid.uuid4()), 'TestVersion': run['TestVersion'], 'StandardSettings': True, 'Kind': 'all', 'When': run['When'], 'Tests': [{'Id': ['x']}]}), 'owner': owner}], (0, 0, 'Unbekannter')),
    ]
    failed = 0
    for name, items, (want_add, want_rm, expect) in steps:
        case = os.path.join(work, 'inbox.json')
        json.dump({'items': items}, open(case, 'w', encoding='utf-8'))
        out = subprocess.run([sys.executable, '-I', '-X', 'utf8', os.path.join(repo, 'tools', 'accept.py'), '--offline-inbox', case],
                             capture_output=True, text=True, encoding='utf-8').stdout.strip()
        try:
            got = json.loads(out)
            ok = got['added'] == want_add and got['removed'] == want_rm and expect in ' '.join(got['log'])
        except Exception:
            ok = False
        failed += not ok
        print(('ok    ' if ok else 'FALSCH') + f' {name:22} {out[:110]}')
    index = json.load(open(os.path.join(repo, 'index.json'), encoding='utf-8'))
    ok = all(e['id'] != rid for e in index['results']) and 'api' in index and 'owner' not in json.dumps(index)
    failed += not ok
    print(('ok    ' if ok else 'FALSCH') + f' Index nach Entfernen   {index["count"]} Ergebnis(se), ohne Besitzer-Hash')
    # Entfernen eines noch nicht abgeholten Ergebnisses wird vorgemerkt (bei vollem Eingang nicht quittiert)
    probe = ("import sys; sys.path.insert(0, sys.argv[1]); import accept; keep = set(); "
             "accept.take_inbox([{'key': 'r:1:x', 'id': '00000000-0000-4000-8000-0000000000aa'}], {}, keep); print(sorted(keep))")
    out = subprocess.run([sys.executable, '-I', '-X', 'utf8', '-c', probe, os.path.join(repo, 'tools')],
                         capture_output=True, text=True, encoding='utf-8').stdout.strip()
    ok = out == "['r:1:x']"
    failed += not ok
    print(('ok    ' if ok else 'FALSCH') + f' Entfernen vorgemerkt   {out[:60]}')
    return failed


def withdraw_case(repo):
    """Altes Teilen über GitHub: „/entfernen“ vor der Aufnahme wird zurückgezogen, nicht erst aufgenommen."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('acc', os.path.join(repo, 'tools', 'accept.py'))
    acc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(acc)
    issue = {'number': 7, 'state': 'open', 'body': '### Daten\n\n' + enc(run), 'user': {'login': 'x'},
             'labels': [{'name': 'ergebnis'}, {'name': 'entfernen'}]}
    acc.gh = lambda method, path, body=None: [issue] if method == 'GET' else None
    known = {}
    done = acc.removals('r', known) + acc.accept('r', 'r', [issue], known)
    ok = len(done) == 1 and done[0][3] == 'no' and done[0][4] == ['entfernt'] and not known
    print(('ok    ' if ok else 'FALSCH') + f' Zurückgezogen          {done}'[:140])
    return 0 if ok else 1


def refused_case():
    """Abgelehntes Entfernen: erst nach 35 min und höchstens stündlich neu bauen, bis dahin liegen lassen."""
    sys.path.insert(0, HERE)
    import accept
    import datetime as dt
    t = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
    ms = int(t.timestamp() * 1000)
    m = lambda n: dt.timedelta(minutes=n)
    checks = [
        ('zu früh', accept.refused_plan([('r', ms)], t - m(90), t + m(30)), (False, ['r'])),
        ('fällig, Liste alt', accept.refused_plan([('r', ms)], t - m(90), t + m(40)), (True, [])),
        ('fällig, Liste jung', accept.refused_plan([('r', ms)], t + m(10), t + m(40)), (False, ['r'])),
        ('erneuert, aber zu knapp für eine vorgehende PC-Uhr', accept.refused_plan([('r', ms)], t + m(25), t + m(40)), (False, ['r'])),
        ('schon erneuert', accept.refused_plan([('r', ms)], t + m(31), t + m(40)), (False, [])),
        ('höchstens 20', accept.refused_plan([(str(i), ms) for i in range(30)], t + m(10), t + m(40)), (False, [str(i) for i in range(20)])),
    ]
    bad = sum(got != want for _, got, want in checks)
    for name, got, want in checks:
        print(('ok    ' if got == want else 'FALSCH') + f' Entfernen abgelehnt: {name}')
    return bad


def main():
    work = tempfile.mkdtemp(prefix='gimbo-accept-')
    try:
        repo = os.path.join(work, 'repo')
        shutil.copytree(os.path.dirname(HERE), repo, ignore=shutil.ignore_patterns('.git'))
        shutil.rmtree(os.path.join(repo, 'results'), ignore_errors=True)
        failed = 0
        for name, mut, text, expect in CASES:
            r = copy.deepcopy(run)
            r['Id'] = str(uuid.uuid4())
            if mut:
                mut(r)
            body = text if text is not None else '### Daten\n\n' + enc(r)
            case = os.path.join(work, 'case.md')
            open(case, 'w', encoding='utf-8').write(body)
            out = subprocess.run([sys.executable, '-I', '-X', 'utf8', os.path.join(repo, 'tools', 'accept.py'), '--offline', case],
                                 capture_output=True, text=True, encoding='utf-8').stdout.strip()
            ok = expect in out and (expect == 'OK') == out.startswith('OK')
            failed += not ok
            print(('ok    ' if ok else 'FALSCH') + f' {name:22} {out[:100]}')
        failed += inbox_cases(work, repo)
        failed += withdraw_case(repo)
        failed += refused_case()
        print('alle Gegenproben bestanden' if not failed else f'{failed} Gegenprobe(n) falsch')
        sys.exit(1 if failed else 0)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    main()
