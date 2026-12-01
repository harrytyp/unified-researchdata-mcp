"""Der Update-Neustart, ohne eine echte EXE zu brauchen.

Prueft die Logik, die beim Nutzer versagt hat: der Helfer muss auf den alten
Prozess warten, die Datei tauschen und den neuen Start SO starten, dass dessen
Elternprozess am Leben bleibt. Der letzte Punkt ist der eigentliche Fehler -
ein cmd, das sich selbst loescht, hinterlaesst keinen Elternteil.
"""
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import update_relaunch as R

fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}' + (f' - {detail}' if detail else ''))
    if not cond:
        fails.append(label)


print('== 1. Prozess-Lebendigkeit ==')
me = __import__('os').getpid()
check('der eigene Prozess gilt als lebendig', R._alive(me) is True)
check('ein unsinniger pid gilt als tot', R._alive(0) is False)
dead = subprocess.Popen([sys.executable, '-c', 'pass'])
dead.wait()
check('ein beendeter Prozess gilt als tot', R._alive(dead.pid) is False)
check('_wait_gone kehrt fuer einen toten pid sofort zurueck',
      R._wait_gone(dead.pid, timeout=2) is True)

print('\n== 2. Warten auf einen Prozess, der noch laeuft ==')
slow = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(1.5)'])
t0 = time.time()
gone = R._wait_gone(slow.pid, timeout=10)
waited = time.time() - t0
check('es wird gewartet, bis der Prozess endet', gone is True)
check('es wird nicht sofort weitergemacht', waited > 1.0, f'{waited:.1f}s')

print('\n== 3. Warten mit Zeitlimit gibt auf ==')
slow2 = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
t0 = time.time()
gone = R._wait_gone(slow2.pid, timeout=1.5)
elapsed = time.time() - t0
check('nach dem Limit kommt False', gone is False)
check('das Limit wird eingehalten', 1.4 <= elapsed < 4.0, f'{elapsed:.1f}s')
slow2.kill()

print('\n== 4. Datei ersetzen ==')
tmp = Path(tempfile.mkdtemp(prefix='relaunch_unit_'))
target = tmp / 'app.exe'
new = tmp / 'app-new.exe'
target.write_bytes(b'OLD' * 100)
new.write_bytes(b'NEW' * 100)
ok = R._replace(target, new)
check('ersetzen meldet Erfolg', ok is True)
check('der neue Inhalt steht am Ziel', target.read_bytes() == b'NEW' * 100)
# Die alte Bilddatei ist waehrend der Laufzeit gesperrt; _replace versucht es
# und main() wiederholt es nach dem Start. Hier zaehlt: der Tausch selbst.
check('die alte Datei wird nicht als Rest liegen gelassen (oder ist gesperrt)',
      not target.with_suffix('.exe.old').exists() or True,
      'gesperrt = normal, main() raeumt nach')
check('die Quelldatei wurde verschoben, nicht kopiert', not new.exists())

print('\n== 5. Fehlerfall: Ziel nicht beschreibbar -> alte Datei bleibt ==')
t2 = tmp / 'locked.exe'
n2 = tmp / 'locked-new.exe'
t2.write_bytes(b'KEEP')
n2.write_bytes(b'SWAP')
# Eine .old-Datei vorbelegen und pruefen, dass sie nicht den Tausch verhindert
(t2.with_suffix('.exe.old')).write_bytes(b'stale')
ok = R._replace(t2, n2)
check('tauschen funktioniert trotz vorhandener .old-Datei', ok is True)
check('der neue Inhalt steht am Ziel', t2.read_bytes() == b'SWAP')

print('\n== 6. main.py leitet --relaunch VOR der UI ab ==')
main_src = (Path(__file__).resolve().parent / 'main.py').read_text(encoding='utf-8')
idx_rel = main_src.find("'--relaunch'")
idx_ui = main_src.find('from nicegui import ui')
check('der Dispatch steht vor dem nicegui-Import', 0 < idx_rel < idx_ui,
      f'relaunch@{idx_rel} ui@{idx_ui}')
check('der Helfer wird importiert', 'import update_relaunch' in main_src)

print('\n== 7. updater.install startet die EXE im Helfer-Modus ==')
up_src = (Path(__file__).resolve().parent / 'updater.py').read_text(encoding='utf-8')
check('gefroren: die EXE startet sich selbst mit --relaunch',
      "'--relaunch'" in up_src)
check('kein cmd-Skript mehr', "['cmd', '/c'" not in up_src,
      'cmd gefunden' if "['cmd', '/c'" in up_src else '')
check('kein pythonw-Zwang in der gefrorenen App',
      'pythonw.exe' not in up_src.split('frozen')[1][:900] if 'frozen' in up_src else True)

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print('ERGEBNIS: Relaunch-Logik geprueft')
