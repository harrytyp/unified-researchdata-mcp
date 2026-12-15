"""Backend smoke test: syntax + core logic with a fake client (no UI, no network)."""
import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp()
os.environ['HOME'] = _tmp
os.environ['USERPROFILE'] = _tmp
sys.path.insert(0, str(Path(__file__).parent))

from backend import Backend, load_config, save_config, slot_filename, STATUSES, procedure_label, segment_kind

class FakeClient:
    def __init__(self):
        self.tprc = b'\tVERSIONED' + b'\x00' * 120
    def list_uploads(self, per_page=100):
        return [
            {'upload_id': 'AAA111', 'upload_name': None, 'upload_create_time': '2026-08-01T10:00:00', 'entries': 1},
            {'upload_id': 'BBB222', 'upload_name': 'MyExp', 'upload_create_time': '2026-08-02T10:00:00', 'entries': 1},
            {'upload_id': 'CCC333', 'upload_name': None, 'upload_create_time': '2026-08-03T10:00:00', 'entries': 1},
        ]
    def list_upload_entries(self, uid):
        base = {'entry_type': 'TgaMeasurement',
                'main_author': {'user_id': 'u1', 'name': 'Kolja Knodel'},
                'data': {'sample': {'sample_name': 'Probe A'},
                         'procedure_name': '10K_min',
                         'temperature_segments': [{'m_def': 'instrument_data.schema.RampSegment', 'end_temp': 400, 'rate': 10}]}}
        if uid == 'BBB222':
            base['data']['sample']['sample_name'] = 'Probe B'
            base['data']['procedure_name'] = None
        return [{'entry_metadata': base}]
    def list_raw_files(self, uid):
        if uid == 'AAA111':
            return [{'name': 'Sample.tprc', 'size': 2550, 'is_file': True}]
        if uid == 'BBB222':
            return [{'name': 'Sample.tprc', 'size': 2550, 'is_file': True},
                    {'name': 'result.tri', 'size': 100, 'is_file': True}]
        # CCC333: NO raw files (no .tprc) — used by test 5a
        return []
    def download_raw(self, uid, rel, dest):
        Path(dest).write_bytes(self.tprc)
        return len(self.tprc)
    def upload_raw(self, *a, **k):
        return True
    def trigger_process(self, uid):
        self.triggers = getattr(self, 'triggers', []) + [uid]
        return True
    def get_upload(self, uid):
        return {'process_running': False, 'process_status': 'SUCCESS'}
    def wait_until_idle(self, uid, timeout=180, poll=3):
        return True
    def check_health(self):
        return True, 'ok'

b = Backend(client=FakeClient())
b.on_log = lambda ts, tag, msg: print(f'  [log:{tag}] {msg}')

# 1. Refresh
rows = b.refresh()
assert len(rows) == 3, f'erwartet 3, habe {len(rows)}'
a = [r for r in rows if r['upload_id'] == 'AAA111'][0]
assert a['sample'] == 'Probe A', a['sample']
assert a['procedure'] == '10K_min', a['procedure']
assert a['author'] == 'Kolja Knodel', a['author']
assert a['has_tprc'] and not a['has_tri']
bb = [r for r in rows if r['upload_id'] == 'BBB222'][0]
assert bb['procedure'] == '1 Seg: Ramp', f"Fallback procedure: {bb['procedure']}"
assert bb['has_tri']
print('1. Refresh + Metadaten OK (3 Uploads, author/procedure/fallback)')

# 1b. Segment type: the schema carries it in m_def, not in a 'segment_type'
# field - reading 'segment_type' showed '?' for every row in the detail table.
_S = 'instrument_data.schema.'
assert segment_kind({'m_def': _S + 'RampSegment', 'end_temp': 900, 'rate': 20}) == 'Ramp'
assert segment_kind({'m_def': _S + 'IsothermalSegment', 'duration_min': 30}) == 'Isothermal'
assert segment_kind({'m_def': _S + 'MassFlowSegment', 'flow_rate': 50}) == 'Mass Flow'
assert segment_kind({'m_def': _S + 'BalanceFlowSegment', 'flow_rate': 40}) == 'Balance Flow'
assert segment_kind({'segment_type': 'isothermal'}) == 'Isothermal'
assert segment_kind({'duration_min': 5}) == 'Isothermal'
assert segment_kind({'end_temp': 400, 'rate': 10}) == 'Ramp'
assert segment_kind({}) == '?' and segment_kind(None) == '?'
print('1b. Segment-Typ aus m_def OK')

# 2. Status-Auto: BBB222 hat .tri -> measured
assert b.display_status('BBB222', has_result=True) == 'measured'
assert b.display_status('AAA111', has_result=False) == 'pending'
print('2. Auto-Status OK (BBB measured via .tri, AAA pending)')

