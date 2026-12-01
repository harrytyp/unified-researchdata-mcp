"""Prueft Zugriffsverwaltung: Admins (Datei) und Operatoren (NOMAD-Gruppe).

Der Test fasst die echte Gruppe nicht an, solange die Mitgliederliste nicht
schon genau der erwartete Zustand ist: add_operator mit einem bestehenden
Mitglied ist idempotent und beweist den Schreibweg, ohne jemanden aufzunehmen.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import access
from notify import settings as settings_mod

fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK" if cond else "FAIL"}] {label}' + (f' - {detail}' if detail else ''))
    if not cond:
        fails.append(label)


print('== 1. Admin-Liste lesen ==')
current = access.admins()
print(f'  aktuell: {current}')
check('Liste nicht leer', bool(current))
check('Kolja ist Admin', access.is_admin_identity('kolja.knodel'))

print('\n== 2. Schreibweise egal ==')
for spelling in ('Kolja Knodel', 'KOLJA.KNODEL', 'kolja_knodel'):
    check(f'{spelling!r} erkannt', access.is_admin_identity(spelling))

print('\n== 3. Ein zweites Mal hinzufuegen aendert nichts ==')
before = access.admins()
res = access.add_admin('kolja.knodel')
check('meldet ok', res.get('ok') is True, res)
check('nichts geaendert', res.get('changed') is False, res)
check('Liste unveraendert', access.admins() == before)

print('\n== 4. Leere Eingabe wird abgelehnt ==')
check('leer abgelehnt', access.add_admin('').get('ok') is False)
check('nur Leerzeichen abgelehnt', access.add_admin('   ').get('ok') is False)

print('\n== 5. Den letzten Admin kann man nicht entfernen ==')
# Auf eine Liste mit genau einem Eintrag reduzieren - in einer Kopie, nicht live.
_settings = settings_mod.load_settings()
original = list(access.admins())
try:
    settings_mod.save_settings({'admins': ['nur.einer']})
    res = access.remove_admin('nur.einer')
    check('letzter Admin bleibt', res.get('ok') is False, res.get('reason'))
    check('Grund nennt den letzten Admin',
          'last administrator' in str(res.get('reason')), res.get('reason'))
finally:
    settings_mod.save_settings({'admins': original})
check('Originalliste wiederhergestellt', access.admins() == original)

print('\n== 6. Unbekannter Name ist kein Admin ==')
check('Fremder nicht Admin', not access.is_admin_identity('max.mustermann'))
check('Leerstring nicht Admin', not access.is_admin_identity(''))

print('\n== 7. Username-Suche gegen echtes NOMAD ==')
import nomad_api
ONLY = '--online'
if ONLY not in sys.argv:
    print('  (uebersprungen - mit --online laufen lassen)')
else:
    import tokens
    r = tokens.create_token('41875c3d-785d-4c2f-a7f5-1c81e6290276',
                            'access-check-tmp', expires_in_days=1,
                            scopes=['users:read', 'groups:read', 'groups:write'])
    if not r.get('ok'):
        print('  [SKIP] kein Token:', r.get('reason'))
    else:
        tok = r['raw']
        try:
            rows = access.search_users(tok, 'kolja')
            check('Suche findet Treffer', bool(rows), len(rows))
            if rows:
                check('Treffer hat user_id', bool(rows[0].get('user_id')))
                check('Treffer hat Namen', bool(rows[0].get('name')))
                print(f'    -> {rows[0]}')
            by_id = access.search_users(tok, '5cae2963-413d-41f3-a73b-41abf2709f12')
            check('Suche per voller user_id klappt', bool(by_id),
                  by_id[0]['name'] if by_id else 'nichts')
            group = access.operator_group(tok)
            check('Operator-Gruppe lesbar', group is not None,
                  (group or {}).get('group_name'))
            members = access.group_members(tok)
            check('Mitglieder mit Namen aufgeloest',
                  bool(members) and all(m['name'] != m['user_id'][:8] for m in members),
                  [(m['name'], m['role']) for m in members])
            # Idempotent: bestehendes Mitglied erneut "hinzufuegen" -> changed False
            if members:
                res = access.add_operator(tok, members[0]['user_id'])
                check('bestehendes Mitglied: keine Aenderung',
                      res.get('ok') is True and res.get('changed') is False, res)
            check('unbekannter Nutzer wird abgelehnt',
                  access.remove_operator(tok, '00000000-0000-0000-0000-000000000000')
                  .get('ok') is False)
        finally:
            tokens.revoke_token(r['id'])

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print('ERGEBNIS: ZUGRIFFSVERWALTUNG GEPRUEFT')
