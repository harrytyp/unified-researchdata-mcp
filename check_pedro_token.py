"""Den echten Operator-Token fuer Pedro erzeugen und damit alles pruefen.

Das ist der Token, den die EXE nach dem NOMAD-Login haelt: tokens.create_token()
mit OPERATOR_SCOPES. Kein Handbau - derselbe Code wie im Formular.

    python check_pedro_token.py
"""
import json
import subprocess
import sys
import urllib.error
import urllib.request

sys.path.insert(0, 'tga/tga-forms')
HOST = 'https://researchdata.e-conversion.de/nomad-oasis/api/v1'
PEDRO = '69d2c21f-2a17-4cf4-9dc9-7f42069f2d7c'
import nomad_api  # noqa: E402
import tokens  # noqa: E402

nomad_api.API_INTERNAL = HOST


def ssh(cmd, timeout=240):
    r = subprocess.run(['ssh', '-o', 'BatchMode=yes',
                        'debian@researchmcp.duckdns.org', cmd],
                       capture_output=True, text=True, errors='replace',
                       timeout=timeout)
    return r.stdout.strip()


def api(path, token):
    req = urllib.request.Request(HOST + path,
                                 headers={'Authorization': f'Bearer {token}'})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, json.loads(r.read().decode() or 'null')
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')[:160]


def in_container(code):
    """Fuehrt Python im tga-forms-Container aus (dort liegt die Token-Logik)."""
    return ssh('docker exec tga-forms python3 -c ' + json.dumps(code))


def main():
    fails = []

    def check(label, cond, detail=''):
        print(f'  [{"OK  " if cond else "FAIL"}] {label}'
              + (f' - {str(detail)[:150]}' if detail else ''))
        if not cond:
            fails.append(label)

    print('== Operator-Token fuer Pedro erzeugen (wie der Login es tut) ==')
    create = (
        'import sys, json; sys.path.insert(0, "/app");'
        'import tokens;'
        f'r = tokens.create_token("{PEDRO}", "operator-login-check",'
        ' scopes=tokens.OPERATOR_SCOPES, expires_in_days=1, rotate=True);'
        'print(json.dumps({"ok": r.get("ok"), "raw": r.get("raw"),'
        ' "reason": r.get("reason")}))'
    )
    out = in_container(create)
    raw = ''
    try:
        res = json.loads(out.splitlines()[-1])
        raw = res.get('raw') or ''
        check('Token erzeugt', bool(raw), res.get('reason') or res.get('ok'))
    except Exception as e:
        check('Token erzeugt', False, f'{e}: {out[:120]}')
    if not raw:
        return 1

    print('== Was sieht dieser Token? ==')
    st, me = api('/users/me', raw)
    # /users/me antwortet flach: {"name": ...}, nicht unter 'data'.
    name = (me.get('name') if isinstance(me, dict) else None) \
        or ((me.get('data') or {}).get('name') if isinstance(me, dict) else None)
    check('users/me nennt Pedro', st == 200 and 'braun' in str(name).lower(),
          f'{st} {name}')

    st, ups = api('/uploads?page_size=100', raw)
    total = (ups.get('pagination') or {}).get('total') if isinstance(ups, dict) else None
    check('Uploads sichtbar (mehr als nur seine)', st == 200 and (total or 0) > 1,
          f'{st} total={total}')
    print(f'   total: {total}')

    st, _ = api('/uploads/iswBk3OtQxK8GTchQ0DPGQ', raw)
    check('fremder TGA-Upload lesbar', st == 200, st)

    st, _ = api('/uploads/iswBk3OtQxK8GTchQ0DPGQ/entries?per_page=1', raw)
    check('Entries (Messdaten) lesbar', st == 200, st)

    st, _ = api('/info/', raw)
    check('API grundsaetzlich nutzbar', st == 200, st)

    print('== Aufraeumen: Test-Token widerrufen ==')
    revoke = (
        'import sys, json; sys.path.insert(0, "/app");'
        'import tokens;'
        'print(json.dumps({"revoked": len(tokens.list_tokens()'
        f' and [t for t in tokens.list_tokens("{PEDRO}")'
        ' if t["name"] == "operator-login-check"] or [])}))'
    )
    # Einfacher und sicherer: den Token ueber die Mongo-Funktion sperren.
    revoke = (
        'import sys, json; sys.path.insert(0, "/app");'
        'import tokens;'
        'r = tokens.revoke_token("' + PEDRO + '", "operator-login-check")'
        ' if hasattr(tokens, "revoke_token") else {"ok": False, "reason": "no revoke_fn"};'
        'print(json.dumps(r))'
    )
    print('  ', in_container(revoke)[:160] or '(keine Antwort)')

    print()
    if fails:
        print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
        return 1
    print('ERGEBNIS: Pedros Operator-Token sieht alles')
    return 0


if __name__ == '__main__':
    sys.exit(main())