# 3. Status setzen + persistieren
b.set_status('AAA111', 'received')
assert b.manual_status('AAA111') == 'received'
cfg = load_config()
assert cfg['sample_status']['AAA111']['status'] == 'received'
print('3. Status setzen + Config-Persistenz OK')

# 4. Slot-Zuweisung + Dateinamen
b.assign_slot('AAA111', '03')
assert b.slot_for('AAA111') == '03'
assert b.display_status('AAA111', has_result=False) == 'assigned'  # Slot -> assigned
assert slot_filename('Probe A', '03', 'AAA111') == '03_Probe A.tprc'
print('4. Slot-Zuweisung + display_status=assigned OK')

# 5. save_slot_files (lädt .tprc als {Slot}_{Sample}.tprc - Slot VORNE)
# Slots werden JETZT intern vergeben (atomar mit der Dateiarbeit — kein
# Race mit dem Watcher). Erster freier Slot nach dem intern reservierten
# Block (01-05) ist 06.
import_dir = Path(_tmp) / 'TRIOS' / 'Methods'
ok, failed = b.save_slot_files([{'upload_id': 'AAA111', 'sample': 'Probe A'}], import_dir)
assert ok and (import_dir / '06_Probe A.tprc').exists(), f'ok={ok} failed={failed}'
assert b.slot_for('AAA111') == '06', f'Slot muss intern vergeben sein, ist {b.slot_for("AAA111")}'
print(f'5. Slot-Dateien OK: {(import_dir / "06_Probe A.tprc").name} (Slot intern vergeben)')

# 5a. Probe OHNE .tprc darf keinen Slot verbrennen (Bug-Fix: Slots 3-4 statt 1-2)
# CCC333 hat im FakeClient keinen .tprc-Raw-File -> muss fehlschlagen UND Slot 07
# muss für die nächste erfolgreiche Probe frei bleiben.
ok2, failed2 = b.save_slot_files([{'upload_id': 'CCC333', 'sample': 'Probe C'},
                                  {'upload_id': 'BBB222', 'sample': 'Probe B'}], import_dir)
assert len(ok2) == 1 and len(failed2) == 1, f'ok={ok2} failed={failed2}'
assert b.slot_for('BBB222') == '07', f'Probe B muss Slot 07 bekommen (06 nicht verbrannt), ist {b.slot_for("BBB222")}'
assert b.slot_for('CCC333') is None, 'Probe C (ohne tprc) darf keinen Slot haben'
print('5a. Probe ohne .tprc: kein Slot-Verbrauch OK (B -> 07, C -> keiner)')

# 5b. Slot wird bei Statuswechsel auf measured gelöscht (Bug-Fix)
b.assign_slot('BBB222', '05')
assert b.slot_for('BBB222') == '05'
b.set_status('BBB222', 'measured')
assert b.slot_for('BBB222') is None, 'Slot muss bei measured gelöscht werden'
assert b.display_status('BBB222', has_result=True) == 'measured'
print('5b. Slot-Löschung bei measured OK')

# 6. Watcher RESTART-SAFE: Dateien, die VOR App-Start da waren (z.B. TRIOS
# fertig, EXE startet danach), werden beim ersten Tick hochgeladen.
exp = Path(_tmp) / 'TRIOS' / 'Data'
exp.mkdir(parents=True, exist_ok=True)
# '06_Probe A.tri' liegt schon (wie wenn TRIOS vor der EXE fertig war)
(exp / '06_Probe A.tri').write_bytes(b'fake tri')
# file_owner wurde beim save_slot_files gesetzt (06_Probe A.tprc -> AAA111)
b.config['auto_upload'] = True
b.watcher_tick()  # erster Tick: MUSS die vorhandene .tri hochladen (kein Skip)
# '06_Probe A.tri' -> stem 'Probe A_06' -> file_owner['06_Probe A.tprc'] = AAA111
assert b.config.get('uploaded_results', {}).get('06_Probe A.tri'),     'Datei die vor Start da war muss hochgeladen + geloggt werden'
print('6. Restart-sicher: vorhandene .tri beim 1. Tick hochgeladen OK')
# zweiter Tick: kein Doppel-Upload (im Log)
n_before = len(b.config.get('uploaded_results', {}))
b.watcher_tick()
assert len(b.config.get('uploaded_results', {})) == n_before, 'kein Doppel-Upload'
print('6b. Kein Doppel-Upload nach Restart-Tick OK')

