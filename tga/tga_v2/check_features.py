"""Sind alle neuen Features in der EXE wirklich sichtbar? Pruefung am Code.

Prueft nicht, ob etwas "da ist", sondern ob es erreichbar ist: Setting im
Settings-Tab, Aktion in der Oberflaeche, String definiert, Backend-Methode
vorhanden. Fehlt eins, ist das Feature gebaut aber unsichtbar.
"""
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
main = (BASE / 'main.py').read_text(encoding='utf-8')
board = (BASE / 'ui_board.py').read_text(encoding='utf-8')
detail = (BASE / 'ui_detail.py').read_text(encoding='utf-8')
backend = (BASE / 'backend.py').read_text(encoding='utf-8')
client = (BASE / 'nomad_client.py').read_text(encoding='utf-8')

fails = []


def check(label, cond, detail_txt=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}' + (f' - {detail_txt}' if detail_txt else ''))
    if not cond:
        fails.append(label)


def has(text, needle):
    return needle.lower() in text.lower()


print('== 1. Einstellungen: alles aus den Anfragen exposed ==')
SETTINGS = [
    ('Anzahl der Tiegelplaetze', 'num_pans'),
    ('Tiegelplaetze intern reserviert', 'external_slots'),
    ('Gas Voreinstellung', 'gas_default'),
    ('Sample-Fluss', 'sample_flow'),
    ('Balance-Fluss', 'balance_flow'),
    ('Measured: Anzahl zuletzt', 'measured_last_n'),
    ('Auto-Download Schalter', 'auto_download'),
    ('Auto-measured Schalter', 'auto_mark_measured'),
    ('Poll-Intervall', 'poll_interval'),
    ('TPRC-Ordner', 'trios_import_dir'),
    ('Results-Ordner', 'trios_export_dir'),
]
for label, key in SETTINGS:
    check(f'{label} ({key}) in den Settings', has(main, key) and has(backend, key))

print('\n== 2. Fortgeschrittene Schalter (on/off) ==')
ADVANCED = ['verify_ssl', 'auto_download', 'auto_upload', 'auto_mark_measured',
            'debug_mode', 'update_on_start', 'dark_mode']
for name in ADVANCED:
    check(f'Schalter {name}', has(main, name))

print('\n== 3. Aktionen in der Oberflaeche ==')
ACTIONS = [
    ('Batch .tseq', 'batch_tseq'),
    ('Bulk Move', 'bulk_move'),
    ('Bulk Clear Slot', 'bulk_clear_slot'),
    ('Assign slots', 'assign_slots'),
    ('Download .tprc', 'dl_tprc'),
    ('Upload .tri', 'up_tri'),
]
for label, key in ACTIONS:
    check(f'Button {label}', has(main, key))

# DIT-288: toolbar + Settings both use the shared folder button.
check('Button TPRC-Ordner oeffnen (Toolbar + Settings)',
      has(main, 'build_open_folder_button') and has(board, 'build_open_folder_button')
      and has(board, 'folder_open'))

print('\n== 4. Operator-Anmeldung ==')
check('Anmelde-Tor vorhanden', has(main, 'build_operator_gate'))
check('Abmelden in der Toolbar',
      has(main, 'operator_sign_out') and has(main, 'tga-signout-btn'))
_header = ''
if 'with ui.header()' in main:
    _header = main.split('with ui.header()', 1)[1].split(
        '# ── Operator sign-in gate', 1)[0]
check('Abmelden nicht mehr im Header', 'operator_sign_out' not in _header)
check('Kein Programmtitel-Band mehr (DIT-296)', 'with ui.header()' not in main)
# No roster and no PIN any more: the account comes from the NOMAD sign-in, so the
# settings only need to show it and offer sign-out.
check('Operator-Konto in den Settings sichtbar',
      has(main, 'op_manage') and has(main, 'start_operator_login'))
check('PIN-Verwaltung ist entfernt',
      not has(backend, 'add_operator') and not has(backend, 'check_pin'))
check('Login-Seite existiert', has(main, '_build_operator_login_landing'))
check('Name im Kommentar', has(backend, 'current_operator'))

print('\n== 5. Kommentare in beide Richtungen ==')
check('Kommentar schreiben', has(detail, 'comments_section') or has(main, 'save_operator_comment'))
check('Kommentar aus dem Antrag sichtbar', has(detail, 'comment') and has(detail, 'request'))
check('Schreibweg nach NOMAD', has(client, 'edit_archive_json'))

print('\n== 6. Tastatur und Suche ==')
check('Ctrl+A', has(main, 'keyboard') and has(main, 'select_all'))
check('Suche im Measured-Bereich', has(board, 'search') and has(board, 'measured'))
check('Nur die letzten N', has(board, 'measured_last_n'))

print('\n== 7. Warnungen sichtbar ==')
check('Metall-Warnicon', has(board, 'flag-metal'))
check('Mass-Spec-Warnicon', has(board, 'flag-ms'))
check('Sync-/Retry-Zustand', has(board, 'queue_marker'))

print('\n== 8. Slot manuell aenderbar ==')
check('Slot-Feld im Detail', has(detail, 'slot'))

print('\n== 9. Strings: jeder benutzte Key ist definiert ==')
used = set(re.findall(r"_\(['\"]([a-z_0-9]+)['\"]\)", main + board + detail))
defined = set(re.findall(r"^\s{4}'([a-z_0-9]+)':\s*\{'en'", main, re.MULTILINE))
missing = sorted(used - defined)
check('kein fehlender UI-String', not missing, ', '.join(missing[:12]))


def entry_text(key):
    """Der STRINGS-Block eines Keys (bis zum naechsten Key)."""
    m = re.search(r"^\s{4}'" + re.escape(key) + r"':\s*\{", main, re.MULTILINE)
    if not m:
        return ''
    rest = main[m.end():]
    nxt = re.search(r"^\s{4}'[a-z_0-9]+':", rest, re.MULTILINE)
    return main[m.start():m.end() + (nxt.start() if nxt else len(rest))]


# A key with only 'en' silently shows English after switching to German, so
# both languages have to be present for every key the UI uses.
no_de = sorted(k for k in used if "'de'" not in entry_text(k))
check('jeder UI-String hat en und de', not no_de, ', '.join(no_de[:12]))

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print('ERGEBNIS: Alle Features sind in der Oberflaeche erreichbar')
