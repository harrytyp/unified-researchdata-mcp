"""Raumt die App auf, was fruehere Sitzungen liegen lassen?

Gemessen auf diesem PC: 33 _MEI-Ordner mit 688 MB nach einem Tag Testen.
Ursachen: hart beendete Prozesse und - beim Update - das absichtliche Beenden
der alten App. Der Test prueft die Aufraeumfunktion aus main.py gegen echte
Ordner, in einem eigenen TEMP-Verzeichnis.
"""
import ast
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MAIN = Path('C:/Users/go75bel/urm-work/unified-researchdata-mcp/tga/tga_v2/main.py')
fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK" if cond else "FAIL"}] {label}' + (f' - {detail}' if detail else ''))
    if not cond:
        fails.append(label)


# Nur die eine Funktion laden: main.py importiert beim Start NiceGUI.
src = MAIN.read_text(encoding='utf-8')
fn = next(n for n in ast.parse(src).body
          if isinstance(n, ast.FunctionDef) and n.name == '_clean_stale_bundles')
ns = {'os': os, 'sys': sys, 'time': time, 'shutil': shutil,
      'subprocess': subprocess, 'tempfile': tempfile, 'Path': Path}
exec(compile(ast.Module(body=[fn], type_ignores=[]), '<clean>', 'exec'), ns)
clean = ns['_clean_stale_bundles']

print('== 1. Im Quelltextbetrieb passiert nichts ==')
sys.frozen = False
check('ohne gefrorene App kein Loeschen', clean() == 0)

print('\n== 2. Alte Ordner gehen, junge bleiben ==')
work = Path(tempfile.mkdtemp(prefix='mei_sweep_'))
own = work / '_MEI000009999'
own.mkdir()
old_dir = work / '_MEI000000001'
new_dir = work / '_MEI000000002'
for d in (old_dir, new_dir):
    d.mkdir()
    (d / 'payload.bin').write_bytes(b'x' * 1024)
long_ago = time.time() - 3 * 24 * 3600
os.utime(old_dir, (long_ago, long_ago))

sys.frozen = True
sys._MEIPASS = str(own)
# Der Sweep fragt per PowerShell, ob eine TGA_Operator.exe laeuft, und haelt
# sich dann zurueck (richtig so). Fuer den Test muss eine laufende Instanz
# ausgeblendet werden - sonst prueft er die Umgebung, nicht die Logik.
_real_run = ns['subprocess'].run
class _NoProcs:
    stdout = b''
    returncode = 0
ns['subprocess'].run = lambda *a, **k: _NoProcs()
saved_env = {k: os.environ.get(k) for k in ('TMP', 'TEMP')}
os.environ['TMP'] = str(work)
os.environ['TEMP'] = str(work)

removed = clean(max_age_hours=24)
check('der alte Ordner wurde entfernt', not old_dir.exists(), f'entfernt={removed}')
check('der junge Ordner bleibt', new_dir.exists())
check('der eigene Bundle-Ordner bleibt', own.exists())
check('Rueckgabewert zaehlt die Loeschung', removed == 1, removed)

print('\n== 3. Laeuft eine App aus einem ANDEREN Pfad, wird nichts angefasst ==')
other = work / '_MEI000000003'
other.mkdir()
os.utime(other, (long_ago, long_ago))
real_run = subprocess.run


def fake_run(args, **kw):
    class R:
        # fremdes Image: anderer Pfad als sys.executable
        stdout = ('1234|C:' + os.sep + 'Somewhere' + os.sep + 'Else'
                  + os.sep + 'TGA_Operator.exe' + chr(10)).encode('utf-8')
        returncode = 0
    return R()


ns['subprocess'].run = fake_run
try:
    removed = clean(max_age_hours=24)
finally:
    ns['subprocess'].run = real_run
check('bei fremdem Image wird nicht geloescht', other.exists(), f'entfernt={removed}')

print('\n== 4. Ein gesperrter Ordner bricht nichts ==')
ghost = work / '_MEI000000004'
ghost.mkdir()
os.utime(ghost, (long_ago, long_ago))
real_rmtree = shutil.rmtree


def blocked(path, **kw):
    raise OSError('locked by another process')


ns['shutil'].rmtree = blocked
try:
    removed = clean(max_age_hours=24)
    ok = True
except Exception as e:                      # noqa: BLE001
    ok = False
    print('   Ausnahme:', e)
finally:
    ns['shutil'].rmtree = real_rmtree
check('ein gesperrter Ordner wird uebersprungen', ok)
check('er bleibt liegen, statt zu verschwinden', ghost.exists())

for k, v in saved_env.items():
    if v is None:
        os.environ.pop(k, None)
    else:
        os.environ[k] = v
sys.frozen = False
shutil.rmtree(work, ignore_errors=True)

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print('ERGEBNIS: Aufraeumen geprueft')
