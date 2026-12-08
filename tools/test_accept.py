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
    ('Art passt nicht', lambda r: r.update(Kind='cpu'), None, 'Art des Laufs'),
    ('Datum in der Zukunft', lambda r: r.update(When='2031-01-01T00:00:00'), None, 'Datum'),
    ('unbekannter Test', lambda r: r['Tests'].append(dict(r['Tests'][0], Id='cpu.evil.n')), None, 'Unbekannter'),
    ('doppelter Test', lambda r: r['Tests'].append(copy.deepcopy(r['Tests'][0])), None, 'doppelter'),
    ('NaN', lambda r: r['Tests'][0]['Metrics'][0].update(Value='NaN'), None, 'keinen gültigen'),
    ('abgeschnitten', None, '### Daten\n\nGB1.' + blob[:len(blob) // 2], 'beschädigt'),
    ('keine Daten', None, 'Hallo, wie geht das?', 'Keine Gimbo-Bench-Daten'),
    ('Unsinn', None, 'GB1.' + 'A' * 400, 'beschädigt'),
]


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
        print('alle Gegenproben bestanden' if not failed else f'{failed} Gegenprobe(n) falsch')
        sys.exit(1 if failed else 0)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    main()
