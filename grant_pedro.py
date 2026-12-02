"""Pedro (p.braun) Zugang geben: Gruppe, Admin-Liste, bestehende Uploads.

Nutzt die vorhandenen Formular-Funktionen (access.add_operator, settings) statt
direkt in Mongo zu schreiben - dieselben Wege, die das Access-Panel nimmt.

    python grant_pedro.py            # nur zeigen, was passieren wuerde
    python grant_pedro.py --apply
"""
import json
import subprocess
import sys

sys.path.insert(0, 'tga/tga-forms')
HOST = 'https://researchdata.e-conversion.de/nomad-oasis/api/v1'
ADMIN_ID = '41875c3d-785d-4c2f-a7f5-1c81e6290276'
PEDRO_ID = '69d2c21f-2a17-4cf4-9dc9-7f42069f2d7c'
PEDRO_NAME = 'p.braun'
APPLY = '--apply' in sys.argv


def ssh(cmd):
    r = subprocess.run(['ssh', '-o', 'BatchMode=yes',
                        'debian@researchmcp.duckdns.org', cmd],
                       capture_output=True, text=True, errors='replace', timeout=240)
    return r.stdout.strip()


def mint(uid, seconds=1800):
    lines = [l for l in ssh(
        'docker exec nomad_oasis_app python3 -c '
        '"from nomad.auth.tokens import generate_simple_token as g; '
        f'print(g(\'{uid}\', {seconds}))"').splitlines() if l.startswith('eyJ')]
    return lines[-1] if lines else ''


def main():
    import access
    import nomad_api

    tok = mint(ADMIN_ID)
    if not tok:
        print('kein Admin-Token')
        return 1
    nomad_api.API_INTERNAL = HOST

    print('== 1. Gruppe tga-operators ==')
    g = access.operator_group(tok)
    if g is None:
        print('  Gruppe nicht lesbar (groups:read fehlt?)')
        return 1
    members = [str(i.get('user_id')) for i in (g.get('members_info') or [])]
    print('  Mitglieder:', members)
    print('  Pedro drin:', PEDRO_ID in members)
    if APPLY and PEDRO_ID not in members:
        res = access.add_operator(tok, PEDRO_ID)
        print('  add_operator:', res)

    print('== 2. Admin-Liste im Formular ==')
    raw = ssh('docker exec tga-forms cat /data/settings.json')
    try:
        settings = json.loads(raw)
    except Exception:
        settings = {}
    admins = settings.get('admins') or []
    print('  aktuell:', admins)
    if APPLY and PEDRO_NAME not in admins:
        settings['admins'] = admins + [PEDRO_NAME]
        payload = json.dumps(settings, indent=2, ensure_ascii=False)
        # Ueber den Container schreiben, damit Rechte und Pfad stimmen.
        import base64
        b64 = base64.b64encode(payload.encode()).decode()
        out = ssh(f'echo {b64} | base64 -d > /tmp/pedro_settings.json && '
                  'docker cp /tmp/pedro_settings.json tga-forms:/data/settings.json && '
                  'docker exec tga-forms python3 -c '
                  '"import json;print(json.load(open(chr(47)+chr(100)+chr(97)+chr(116)+'
                  'chr(97)+chr(47)+chr(115)+chr(101)+chr(116)+chr(116)+chr(105)+chr(110)+'
                  'chr(103)+chr(115)+chr(46)+chr(106)+chr(115)+chr(111)+chr(110))).get('
                  'chr(97)+chr(100)+chr(109)+chr(105)+chr(110)+chr(115)))"')
        print('  neu:', out[-160:])

    print('== 3. Bestehende TGA-Uploads fuer Pedros Konto oeffnen ==')
    # Die Gruppe ist an allen TGA-Uploads schon Co-Autor. Pruefen, welche fehlen.
    out = ssh('docker exec nomad_oasis_mongo mongosh nomad_oasis_v1 --quiet --eval '
              '"print(db.upload.countDocuments({coauthor_groups:\\"tga-operators-'
              '6a7ae5e4cec5e87bf39df8a3\\"}))"')
    print('  Uploads mit der Gruppe:', out)
    print('  (die Gruppe deckt sie ab - Pedro wird Mitglied, also sieht er sie)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
