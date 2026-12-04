"""Proof that reading the JSON header gives the same answer as a full parse.

The watcher decides "which sample is this file" and "which versioned name does
it get" from two header fields. It used to parse the whole document for that -
1.3 s on a 123 MB result, every 15 s.

This compares both paths on the real file: same result, and how much faster.

Run:  python check_json_head.py
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backend as backend_mod  # noqa: E402

CANDIDATES = [
    r"C:\Users\go75bel\TRIOS\Data\Kollidon VA64.json",
]

path = next((p for p in CANDIDATES if os.path.exists(p)), None)
if not path:
    print("no sample file found - this check needs a real TRIOS JSON")
    sys.exit(0)

size = os.path.getsize(path)
print(f"file: {os.path.basename(path)}  ({size / 1024 / 1024:.0f} MB)")

import json  # noqa: E402

print("\n1. full parse (what the watcher did on every tick)")
start = time.perf_counter()
with open(path, encoding="utf-8-sig") as handle:
    full = json.load(handle)
full_ms = (time.perf_counter() - start) * 1000
print(f"  {full_ms:.0f} ms")

print("\n2. header only (what the watcher does now)")
runs = []
for _ in range(5):
    start = time.perf_counter()
    head = backend_mod._json_head(path)
    runs.append((time.perf_counter() - start) * 1000)
head_ms = min(runs)
print(f"  {head_ms:.1f} ms  (best of {len(runs)})")
print(f"  speedup: {full_ms / head_ms:.0f}x")

print("\n3. same answers?")
expected_start = (full.get("StartTime") or "")
got_start = (head.get("StartTime") or "")
expected_sample = ((full.get("Sample") or {}).get("Name") or "").strip()
got_sample = ((head.get("Sample") or {}).get("Name") or "").strip()

print(f"  StartTime    full={expected_start!r}")
print(f"               head={got_start!r}   match={expected_start == got_start}")
print(f"  Sample.Name  full={expected_sample!r}")
print(f"               head={got_sample!r}   match={expected_sample == got_sample}")

ok = expected_start == got_start and expected_sample == got_sample
print()
if not ok:
    print("FAIL: the header read disagrees with the full parse. The watcher would")
    print("      map files to the wrong sample - worse than being slow.")
    sys.exit(1)
print(f"PASS: identical answers, {full_ms:.0f} ms -> {head_ms:.1f} ms")

saved = (full_ms - head_ms) / 1000
print(f"\nper watcher tick that is {saved:.2f} s of a blocked event loop removed.")
