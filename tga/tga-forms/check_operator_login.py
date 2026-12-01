"""Prueft die Token-Uebergabe der Form-Seite an die EXE.

Der Test ersetzt den Mongo-Zugriff (tokens.create_token) durch einen Stub: was
hier zaehlt, ist die Weiche - wer bekommt einen Token, was steht in der URL, und
landet der Token wirklich im Fragment (nie in der Query, nie an einen Server).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import operator_login as ol

fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK" if cond else "FAIL"}] {label}' + (f' - {detail}' if detail else ''))
    if not cond:
        fails.append(label)


COOKIE = 'Browser%20Session'   # opaque: never decoded here
USER = {'user_id': '41875c3d-785d-4c2f-a7f5-1c81e6290276', 'name': 'Martin Schramm'}


def stub(ok=True, raw='nomad_pat_' + 'T' * 43, reason='', who='default'):
    def _create(user_id, name, scopes=None, expires_in_days=365, description='',
                rotate=False):
        captured.append({'user_id': user_id, 'name': name,
                         'expires_in_days': expires_in_days})
        return {'ok': True, 'raw': raw, 'id': 'x', 'name': name} if ok \
            else {'ok': False, 'reason': reason}
    # whoami ist die Vertrauensgrenze: NOMAD wird gefragt, das Cookie nie dekodiert.
    ol.nomad_api.whoami = lambda token: (dict(USER) if who == 'default' else who)
    return _create


print('== 1. Token landet im Fragment, nicht in der Query ==')
captured = []
ol.tokens.create_token = stub()
html = ol.start_page(COOKIE, '8080')
check('Seite gebaut', '<html' in html and 'Continue' in html)
check('Ziel ist 127.0.0.1:8080', 'http://127.0.0.1:8080/operator-login' in html)
check('Token steht im Fragment', '#token=nomad_pat_TTTT' in html)
check('kein Query-String mit Token', '?token=' not in html)
check('Name steht dabei', 'name=Martin' in html)
check('fuer genau diesen Nutzer gemintet',
      captured and captured[0]['user_id'] == USER['user_id'], captured[:1])
check('Token-Name nennt den Operator',
      captured and captured[0]['name'] == 'operator-martin-schramm', captured[:1])
check('Laufzeit ein Jahr', captured and captured[0]['expires_in_days'] == 365)

print('\n== 2. Ohne Nutzer-ID wird nichts gemintet ==')
captured = []
ol.nomad_api.whoami = lambda token: None
html = ol.start_page(COOKIE, '8080')
check('Meldung statt Token', 'could not confirm who you are' in html)
check('kein Mint-Versuch', captured == [], captured)

print('\n== 3. Fehler beim Minten wird erklaert, nicht verschluckt ==')
captured = []
ol.tokens.create_token = stub(ok=False, reason='a token with this name already exists')
ol.nomad_api.whoami = lambda token: dict(USER)
html = ol.start_page(COOKIE, '8080')
check('Grund steht auf der Seite', 'already exists' in html)
check('kein Token in der Seite', '#token=' not in html)
check('Hinweis auf Admin-Seite', 'administrator' in html.lower())

print('\n== 4. Nur Loopback bekommt einen Token ==')
for host, want in [('127.0.0.1', True), ('localhost', True), ('::1', True),
                   ('evil.example', False), ('192.168.2.152', False), ('', False)]:
    check(f'is_loopback({host!r}) == {want}', ol._is_loopback(host) is want)

print('\n== 5. Port faellt auf 8080 zurueck ==')
check('leerer Port -> 8080', ol.callback_url('') == 'http://127.0.0.1:8080/operator-login')
check('Port wird uebernommen', ol.callback_url('8095') == 'http://127.0.0.1:8095/operator-login')

print('\n== 6. Namens-Slug ist dateisystemtauglich ==')
check('Umlaute und Leerzeichen', ol._slug('Martin Schramm') == 'martin-schramm',
      ol._slug('Martin Schramm'))
check('Sonderzeichen', ol._slug('Zahra / DE-Team') == 'zahra-de-team',
      ol._slug('Zahra / DE-Team'))
check('leerer Name', ol._slug('') == 'operator', ol._slug(''))

print('\n== 7. HTML wird escaped ==')
html = ol._message('<script>x</script>', '<b>fett</b>')
check('Titel escaped', '&lt;script&gt;' in html)
check('kein rohes Script-Tag im Titel', '<script>x</script>' not in html)

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print('ERGEBNIS: Token-Uebergabe geprueft')
