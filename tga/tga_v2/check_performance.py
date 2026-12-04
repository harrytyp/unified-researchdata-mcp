"""Measures the running operator app: is the event loop actually free?

The question behind "do we have to rewrite this in Rust" is not a matter of
taste - it is whether requests are answered promptly while the background timers
run. This measures exactly that, against a live instance.

Run:  python check_performance.py http://127.0.0.1:8084
"""

import statistics
import sys
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8084").rstrip("/")


def timed_get(path: str, timeout: float = 60.0) -> tuple:
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(BASE + path, timeout=timeout) as response:
            response.read(2048)
            return (time.perf_counter() - start) * 1000, response.status
    except urllib.error.HTTPError as exc:
        return (time.perf_counter() - start) * 1000, exc.code
    except Exception as exc:  # noqa: BLE001
        return (time.perf_counter() - start) * 1000, f"{type(exc).__name__}"


def describe(label: str, samples: list) -> None:
    if not samples:
        print(f"{label}: no samples")
        return
    ordered = sorted(samples)
    p50 = statistics.median(ordered)
    p95 = ordered[max(0, int(len(ordered) * 0.95) - 1)]
    worst = ordered[-1]
    print(f"{label}")
    print(f"  n={len(ordered)}  p50={p50:7.0f} ms   p95={p95:7.0f} ms   max={worst:7.0f} ms")


print(f"target: {BASE}\n")

# 1. Plain page load, sampled over ~35 s so at least one 30 s refresh tick lands
#    inside the window. That tick is the case that used to stall the loop.
print("1. page load while the background timers run (35 s window)")
loads, codes = [], set()
deadline = time.time() + 35
while time.time() < deadline:
    ms, code = timed_get("/")
    loads.append(ms)
    codes.add(code)
    time.sleep(0.7)
describe("  GET /", loads)
print(f"  status codes: {sorted(map(str, codes))}")

# 2. Burst: ten requests back to back. A blocked loop shows up as a long tail
#    here even when the average looks fine.
print("\n2. burst of 10 requests (no pause)")
burst = [timed_get("/")[0] for _ in range(10)]
describe("  GET /", burst)

# 3. A page that does real work: the admin page of the form is a different
#    process, so this stays on the operator app's static assets.
print("\n3. static asset")
assets = [timed_get("/_nicegui/3.17.0/static/nicegui.css")[0] for _ in range(5)]
describe("  GET nicegui.css", assets)

all_samples = loads + burst
worst = max(all_samples)
over_1s = sum(1 for value in all_samples if value > 1000)
over_3s = sum(1 for value in all_samples if value > 3000)

print("\nsummary")
print(f"  requests over 1 s : {over_1s}/{len(all_samples)}")
print(f"  requests over 3 s : {over_3s}/{len(all_samples)}")
print(f"  worst request     : {worst:.0f} ms")
print()
if over_3s:
    print("VERDICT: the loop stalls for seconds - this is the problem to fix.")
elif over_1s:
    print("VERDICT: occasional slow responses; acceptable for a lab screen, worth watching.")
else:
    print("VERDICT: the loop stays responsive - a rewrite would not buy anything here.")