# 7. TRIOS-JSON: Watcher erkennt .json, mapped auf Upload (Stem), versioniert Name
import json as _json
exp_json = Path(_tmp) / 'TRIOS' / 'Data'
# Englische TRIOS-JSON mit StartTime -> versionierter Name erwartet
en_json = {
    "Schema": {"Url": "https://software.tainstruments.com/schemas/TRIOSJSONExportSchema"},
    "Sample": {"Name": "Probe A", "PanType": "Platinum HT", "Mass": {"Value": 10.5, "Unit": {"Name": "mg"}}},
    "Procedure": {"Name": "10K to 400", "Steps": [{"Name": "Ramp"}]},
    "StartTime": "2026-09-07T10:30:00",
    "Operators": [{"Name": "OP"}],
    "Results": {"Processed": {
        "Classification": {"Id": "Latest", "Description": "x"},
        "ResultsSteps": [{"Name": "Ramp", "Id": "a"}],
        "ColumnHeaders": {
            "Time_min": {"DisplayName": "Time", "ValueType": "Number", "Unit": {"Name": "min"}},
            "Temperature_°C": {"DisplayName": "Temperature", "ValueType": "Number", "Unit": {"Name": "°C"}},
            "Weight_%": {"DisplayName": "Weight", "ValueType": "Number", "Unit": {"Name": "%"}},
            "Weight_mg": {"DisplayName": "Weight", "ValueType": "Number", "Unit": {"Name": "mg"}},
        },
        "Rows": [
            {"Time_min": 0.0, "Temperature_°C": 30.0, "Weight_%": 100.0, "Weight_mg": 10.5},
            {"Time_min": 1.0, "Temperature_°C": 400.0, "Weight_%": 30.0, "Weight_mg": 3.15},
        ]
    }}
}
# file_owner: nach save_slot_files hat '06_Probe A.tprc' -> AAA111 (aus Test 5)
json_fname = 'Probe A_06.json'
(exp_json / json_fname).write_text(_json.dumps(en_json), encoding='utf-8')
# Watcher: .json ist NEU (vorher nur .tri/.xlsx gesehen)
b.watcher_tick()   # Runde nach dem .tri aus Test 6 — .json ist jetzt neu
# Mapping: 'Probe A_06.json' -> stem 'Probe A_06' -> file_owner['06_Probe A.tprc'] = AAA111
uid_mapped = b._map_result_to_upload(json_fname, exp_json)
assert uid_mapped == 'AAA111', f"JSON-Mapping: erwartet AAA111, habe {uid_mapped}"
# Versionierter Name enthält StartTime
vname = b._json_versioned_name(json_fname, exp_json)
assert '2026-09-07' in vname.replace('_', ' ') or '2026_09_07' in vname, f"Versionierung fehlt: {vname}"
print(f'7. TRIOS-JSON erkannt + Mapping AAA111 + versioniert ({vname}) OK')

# 8. JSON-Mapping via Sample-Name (Fallback ohne Stem-Treffer) + upload_raw Aufruf
class CountingClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.uploaded = []
        self.published = []
    def upload_raw(self, uid, rel, filepath):
        self.uploaded.append((uid, rel))
        return True
    def publish(self, uid, embargo_length=36):
        self.published.append((uid, embargo_length))
        return True
cc = CountingClient()
b2 = Backend(client=cc)
b2.file_owner = dict(b.file_owner)  # '06_Probe A.tprc' -> AAA111 (aus Test 5)
# uploads: nur die Zeile mit sample 'Probe A' (AAA111) — für Sample-Name-Mapping
b2.uploads = [r for r in b.uploads if r['upload_id'] == 'AAA111']
# 'Probe C_99.json' hat KEINEN Stem-Treffer (kein 'Probe C_99.tprc' owner),
# aber JSON Sample.Name = 'Probe A' -> matcht Upload AAA111 (sample 'Probe A')
json_c = 'Probe C_99.json'
(exp_json / json_c).write_text(_json.dumps(en_json), encoding='utf-8')
uid2 = b2._map_result_to_upload(json_c, exp_json)
assert uid2 == 'AAA111', f"Sample-Name-Mapping: erwartet AAA111, habe {uid2}"
# upload_result mit versioniertem Namen -> CountingClient.uploaded
b2.upload_result(uid2, str(exp_json / json_c),
                 versioned_name=b2._json_versioned_name(json_c, exp_json))
assert cc.uploaded and cc.uploaded[0][0] == 'AAA111', f"Upload fehlt: {cc.uploaded}"
print(f'8. JSON Sample-Name-Mapping + Upload OK: {cc.uploaded}')

print('\nALLE BACKEND-TESTS BESTANDEN')

# ── Zusatztests für EXE-Issue-Fixes ────────────────────────────

