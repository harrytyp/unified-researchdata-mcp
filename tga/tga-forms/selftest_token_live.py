"""Echter Beweis im Container: Token ueber tokens.py erzeugen und benutzen.

Prueft die ganze Kette: Dokument schreiben -> NOMAD akzeptiert den Rohwert ->
die Scopes reichen fuer einen API-Aufruf -> Aufraeumen (Token widerrufen).
Der Token wird NICHT ausgegeben, nur seine Laenge und ob er funktioniert.
"""
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, '/app')
import tokens

USER = '41875c3d-785d-4c2f-a7f5-1c81e6290276'
API = 'http://app:8000/nomad-oasis/api/v1'
NAME = 'selftest-token-panel'

print('1. Datenbank erreichbar?')
print('   available:', tokens.available())

# Alte Selbsttest-Tokens wegraeumen, damit der Test wiederholbar ist
for tok in tokens.list_tokens(USER):
    if tok['name'] == NAME and not tok['revoked']:
        tokens.revoke_token(tok['id'])
        print('   alten Test-Token widerrufen')

print('\n2. Token anlegen')
res = tokens.create_token(USER, NAME, expires_in_days=1,
                          description='created by the admin page self test')
if not res.get('ok'):
    print('   FEHLER:', res.get('reason'))
    sys.exit(1)
raw = res['raw']
print(f'   ok, {len(raw)} Zeichen, Praefix {raw[:10]}...')
print(f'   gespeicherte Scopes: {res["scopes"]}')

print('\n3. Akzeptiert NOMAD diesen Rohwert?')
try:
    req = urllib.request.Request(f'{API}/uploads?per_page=1',
                                headers={'Authorization': f'Bearer {raw}'})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read().decode()
        n = len(json.loads(body).get('data', []))
        print(f'   HTTP {r.status} - {n} Upload(s) sichtbar')
except urllib.error.HTTPError as e:
    print('   FEHLER', e.code, e.read().decode()[:200])
    tokens.revoke_token(res['id'])
    sys.exit(1)

print('\n4. Reicht der Scope fuer einen Schreibpfad? (nur lesend geprueft)')
try:
    req = urllib.request.Request(f'{API}/entries?per_page=1',
                                headers={'Authorization': f'Bearer {raw}'})
    with urllib.request.urlopen(req, timeout=20) as r:
        print(f'   entries: HTTP {r.status} - lesbar')
except urllib.error.HTTPError as e:
    print(f'   entries: HTTP {e.code} (Scope fehlt?)')

print('\n5. Aufraeumen: Test-Token widerrufen')
print('   ', tokens.revoke_token(res['id']))

print('\n6. Nach dem Widerruf abgelehnt?')
try:
    req = urllib.request.Request(f'{API}/uploads?per_page=1',
                                headers={'Authorization': f'Bearer {raw}'})
    with urllib.request.urlopen(req, timeout=20) as r:
        print(f'   FEHLER: noch gueltig (HTTP {r.status}) - Widerruf wirkt nicht!')
        sys.exit(1)
except urllib.error.HTTPError as e:
    print(f'   HTTP {e.code} - korrekt abgelehnt')

print('\nERGEBNIS: Token ueber die Admin-Seite erzeugt, von NOMAD akzeptiert und widerrufen.')
