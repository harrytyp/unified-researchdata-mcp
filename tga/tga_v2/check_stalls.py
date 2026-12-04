"""Correlates server stalls with the background timers.

A 20 ms median with occasional 2-3 s stalls means something periodic blocks the
loop. The app runs two timers (refresh every 30 s, watcher every 15 s). This
samples the server once a second for 90 s and reports every stall with its
timestamp, so a stall can be matched against a 15 s / 30 s grid.

Run:  python check_stalls.py http://127.0.0.1:8114
"""

import statistics
import sys
import time
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8114").rstrip("/")
DURATION = float(sys.argv[2]) if len(sys.argv) > 2 else 90.0

samples = []
start = time.time()
print(f"sampling {BASE} once a second for {DURATION:.0f} s\n")

while time.time() - start < DURATION:
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(BASE + "/", timeout=30) as r:
            r.read(256)
        ms = (time.perf_counter() - t0) * 1000
        samples.append((time.time() - start, ms))
    except Exception as exc:  # noqa: BLE001
        ms = (time.perf_counter() - t0) * 1000
        samples.append((time.time() - start, ms))
        print(f"  {time.time() - start:6.1f}s  FAILED after {ms:7.0f} ms ({type(exc).__name__})")
    time.sleep(1)

values = [ms for _, ms in samples]
over_500 = [(at, ms) for at, ms in samples if ms > 500]

print(f"\nsamples: {len(samples)}")
print(f"  median {statistics.median(values):7.0f} ms")
print(f"  p95    {sorted(values)[int(len(values) * 0.95) - 1]:7.0f} ms")
print(f"  max    {max(values):7.0f} ms")
print(f"  over 500 ms: {len(over_500)}")

if over_500:
    print("\nstalls and their position on the 15 s / 30 s grid:")
    for at, ms in over_500:
        print(f"  at {at:6.1f}s  {ms:7.0f} ms   "
              f"mod15={at % 15:5.1f}s  mod30={at % 30:5.1f}s")

print()
if len(over_500) >= 2:
    gaps = [round(over_500[i + 1][0] - over_500[i][0]) for i in range(len(over_500) - 1)]
    print(f"gaps between stalls: {gaps} s")
    print("  a constant gap points at a periodic timer, not at user traffic")
elif not over_500:
    print("no stalls in this window - the delay is either rare or already gone")