# Issue #1: Eine NOMAD-Entry-Mainfile '*.archive.json' ist KEIN Messergebnis.
# Vor dem Fix zählte sie als has_json → Uploads mit nur .tprc + archive.json
# standen sofort auf 'measured', obwohl nie gemessen wurde.
class ArchiveJsonClient(FakeClient):
    def list_raw_files(self, uid):
        # AAA111-artiger Upload: .tprc + NOMAD-Mainfile (.archive.json)
        if uid == 'AAA111':
            return [{'name': 'Sample.tprc', 'size': 2550, 'is_file': True},
                    {'name': 'AAA111.archive.json', 'size': 500, 'is_file': True}]
        return []

b3 = Backend(client=ArchiveJsonClient())
b3.config['sample_status'] = {}    # frühere Tests setzten AAA111 auf received
b3.config['slot_assignments'] = {}  # ...und auf Slot 01 (→ assigned statt pending)
rows3 = b3.refresh()
a3 = next(r for r in rows3 if r['upload_id'] == 'AAA111')
assert not a3['has_json'], f'archive.json darf nicht als Ergebnis zählen: {a3["has_json"]}'
assert not a3['has_result'], f'has_result muss False sein: {a3["has_result"]}'
assert b3.display_status('AAA111', a3['has_result']) == 'pending', \
    'Upload mit nur .tprc+archive.json muss pending sein, nicht measured'
print('FIX #1: .archive.json zählt nicht als Ergebnis → kein Sofort-measured OK')

# Issue #4: download_tprc soll bei vergebenem Slot {Sample}_{Slot}.tprc
# speichern (nicht den rohen Upload-Namen).
imp4 = Path(_tmp) / 'TRIOS' / 'Methods4'
imp4.mkdir(parents=True, exist_ok=True)
b4 = Backend(client=FakeClient())
b4.refresh()
b4.assign_slot('AAA111', '07')
saved4 = b4.download_tprc('AAA111', import_dir=imp4)
assert saved4 and Path(saved4[0]).name == '07_Probe A.tprc', \
    f'Slot muss in den Dateinamen: {saved4}'
assert b4.file_owner.get('07_Probe A.tprc') == 'AAA111'
print(f'FIX #4: download_tprc mit Slot → {Path(saved4[0]).name} OK')
# ohne Slot bleibt der Originalname (BBB222 hat .tprc, aber keinen Slot)
imp4b = Path(_tmp) / 'TRIOS' / 'Methods4b'
imp4b.mkdir(parents=True, exist_ok=True)
saved4b = b4.download_tprc('BBB222', import_dir=imp4b)
assert saved4b and Path(saved4b[0]).name == 'Sample.tprc', f'ohne Slot Originalname: {saved4b}'
print('FIX #4b: download_tprc ohne Slot → Originalname OK')

# Issue #3: has_result (nicht has_tri) entscheidet über measured — auch wenn
# nur eine TRIOS-JSON (.json) als Ergebnis da ist, kein .tri.
class JsonResultClient(FakeClient):
    def list_raw_files(self, uid):
        if uid == 'AAA111':
            return [{'name': 'Sample.tprc', 'size': 2550, 'is_file': True},
                    {'name': 'Probe A_01.json', 'size': 200, 'is_file': True}]
        return []

b5 = Backend(client=JsonResultClient())
b5.config['sample_status'] = {}    # Altlasten aus früheren Tests entfernen
b5.config['slot_assignments'] = {}
rows5 = b5.refresh()
a5 = next(r for r in rows5 if r['upload_id'] == 'AAA111')
assert a5['has_json'] and a5['has_result'] and not a5['has_tri']
assert b5.display_status('AAA111', a5['has_result']) == 'measured'
print('FIX #3: has_result erkennt reine JSON-Ergebnisse → measured OK')

# E2E-Race: upload_result muss processing asynchron triggern (nicht im
# UI-Thread blockieren) und NUR wenn der Upload idle ist.
import time as _time
class BusyClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.busy_calls = 0
    def wait_until_idle(self, uid, timeout=180, poll=3):
        self.busy_calls += 1
        return True  # sofort idle (Fake)

b6 = Backend(client=BusyClient())
b6.config['sample_status'] = {}
b6.config['slot_assignments'] = {}
# A queue entry left over from an earlier test would make the dedupe path
# return early - this test is about ONE fresh upload, so start clean.
b6.config['work_queue'] = []
b6.refresh()
res6 = Path(_tmp) / 'TRIOS' / 'Data6'
res6.mkdir(parents=True, exist_ok=True)
f6 = res6 / 'Probe A.json'
f6.write_text('{"Sample": {"Name": "Probe A"}}', encoding='utf-8')
b6.upload_result('AAA111', str(f6))
_time.sleep(6.5)  # Daemon-Thread: 5s PUT-Registrierungs-Puffer + Trigger
assert getattr(b6.client, 'triggers', []) == ['AAA111'], \
    f'upload_result muss trigger_process auslösen: {getattr(b6.client, "triggers", [])}'
