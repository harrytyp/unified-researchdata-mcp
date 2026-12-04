"""How long does one watcher pass take, and where inside it?

The stall measurement showed 4-5 s blocks on a 15 s grid - the watcher timer.
This times the pass itself and its parts, against the fake client so no network
noise is involved: whatever is slow here is our code, not NOMAD.

Run:  python check_watcher_cost.py
"""

import os
import statistics
import sys
import tempfile
import time

os.environ["TGA_CONFIG_DIR"] = tempfile.mkdtemp(prefix="watchcost-")
os.environ["TGA_FAKE_CLIENT"] = "1"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backend as backend_mod  # noqa: E402
from fake_client import FakeClient  # noqa: E402

b = backend_mod.Backend()
b.client = FakeClient()
b.refresh()
print(f"uploads: {len(b.uploads)}")

# The fallback decisions taken when a result file has no owner yet - a per-file
# try/except around it hid how much time actually went there.
uid = None
if b.uploads:
    uid = b.uploads[0].get("upload_id")

print("\n1. watcher_tick, five passes")
times = []
for _ in range(5):
    start = time.perf_counter()
    b.watcher_tick()
    times.append((time.perf_counter() - start) * 1000)
print("  " + ", ".join(f"{t:.1f} ms" for t in times))
print(f"  median {statistics.median(times):.1f} ms")

print("\n2. the per-file raw listing (one HTTP call each)")
if uid:
    times = []
    for _ in range(5):
        start = time.perf_counter()
        b._raw_names(uid)
        times.append((time.perf_counter() - start) * 1000)
    print(f"  _raw_names({uid[:8]}): median {statistics.median(times):.1f} ms")

print("\n3. the queue pass")
times = []
for _ in range(5):
    start = time.perf_counter()
    b.process_queue()
    times.append((time.perf_counter() - start) * 1000)
print(f"  process_queue: median {statistics.median(times):.1f} ms")

print("\n4. export-dir glob (what the tick starts with)")
from pathlib import Path  # noqa: E402

export_dir = Path(b.config.get("trios_export_dir") or ".")
print(f"  dir: {export_dir}")
times = []
for _ in range(5):
    start = time.perf_counter()
    try:
        list(export_dir.glob("*.tri")) + list(export_dir.glob("*.xlsx")) + \
            list(export_dir.glob("*.json"))
    except Exception as exc:  # noqa: BLE001
        print(f"  glob failed: {exc}")
        break
    times.append((time.perf_counter() - start) * 1000)
if times:
    print(f"  glob: median {statistics.median(times):.3f} ms")

print("\nInterpretation: the stall is 4-5 s. If none of these come close, the")
print("time goes into something the tick calls that the fake client answers")
print("instantly - i.e. a network round trip, or a retry/sleep inside it.")
