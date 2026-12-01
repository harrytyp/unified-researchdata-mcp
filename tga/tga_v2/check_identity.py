"""Bedienername kommt aus NOMAD, nicht aus einem PIN.

Der fruehere PIN-Roster ist entfernt: jeder konnte einen Namen aus der Liste
waehlen, damit war der Eintrag ein Etikett ohne Nachweis. Jetzt haelt die App
das Konto, das der NOMAD-Login belegt, und nur wenn der Token dazu passt.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

_tmp = Path(tempfile.mkdtemp(prefix='tga_identity_'))
import os
os.environ['TGA_CONFIG_DIR'] = str(_tmp)
import backend as B
import operator_identity as oi

fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK" if cond else "FAIL"}] {label}' + (f' - {detail}' if detail else ''))
    if not cond:
        fails.append(label)


print('== 1. Ohne Anmeldung ist niemand Bediener ==')
B.CONFIG_FILE = _tmp / '.tga_nomad_config.json'
b = B.Backend(client=None)
b.config = {'trios_export_dir': str(_tmp / 'Data')}
check('current_operator ist None', b.current_operator() is None)
check('operator_signed_in ist False', b.operator_signed_in() is False)
check('account liefert None', oi.account(b.config) is None)

print('\n== 2. Ein Token allein macht keinen Bediener ==')
b.config['nomad_pat'] = 'nomad_pat_abc'
check('nur Token zaehlt nicht', b.current_operator() is None)
check('signed_in bleibt False', b.operator_signed_in() is False)

print('\n== 3. Ein Name allein auch nicht ==')
b.config.pop('nomad_pat', None)
b.config['operator_account'] = {'name': 'Martin Schramm', 'since': '2026-12-01T10:00:00'}
check('nur Name zaehlt nicht', b.operator_signed_in() is False)

print('\n== 4. Konto plus Token ergibt den Bediener ==')
oi.sign_in(b.config, 'Martin Schramm', 'nomad_pat_' + 'x' * 43)
check('current_operator nennt das Konto',
      b.current_operator() == 'Martin Schramm', b.current_operator())
check('signed_in ist True', b.operator_signed_in() is True)
acc = oi.account(b.config)
check('account traegt den Zeitpunkt', bool(acc and acc.get('since')), acc)

print('\n== 5. Abmelden vergisst das Konto, behaelt den Token ==')
tok_before = oi.pat(b.config)
oi.sign_out(b.config)
check('danach kein Bediener', b.current_operator() is None)
check('der Token bleibt fuer die naechste Anmeldung', oi.pat(b.config) == tok_before)
check('Abmelden ist idempotent', (oi.sign_out(b.config) or True) and oi.name(b.config) is None)

print('\n== 6. Kommentar traegt den Kontonamen ==')
oi.sign_in(b.config, 'Martin Schramm', tok_before)
b.save_operator_comment('UID1', 'Tiegel war noch warm')
stored = b.config['operator_comments']['UID1'][0]
check('by ist der Kontoname', stored.get('by') == 'Martin Schramm', stored)
check('Text unveraendert', stored.get('text') == 'Tiegel war noch warm')

print('\n== 7. Nach dem Abmelden ohne Namen im Text ==')
oi.sign_out(b.config)
b.save_operator_comment('UID2', 'ohne Anmeldung')
stored2 = b.config['operator_comments']['UID2'][0]
check('by ist leer, nicht erfunden', not stored2.get('by'), stored2)
check('der Text bleibt', stored2.get('text') == 'ohne Anmeldung')

print('\n== 8. PIN ist wirklich weg ==')
for attr in ('operator_roster', 'add_operator', 'check_pin', 'set_operator'):
    check(f'{attr} existiert nicht mehr', not hasattr(b, attr))

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print('ERGEBNIS: Identitaet kommt aus NOMAD')