assert b6.client.busy_calls >= 1, 'wait_until_idle muss vor dem Trigger laufen'
print('E2E-RACE: upload_result → wait_until_idle + async trigger_process OK')

# 5c. Slots folgen dem Eingangsdatum, nicht der Reihenfolge der Liste
# (AAA111 kam am 2026-08-01, BBB222 am 2026-08-02 - der aeltere Antrag bekommt
# die kleinere Nummer, auch wenn die Liste umgekehrt uebergeben wird).
b.config['slot_assignments'] = {}
ok3, failed3 = b.save_slot_files([{'upload_id': 'BBB222', 'sample': 'Probe B'},
                                  {'upload_id': 'AAA111', 'sample': 'Probe A'}], import_dir)
assert b.slot_for('AAA111') == '06', f'Probe A (01.08.) muss Slot 06 bekommen, hat {b.slot_for("AAA111")}'
assert b.slot_for('BBB222') == '07', f'Probe B (02.08.) muss Slot 07 bekommen, hat {b.slot_for("BBB222")}'
assert not failed3, failed3
from backend import by_registration, EXTERNAL_SLOTS
rows_sorted = by_registration([
    {'upload_id': 'C', 'upload_create_time': '2026-08-03T10:00:00'},
    {'upload_id': 'A', 'upload_create_time': '2026-08-01T10:00:00'},
    {'upload_id': 'B', 'upload_create_time': '2026-08-02T10:00:00'},
])
assert [r['upload_id'] for r in rows_sorted] == ['A', 'B', 'C'], rows_sorted
assert EXTERNAL_SLOTS == 5, f'fuenf intern reservierte Slots, nicht {EXTERNAL_SLOTS}'
print('Slots: Reihenfolge nach Eingangsdatum ok, intern reserviert =', EXTERNAL_SLOTS)

# ── 8. Bediener-Identitaet: NOMAD-Konto statt PIN (check_identity.py) ──
# Der PIN-Roster ist entfernt. Hier nur die Kopplung, die die App braucht:
# ohne Konto+Token kein Bediener, mit beiden der Kontoname im Kommentar.
import backend as B
import operator_identity as _oi
_tmpop = Path(tempfile.mkdtemp(prefix='tga_op_'))
_orig_cfg_file = B.CONFIG_FILE
B.CONFIG_FILE = _tmpop / '.tga_nomad_config.json'
bop = B.Backend(client=None)
bop.config = {'trios_export_dir': str(_tmpop / 'Data')}

assert bop.current_operator() is None, 'ohne Anmeldung kein Operator'
assert bop.operator_signed_in() is False
_oi.sign_in(bop.config, 'Martin Schramm', 'nomad_pat_' + 'x' * 43)
assert bop.current_operator() == 'Martin Schramm', bop.current_operator()
assert bop.operator_signed_in() is True
bop.save_operator_comment('UID1', 'Tiegel war noch warm')
assert bop.config['operator_comments']['UID1'][0]['by'] == 'Martin Schramm'
_oi.sign_out(bop.config)
assert bop.current_operator() is None, 'nach Abmelden kein Operator'
assert not hasattr(bop, 'check_pin'), 'PIN ist entfernt'
print('Identitaet: Konto aus NOMAD, PIN entfernt OK')

print('Status/Auto-measured, Dateiname mit Slot vorne ok')

# Pfad zurueckstellen UND die dort hinterlegte Anmeldung entfernen: test_ui.py
# startet die App im selben Prozess und muss ihre eigene, leere Konfiguration
# sehen - ein Konto aus diesem Test liesse das Anmelde-Tor verschwinden.
B.CONFIG_FILE = _orig_cfg_file
if B.CONFIG_FILE.exists():
    _left = load_config()
    _left.pop('operator_account', None)
    _left.pop('nomad_pat', None)
    if _left.get('operators'):
        _left.pop('operators', None)
    save_config(_left)


print('\nALLE ISSUE-FIX-TESTS BESTANDEN')


