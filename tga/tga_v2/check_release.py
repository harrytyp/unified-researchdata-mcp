"""Updater-Kette pruefen: Feed -> Download -> sha256 -> Groesse.

Prueft genau den Weg, den die installierte 1.5.1 nimmt, wenn sie den Feed
abfragt. Es wird nur heruntergeladen und geprueft, nichts installiert.
"""
import hashlib
import json
import sys
import tempfile
import urllib.request

FEED = 'https://researchdata.e-conversion.de/tga-operator/latest.json'
fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}'
          + (f' - {str(detail)[:120]}' if detail else ''))
    if not cond:
        fails.append(label)


def main():
    info = json.load(urllib.request.urlopen(FEED, timeout=40))
    print(f'== Feed ==')
    # Keine fest verdrahtete Nummer: der Feed und die URL muessen zueinander
    # passen, sonst laedt der Updater die falsche Datei und scheitert am Hash.
    check('URL-Tag passt zur Version', f"/v{info['version']}/" in info['url'],
          f"Version {info['version']} vs {info['url']}")
    check('Groesse plausibel', info['size'] > 40_000_000, info['size'])

    print('== Download ==')
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.exe')
    h = hashlib.sha256()
    total = 0
    with urllib.request.urlopen(info['url'], timeout=600) as r:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
            tmp.write(chunk)
    tmp.close()
    digest = h.hexdigest()
    check('Bytes wie im Feed', total == info['size'], f'{total} vs {info["size"]}')
    check('sha256 wie im Feed', digest == info['sha256'], f'{digest[:20]} vs {info["sha256"][:20]}')
    check('EXE-Signatur vorhanden (MZ)',
          open(tmp.name, 'rb').read(2) == b'MZ')
    print(f'  Datei: {tmp.name}')

    print()
    if fails:
        print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
        return 1
    print('ERGEBNIS: UPDATER-KETTE OK')
    return 0


if __name__ == '__main__':
    sys.exit(main())
