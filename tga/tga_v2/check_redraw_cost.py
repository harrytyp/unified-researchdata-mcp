"""How expensive is one board rebuild, and does a refresh-with-no-change pay for it?

This is the flicker question in numbers. The 30 s timer rebuilds the board; if a
refresh that found nothing new still costs a full rebuild, the screen visibly
flashes for nothing.

Run:  python check_redraw_cost.py
"""

import os
import tempfile
import time

os.environ.setdefault("TGA_FAKE_CLIENT", "1")
os.environ["TGA_CONFIG_DIR"] = tempfile.mkdtemp(prefix="redraw-")

import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backend as backend_mod  # noqa: E402

print("1. does the row set change when nothing changed?")


def fingerprint(rows):
    """What the board actually renders, reduced to a comparable value."""
    return tuple(
        (r.get("upload_id"), r.get("slot"), tuple(sorted((r.get("summary") or {}).items()))
         if isinstance(r.get("summary"), dict) else r.get("summary"))
        for r in rows)


b = backend_mod.Backend()
from fake_client import FakeClient  # noqa: E402

b.client = FakeClient()

first = b.refresh()
print(f"  uploads after first refresh : {len(first)}")
fp1 = fingerprint(first)

second = b.refresh()
fp2 = fingerprint(second)
print(f"  uploads after second refresh: {len(second)}")
print(f"  fingerprint identical       : {fp1 == fp2}")

# The refresh compares nothing today - a rebuild happens unconditionally. This
# prints what a cheap guard would save.
if fp1 == fp2:
    print("  -> a no-change refresh has nothing to redraw; rebuilding is wasted work")
else:
    print("  -> the rows did change, so a rebuild is justified")

print("\n2. cost of building the row model (what a redraw feeds on)")
times = []
for _ in range(5):
    start = time.perf_counter()
    rows = b.refresh()
    fingerprint(rows)
    times.append((time.perf_counter() - start) * 1000)
print(f"  refresh+fingerprint: " + ", ".join(f"{t:.1f} ms" for t in times))

print("\n3. cost of a dirty-check fingerprint alone")
times = []
for _ in range(20):
    start = time.perf_counter()
    fingerprint(b.uploads)
    times.append((time.perf_counter() - start) * 1000)
print(f"  fingerprint({len(b.uploads)} rows): "
      f"min {min(times):.2f} ms, max {max(times):.2f} ms")
print("\n  A guard costs this much per tick; a rebuild costs the UI a full "
      "teardown and recreate.")