# ── DIT-283: erste Slots sind fuer die INTERNE Nutzung reserviert ──────────
def test_dit283_internal_slots(tmp_path, monkeypatch):
    """Automatic numbering starts after the reserved block; manual entry warns.

    num_pans=30, external_slots=5 (legacy key): next_free_slot must start at
    06, six samples fill 06..11, and a manual assignment into 01..05 is still
    possible but flagged so the UI can show a warning.
    """
    import copy
    import backend as B

    monkeypatch.setattr(B, 'CONFIG_FILE', tmp_path / '.tga_nomad_config.json')
    b = B.Backend(client=None)
    b.config = copy.deepcopy(B.DEFAULT_CONFIG)
    b.config.update({'num_pans': 30, 'external_slots': 5,
                     'slot_assignments': {}, 'sample_status': {},
                     'work_queue': []})

    # New concept names exist; legacy aliases stay thin.
    assert B.internal_slots(b.config) == 5
    assert B.internal_slot_range(b.config) == '01-05'
    assert B.external_slots(b.config) == B.internal_slots(b.config)
    assert B.external_slot_range(b.config) == B.internal_slot_range(b.config)

    # 1. Automatic numbering starts AFTER the reserved block.
    assert b.next_free_slot() == '06'

    # 2. Six samples fill 06..11.
    slots = []
    for i in range(6):
        uid = f'DIT{i}'
        slot = b.next_free_slot()
        assert slot is not None
        slots.append(slot)
        assert b.assign_slot(uid, slot)['ok']
    assert slots == ['06', '07', '08', '09', '10', '11']
    assert [b.slot_for(f'DIT{i}') for i in range(6)] == slots

    # 3. next_free_slot never hands out the reserved 01..05 block.
    reserved_block = {f'{n:02d}' for n in range(1, 6)}
    assert b.next_free_slot() not in reserved_block
    assert b.next_free_slot() == '12'

    # 4. A deliberate manual assignment into the block is allowed and flagged.
    result = b.assign_slot('DIT-MANUAL', '03')
    assert result == {'ok': True, 'reserved': True}
    assert b.slot_for('DIT-MANUAL') == '03'
    assert b.next_free_slot() == '12'      # still skipped for automatic use


# ── DIT-287: Datums-Reihenfolge fuer Board UND Liste ───────────────────────
# Die Eingabe kommt absichtlich unsortiert (Mitte, neueste, aelteste). Der
# Standard ist "neueste zuerst"; die Wahl liegt in der Config und wird auch
# von der Liste benutzt. Ein Slot darf die Position NICHT veraendern.
import copy as _copy
import backend as _B


class _OrderClient:
    """Fake NOMAD: only upload dates matter for this test."""

    def __init__(self, dates):
        self.dates = dates

    def list_uploads(self, per_page=100):
        return [{'upload_id': uid, 'upload_name': uid,
                 'upload_create_time': ts, 'entries': 1}
                for uid, ts in self.dates]

    def list_upload_entries(self, uid):
        return [{'entry_metadata': {
            'entry_type': 'TgaMeasurement',
            'main_author': {'user_id': 'u1', 'name': 'Order Test'},
            'data': {'sample': {'sample_name': uid},
                     'procedure_name': '10K_min'}}}]

    def list_raw_files(self, uid):
        return []


_dates = [('MID', '2026-02-03T10:00:00'),
          ('NEW', '2026-02-06T10:00:00'),
          ('OLD', '2026-02-01T10:00:00'),
          ('D2', '2026-02-02T10:00:00'),
          ('D4', '2026-02-04T10:00:00'),
          ('D5', '2026-02-05T10:00:00')]
NEWEST = ['NEW', 'D5', 'D4', 'MID', 'D2', 'OLD']
OLDEST = list(reversed(NEWEST))
_orig_cfg_file = _B.CONFIG_FILE
_orig_cfg_dir = Path(tempfile.mkdtemp(prefix='tga_dit287_'))
_B.CONFIG_FILE = _orig_cfg_dir / '.tga_nomad_config.json'
bo = _B.Backend(client=_OrderClient(_dates))
bo.config = _copy.deepcopy(_B.DEFAULT_CONFIG)
bo.config.update({'sort_order': 'newest', 'sample_status': {},
                  'slot_assignments': {}, 'work_queue': [],
                  'measured_last_n': 5})

# Default: refresh and both views are newest-first.
rows287 = bo.refresh()
assert [r['upload_id'] for r in rows287] == NEWEST, rows287
import ui_board as _board
import ui_list as _list
assert [r['upload_id'] for r in _board.column_rows(bo, 'pending')] == NEWEST
_list._sort = ('created', False)
assert [r['upload_id'] for r in _list.sort_rows(bo.uploads, bo)] == NEWEST

# Putting a sample in a pan slot must not move it in the date order.
bo.assign_slot('MID', '06')
assert [r['upload_id'] for r in bo._sort_rows(bo.uploads)] == \
    NEWEST, 'a slot must not reorder the board'
# Back to all-pending for the column-order assertions below.
bo.clear_slot('MID')
bo.config['sample_status'] = {}

