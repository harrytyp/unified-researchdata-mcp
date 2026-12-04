"""Tab switch timing measured INSIDE the browser, with no round-trip per sample.

Polling from Python costs a WebSocket round trip per sample (~35 ms here), which
swamps the thing being measured - every tab appeared to take a constant 350 ms.
This runs the measurement as one script in the page: it clicks, watches with
requestAnimationFrame, and returns the true click-to-paint delta.

Run:  python check_tab_frame.py http://127.0.0.1:8118
"""

import json
import os
import statistics
import sys

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8118").rstrip("/")
CONFIG = os.environ.get("TGA_CONFIG_DIR", "")

if CONFIG:
    path = os.path.join(CONFIG, ".tga_nomad_config.json")
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    data["nomad_pat"] = "nomad_pat_" + "x" * 43
    data["operator_account"] = {"name": "Martin Schramm",
                                "since": "2026-12-01T12:00:00"}
    data["debug_mode"] = True
    os.makedirs(CONFIG, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)

# One script: click, then watch frames until the visible panel changed. Returns
# {click_ms, paint_ms, frames} - all timings in the page's own clock.
MEASURE = """
async (name) => {
  const visible = () => {
    const panels = Array.from(document.querySelectorAll('.q-tab-panel'));
    const p = panels.find(x => x.getBoundingClientRect().height > 0);
    return p ? (p.innerText || '').slice(0, 40) : '';
  };
  const tab = Array.from(document.querySelectorAll('.q-tab'))
    .find(t => (t.innerText || '').toLowerCase().includes(name));
  if (!tab) return {error: 'tab not found'};

  const before = visible();
  const t0 = performance.now();
  tab.click();

  let frames = 0;
  let paint = null;
  // Watch for up to 3 seconds; report the frame on which the panel text changed.
  await new Promise(resolve => {
    const tick = () => {
      frames += 1;
      const now = visible();
      if (paint === null && now && now !== before) {
        paint = performance.now() - t0;
        resolve();
        return;
      }
      if (performance.now() - t0 > 3000) { resolve(); return; }
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });

  return {click_ms: t0, paint_ms: paint, frames: frames, before: before,
          after: visible()};
}
"""

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_timeout(6000)

    if page.evaluate("document.body.innerText.includes('Who is at the instrument')"):
        print("ABORT: gate did not lift")
        browser.close()
        sys.exit(2)

    print("click -> first painted frame, measured in the page (ms)")
    results = {}
    for target in ("settings", "list", "log", "board") * 3:
        out = page.evaluate(MEASURE, target)
        if out.get("error"):
            print(f"  {target}: {out['error']}")
            continue
        ms = out["paint_ms"]
        if ms is None:
            print(f"  {target:9} no change detected")
            continue
        results.setdefault(target, []).append(ms)
        page.wait_for_timeout(150)

    print()
    for target, values in results.items():
        print(f"  {target:9} median {statistics.median(values):6.1f} ms   "
              f"max {max(values):6.1f} ms   (n={len(values)})")

    flat = [v for values in results.values() for v in values]
    if flat:
        print(f"\nall switches: median {statistics.median(flat):.1f} ms, "
              f"max {max(flat):.1f} ms")
        worst = max(flat)
        print()
        if worst < 60:
            print(f"VERDICT: worst {worst:.0f} ms - one or two frames. Instant.")
        elif worst < 200:
            print(f"VERDICT: worst {worst:.0f} ms - a few frames, reads as instant.")
        else:
            print(f"VERDICT: worst {worst:.0f} ms - still worth looking at.")

    browser.close()
