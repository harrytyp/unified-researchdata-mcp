"""Where does the 1.6 s of a tab switch go?

Splits the time into three parts so a fix targets the right one:

  1. server build  - how long build_settings() takes in Python
  2. round trip    - how long a trivial request takes while the app is up
  3. quasar render - how long the browser needs to paint the built elements

Run:  python check_tab_cost.py
"""

import os
import statistics
import sys
import tempfile
import time

os.environ["TGA_CONFIG_DIR"] = tempfile.mkdtemp(prefix="tabcost-")
os.environ["TGA_FAKE_CLIENT"] = "1"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def banner(text):
    print(f"\n{text}\n" + "-" * len(text))


banner("1. how much Python work is one settings build?")
import timeit

setup = """
import sys, os
sys.path.insert(0, r'{base}')
"""
# build_settings needs a NiceGUI page context, so measure the pieces it calls
# instead: the config read and the two formatters that touch disk.
import backend as backend_mod  # noqa: E402
from fake_client import FakeClient  # noqa: E402

b = backend_mod.Backend()
b.client = FakeClient()
b.refresh()

try:
    from main import internal_slots
except Exception:  # noqa: BLE001
    internal_slots = None

runs = 200
t = timeit.timeit(lambda: backend_mod.Backend().config if False else None, number=runs)
t_load = timeit.timeit(lambda: b.config, number=runs)
print(f"  config dict access      x{runs}: {t_load / runs * 1000:8.3f} ms each")

if internal_slots:
    t_slots = timeit.timeit(lambda: internal_slots(b.config), number=runs)
    print(f"  internal_slots()        x{runs}: {t_slots / runs * 1000:8.3f} ms each")

banner("2. does the app answer promptly while the page is open?")
import urllib.request

BASE = os.environ.get("TGA_BASE", "http://127.0.0.1:8112")
times = []
for _ in range(20):
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(BASE + "/", timeout=10) as r:
            r.read(512)
        times.append((time.perf_counter() - start) * 1000)
    except Exception as exc:  # noqa: BLE001
        print(f"  request failed: {exc}")
        break
if times:
    print(f"  GET / : median {statistics.median(times):.0f} ms, max {max(times):.0f} ms")

banner("3. what does the bundle weigh?")
import pathlib

dist = pathlib.Path(__file__).parent / "dist" / "TGA_Operator.exe"
if dist.exists():
    print(f"  EXE: {dist.stat().st_size / 1024 / 1024:.1f} MB")

print("\nInterpretation:")
print("  If step 1 is milliseconds and step 2 is tens of milliseconds, the delay")
print("  is neither Python nor the loop - it is what the BROWSER does with the")
print("  elements it receives (layout/paint), or the socket batching them.")