# Switching the persisted config value flips refresh, board and list.
bo.set_sort_order('oldest')
assert bo.config['sort_order'] == 'oldest'
assert load_config()['sort_order'] == 'oldest', 'sort order must survive a restart'
rows287 = bo.refresh()
assert [r['upload_id'] for r in rows287] == OLDEST, rows287
assert [r['upload_id'] for r in _board.column_rows(bo, 'pending')] == OLDEST
assert [r['upload_id'] for r in _list.sort_rows(bo.uploads, bo)] == OLDEST

# Measured column: the cut picks the NEWEST N before displaying them.
bo.config['sample_status'] = {
    uid: {'status': 'measured', 'ts': '2026-02-07T10:00:00'}
    for uid, _ts in _dates}
bo.config['measured_last_n'] = 5
bo.set_sort_order('newest')
assert [r['upload_id'] for r in _board.measured_rows(bo)] == NEWEST[:5]
bo.set_sort_order('oldest')
# Newest five are still selected; only their display order changes (OLD stays out).
assert [r['upload_id'] for r in _board.measured_rows(bo)] == list(reversed(NEWEST[:5]))
print('DIT-287: Datums-Sortierung (newest/oldest, Board+Liste) + Measured-Cut OK')

_B.CONFIG_FILE = _orig_cfg_file


# ── DIT-290: batch .tseq is written into the configured TPRC folder ────────
def test_dit290_batch_export_writes_into_configured_folder(tmp_path, monkeypatch):
    """The batch must land in trios_import_dir, never in a download/temp folder.

    The browser's save dialog starts in the Windows user profile, so the app
    does not offer the already-written file for download at all. This test pins
    the backend half of that promise: the returned path is inside the folder
    from Settings and the name is deterministic (first-last pan + count).
    """
    import copy
    import backend as B

    monkeypatch.setattr(B, 'CONFIG_FILE', tmp_path / '.tga_nomad_config.json')

    # The builder needs its empty TRIOS template; use the one shipped with the
    # repo so the test does not depend on a developer's Downloads folder.
    plugin_dir = Path(__file__).resolve().parents[2] / 'nomad' / 'plugins'
    monkeypatch.syspath_prepend(str(plugin_dir))
    import tprc_builder
    template = plugin_dir / 'sample_files' / 'empty.tprc'
    monkeypatch.setattr(tprc_builder, 'TEMPLATE_PATH', template)
    monkeypatch.setattr(tprc_builder, 'FALLBACK_TEMPLATE', template)

    folder = tmp_path / 'TRIOS' / 'Methods'
    folder.mkdir(parents=True)
    b = B.Backend(client=None)
    b.config = copy.deepcopy(B.DEFAULT_CONFIG)
    b.config.update({
        'trios_import_dir': str(folder),
        'slot_assignments': {'UID-A': {'slot': '06'},
                             'UID-B': {'slot': '07'}},
        'sample_gas': {},
    })
    b.uploads = [
        {'upload_id': 'UID-A', 'sample': 'Probe A', 'procedure': '10K_min',
         'segments': [{'m_def': 'instrument_data.schema.RampSegment', 'end_temp': 400, 'rate': 10}]},
        {'upload_id': 'UID-B', 'sample': 'Probe B', 'procedure': '10K_min',
         'segments': [{'m_def': 'instrument_data.schema.RampSegment', 'end_temp': 400, 'rate': 10}]},
    ]

    result = b.export_batch_tseq(['UID-A', 'UID-B'])
    assert result['ok'], result
    target = Path(result['file'])
    assert target.parent.resolve() == folder.resolve(), \
        f'batch must be written inside {folder}, got {target}'
    assert target.name == 'Batch_06-07_2samples.tseq', target.name
    assert target.exists(), target

    # A second export of the same selection keeps the same name (no timestamp,
    # random suffix or temp-folder hop).
    again = b.export_batch_tseq(['UID-B', 'UID-A'])
    assert again['ok'], again
    assert Path(again['file']).name == target.name, again['file']
    assert Path(again['file']).parent.resolve() == folder.resolve()


