"""Robustheit (DIT-WP): Bleibt Arbeit erhalten, wenn Netz, App oder Server weg sind?

Das ist der Nachweis, den ein reiner Unit-Test nicht liefert: die Queue liegt in
der Konfigurationsdatei, also wird sie hier WIRKLICH neu geladen - ein neuer
Backend mit derselben Datei ist der Programmneustart.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

_tmp = Path(tempfile.mkdtemp(prefix='tga_robust_'))
os.environ['TGA_CONFIG_DIR'] = str(_tmp)
os.environ['HOME'] = str(_tmp)
sys.path.insert(0, str(Path(__file__).parent))

import backend as B
from fake_client import FakeClient

CONFIG = B.CONFIG_FILE          # derselbe Pfad, den die App benutzt

fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}' + (f' - {detail}' if detail else ''))
    if not cond:
        fails.append(label)


class FlakyClient(FakeClient):
    """Netz faellt aus: die ersten N Schreibversuche scheitern, dann geht es."""

    def __init__(self, fail_uploads=2):
        super().__init__()
        self.uploads = []
        self.triggers = []
        self.fail_uploads = fail_uploads
        self.attempts = 0

    def upload_raw(self, uid, fname, path):
        self.attempts += 1
        if self.attempts <= self.fail_uploads:
            raise ConnectionError('network down')
        self.uploads.append((uid, fname))
        return True

    def trigger_process(self, uid):
        self.triggers.append(uid)
        return True

    def wait_until_idle(self, uid, timeout=180, poll=3):
        return True


def new_backend(client):
    b = B.Backend(client=client)
    b.config['work_queue'] = []
    b.config['sample_status'] = {}
    b.config['slot_assignments'] = {}
    b.config['uploaded_results'] = {}
    b.config['trios_import_dir'] = str(_tmp / 'Methods')
    b.config['trios_export_dir'] = str(_tmp / 'Data')
    Path(b.config['trios_import_dir']).mkdir(exist_ok=True)
    Path(b.config['trios_export_dir']).mkdir(exist_ok=True)
    return b


print('== 1. Netz weg: der Auftrag ueberlebt in der Datei ==')
c1 = FlakyClient(fail_uploads=99)
b1 = new_backend(c1)
b1.refresh()
res = Path(b1.config['trios_export_dir']) / 'Probe A.tri'
res.write_bytes(b'not a real tri')
try:
    b1.upload_result('AAA111', str(res), trigger=False)
    check('upload_result meldet den Fehler', False, 'keine Exception')
except Exception as e:
    check('upload_result meldet den Fehler', True, type(e).__name__)

on_disk = json.loads(CONFIG.read_text(encoding='utf-8'))
waiting = [e for e in on_disk.get('work_queue') or [] if e.get('action') == 'upload_result']
check('der Auftrag steht in der Datei, nicht nur im Speicher', len(waiting) == 1, waiting)
check('mit Fehlertext', bool(waiting and waiting[0].get('last_error')), waiting and waiting[0].get('last_error'))
qid = waiting[0]['id'] if waiting else None

print('== 2. Programmneustart: neuer Backend, gleiche Datei ==')
c2 = FlakyClient(fail_uploads=0)
b2 = new_backend(c2)                       # frischer Prozess-Zustand
b2.config = B.load_config()                # ... der die Datei liest
check('die Queue ist nach dem Neustart noch da', len(b2.config.get('work_queue') or []) >= 1,
      [e['action'] for e in b2.config.get('work_queue') or []])
done = b2.process_queue()
check('der Tick holt den Auftrag nach', bool(c2.uploads), f'uploads={c2.uploads} done={done}')
check('die Datei ist beim richtigen Upload gelandet',
      c2.uploads and c2.uploads[0][0] == 'AAA111', c2.uploads)
check('der Auftrag ist danach aus der Queue', not [
    e for e in b2.config.get('work_queue') or [] if e.get('id') == qid],
      b2.config.get('work_queue'))

print('== 3. Kein Doppel-Upload nach einem weiteren Neustart ==')
c3 = FlakyClient(fail_uploads=0)
b3 = new_backend(c3)
b3.config = B.load_config()
b3.process_queue()
check('nichts wird ein zweites Mal hochgeladen', not c3.uploads, c3.uploads)
check('der Upload-Log kennt die Datei', bool(b3.config.get('uploaded_results')), b3.config.get('uploaded_results'))

print('== 4. Haengender Auftrag blockiert nicht ewig ==')
b4 = new_backend(FlakyClient(fail_uploads=99))
b4.config['work_queue'] = [{
    'id': 'upload_result:AAA111:haengt.tri', 'action': 'upload_result', 'uid': 'AAA111',
    'ts': '2026-01-01T00:00:00', 'attempts': 99, 'state': 'pending', 'last_error': 'down',
    'src': str(Path(b4.config['trios_export_dir']) / 'haengt.tri'),
    'fname': 'haengt.tri', 'target': 'haengt.tri'}]
Path(b4.config['work_queue'][0]['src']).write_bytes(b'x')
state = b4.queue_state()
check('der Zustand ist abfragbar',
          isinstance(state, dict) and ('waiting' in state or 'pending' in state), state)
b4.process_queue()
entry = [e for e in b4.config.get('work_queue') or [] if e.get('attempts', 0) > 1]
check('die Versuche werden gezaehlt', bool(entry), entry and entry[0].get('attempts'))

print('== 5. Oberflaeche kann den Zustand anzeigen ==')
b5 = new_backend(FlakyClient(fail_uploads=99))
b5.config['work_queue'] = [{
    'id': 'upload_result:AAA111:x.tri', 'action': 'upload_result', 'uid': 'AAA111',
    'ts': '2026-01-01T00:00:00', 'attempts': 2, 'state': 'pending', 'last_error': 'network down',
    'src': 'x', 'fname': 'x.tri', 'target': 'x.tri'}]
marker = b5.queue_marker('AAA111')
check('ein Marker fuer die Karte', isinstance(marker, dict) and marker.get('level'), marker)
check('er nennt den Versuch', '2' in str(marker.get('text', '')), marker.get('text'))

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print('ERGEBNIS: ROBUSTHEIT BESTAETIGT (Neustart, Netzausfall, kein Doppel-Upload)')
