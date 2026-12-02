"""Kann Pedro (p.braun) nach dem NOMAD-Login alles sehen?

Prueft in dieser Reihenfolge:
  1. Ist er Mitglied der Gruppe, die an jedem TGA-Upload haengt?
  2. Sieht sein Konto die TGA-Uploads (Liste ueber die API mit seinem Token)?
  3. Kam er in der App an seine Antraege (TGA-Formular: Admin-Rechte)?

Punkt 3 braucht einen echten Token fuer IHN - der laesst sich nur mit seinem
Login erzeugen (oder per Admin-Mint). Genau das ist der offene Punkt, wenn
dieses Skript bei 3. scheitert.

    python check_pedro.py
"""
import json
import os
import subprocess
import sys

HOST = 'https://researchdata.e-conversion.de/nomad-oasis/api/v1'
PEDRO_ID = '69d2c21f-2a17-4cf4-9dc9-7f42069f2d7c'
GROUP = 'tga-operators-6a7ae5e4cec5e87bf39df8a3'
fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}'
          + (f' - {str(detail)[:180]}' if detail else ''))
    if not cond:
        fails.append(label)


def ssh(cmd, timeout=180):
    out = subprocess.run(['ssh', '-o', 'BatchMode=yes',
                          'debian@researchmcp.duckdns.org', cmd],
                         capture_output=True, text=True, errors='replace',
                         timeout=timeout)
    return out.stdout.strip()


def mint(user_id, seconds=900):
    remote = ('docker exec nomad_oasis_app python3 -c '
              '"from nomad.auth.tokens import generate_simple_token as g; '
              f"print(g('{user_id}', {seconds}))\"")
    lines = [l for l in ssh(remote).splitlines() if l.startswith('eyJ')]
    return lines[-1] if lines else ''


def api(path, token):
    import urllib.request
    import urllib.error
    req = urllib.request.Request(HOST + path,
                                 headers={'Authorization': f'Bearer {token}'})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, json.loads(r.read().decode() or 'null')
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')[:200]


def main():
    print('== 1. Gruppenmitgliedschaft ==')
    raw = ssh('docker exec nomad_oasis_mongo mongosh nomad_oasis_v1 --quiet --eval '
              f'"print(JSON.stringify(db.user_group.findOne({{group_name:\\"{GROUP.split(chr(45))[0]}-operators\\"}})))"')
    print('  ', raw[:300])
    check('Pedro ist in tga-operators', PEDRO_ID in raw, raw[-120:] if raw else 'keine Antwort')

    print('== 2. Sieht sein Konto die TGA-Uploads? ==')
    tok = mint(PEDRO_ID)
    check('Token fuer Pedro erzeugt', bool(tok))
    if tok:
        st, body = api('/uploads?page_size=100', tok)
        n = 0
        if isinstance(body, dict):
            n = (body.get('pagination') or {}).get('total') or len(body.get('data') or [])
        check('Upload-Liste abrufbar', st == 200, st)
        print(f'   Uploads sichtbar: {n}')

        # Kann er eine konkrete TGA-Datei lesen?
        st2, body2 = api('/uploads/iswBk3OtQxK8GTchQ0DPGQ', tok)
        check('einzelner TGA-Upload lesbar', st2 == 200, st2)

    print('== 3. Admin/Operator-Rechte im Formular ==')
    admins = ssh('docker exec tga-forms python3 -c '
                 '"import json;print(json.load(open(chr(47)+chr(100)+chr(97)+chr(116)+chr(97)+'
                 'chr(47)+chr(115)+chr(101)+chr(116)+chr(116)+chr(105)+chr(110)+chr(103)+'
                 'chr(115)+chr(46)+chr(106)+chr(115)+chr(111)+chr(110))).get(chr(97)+chr(100)+'
                 'chr(109)+chr(105)+chr(110)+chr(115)))"')
    print('   admins:', admins)
    pedro_admin = ('p.braun' in admins) or (PEDRO_ID in admins)
    check('Pedro ist Admin/Access-Inhaber im Formular', pedro_admin, admins)

    print()
    if fails:
        print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
        return 1
    print('ERGEBNIS: Pedro sieht alles')
    return 0


if __name__ == '__main__':
    sys.exit(main())