# ── DIT-282: a running app picks up the NOMAD sign-in by itself ────────────
def test_dit282_pick_up_operator_login(tmp_path, monkeypatch):
    """The running app adopts a sign-in written into the config file.

    This is the REGRESSION for "nothing happens after NOMAD sign-in, the
    operator has to restart the EXE": a Backend instance that was built before
    the sign-in holds an old config copy. The browser tab writes account + PAT
    into the file; ``pick_up_operator_login`` must read it, report the operator
    and replace the client with one bound to the new token - no restart.
    """
    import copy
    import backend as B

    monkeypatch.setattr(B, 'CONFIG_FILE', tmp_path / '.tga_nomad_config.json')

    seed = copy.deepcopy(B.DEFAULT_CONFIG)
    seed.update({'nomad_url': 'https://nomad.example',
                 'operator_account': {}, 'nomad_pat': ''})
    B.save_config(seed)

    # The app process starts before anybody signs in.
    b = B.Backend(client=None)
    assert b.current_operator() is None
    assert b.operator_signed_in() is False
    assert b.client is None
    # First poll establishes the file's change marker.
    assert b.pick_up_operator_login() is False

    # A ~1 Hz poll must not parse the unchanged config file again.
    calls = []
    original_load = B.load_config
    monkeypatch.setattr(
        B, 'load_config', lambda: (calls.append(1), original_load())[1])
    assert b.pick_up_operator_login() is False
    assert calls == [], 'unchanged config must not be re-read by the timer'

    # The landing page wrote the verified NOMAD account and PAT into the file.
    fresh = original_load()
    fresh['operator_account'] = {'name': 'Martin Schramm',
                                 'since': '2026-12-02T10:00:00'}
    fresh['nomad_pat'] = 'nomad_pat_' + 'x' * 43
    B.save_config(fresh)

    # Still the old in-memory copy - exactly the state that used to need a
    # restart. The pick-up call is all the gate timer does.
    assert b.current_operator() is None
    assert b.pick_up_operator_login() is True
    assert b.current_operator() == 'Martin Schramm'
    assert b.operator_signed_in() is True
    assert calls == [1], 'the changed file is read exactly once'

    # A FRESH client bound to the new PAT, so the board can work immediately.
    assert isinstance(b.client, B.NomadClient)
    assert b.client.pat == fresh['nomad_pat']
    assert b.client.base_url == 'https://nomad.example'

    # Later polls keep the same client and do not touch the file again.
    client = b.client
    assert b.pick_up_operator_login() is True
    assert b.client is client
    assert calls == [1]


# ── Detail panel download button ────────────────────────────────────────────
# The button failed on every click ("'function' object has no attribute
# 'io_bound'"). Its .tprc path is download_tprc (tested elsewhere); these pin
# the two helpers it added.
class _RawClient:
    def __init__(self):
        self.calls = []

    def download_raw_bytes(self, uid, rel):
        self.calls.append((uid, rel))
        return b'result-bytes'


def test_save_raw_copy_writes_to_folder_and_keeps_existing(tmp_path, monkeypatch):
    import copy
    import backend as B
    monkeypatch.setattr(B, 'CONFIG_FILE', tmp_path / '.tga_nomad_config.json')
    b = B.Backend(client=_RawClient())
    b.config = copy.deepcopy(B.DEFAULT_CONFIG)
    folder = tmp_path / 'Downloads'

    first = Path(b.save_raw_copy('UID-A', 'results/Probe_A.tri', folder))
    assert first == folder / 'Probe_A.tri'
    assert first.read_bytes() == b'result-bytes'
    assert b.client.calls == [('UID-A', 'results/Probe_A.tri')]

    # A second download never overwrites the first: browser-style " (1)".
    second = Path(b.save_raw_copy('UID-A', 'results/Probe_A.tri', folder))
    assert second == folder / 'Probe_A (1).tri'
    assert first.exists() and second.exists()
    assert not list(folder.glob('.tmp_*'))


def test_save_raw_copy_defaults_to_downloads_not_results(tmp_path, monkeypatch):
    """The Results folder is watched and uploaded - a copy must never land there."""
    import copy
    import backend as B
    monkeypatch.setattr(B, 'CONFIG_FILE', tmp_path / '.tga_nomad_config.json')
    monkeypatch.setattr(B.Path, 'home', classmethod(lambda cls: tmp_path))
    b = B.Backend(client=_RawClient())
    b.config = copy.deepcopy(B.DEFAULT_CONFIG)
    b.config['trios_export_dir'] = str(tmp_path / 'Results')

    target = Path(b.save_raw_copy('UID-A', 'Probe_A.json'))
    assert target.parent == tmp_path / 'Downloads'
    assert not (tmp_path / 'Results').exists()


def test_tprc_files_in_folder_lists_only_present_files_of_that_upload(tmp_path, monkeypatch):
    import copy
    import backend as B
    monkeypatch.setattr(B, 'CONFIG_FILE', tmp_path / '.tga_nomad_config.json')
    b = B.Backend(client=None)
    b.config = copy.deepcopy(B.DEFAULT_CONFIG)
    b.config['trios_import_dir'] = str(tmp_path)
    (tmp_path / 'Probe_A_03.tprc').write_bytes(b'x')
    (tmp_path / 'Probe_B.tprc').write_bytes(b'x')
    b.file_owner = {'Probe_A_03.tprc': 'UID-A', 'Probe_B.tprc': 'UID-B',
                    'Gone.tprc': 'UID-A', 'Probe_A.tri': 'UID-A'}
    assert b.tprc_files_in_folder('UID-A') == ['Probe_A_03.tprc']
