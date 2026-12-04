"""Does a tab switch keep the panels, or rebuild them?

The requirement is simple: switching a tab must not re-create anything. This
checks it the way it matters - by tagging the rendered panels and seeing whether
the tags survive a round trip through all four tabs.

Run:  python check_tab_reuse.py http://127.0.0.1:8118
"""

import json
import os
import sys
import time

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

SWITCH = """(name) => {
  const tab = Array.from(document.querySelectorAll('.q-tab'))
    .find(t => (t.innerText || '').toLowerCase().includes(name));
  if (!tab) return false;
  tab.click();
  return true;
}"""

# Tag every element inside each panel. If a panel is kept alive, the tags stay.
TAG = """() => {
  let n = 0;
  document.querySelectorAll('.q-tab-panel-inner, .q-tab-panel, .nicegui-tab-panel')
    .forEach(panel => {
      panel.querySelectorAll('*').forEach((el, i) => {
        el.dataset.reuse = 'r' + (n++);
      });
    });
  return n;
}"""

SURVIVORS = """() => document.querySelectorAll('[data-reuse]').length"""

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    # Count server round trips: the socket carries every element creation.
    frames = []
    page.on("websocket", lambda ws: ws.on(
        "framereceived", lambda p: frames.append(len(p))))
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_timeout(6000)

    if page.evaluate("document.body.innerText.includes('Who is at the instrument')"):
        print("ABORT: gate did not lift")
        browser.close()
        sys.exit(2)

    tagged = page.evaluate(TAG)
    print(f"tagged {tagged} elements inside the panels\n")

    order = ["settings", "list", "log", "board", "settings", "list", "log", "board"]
    print("round trip through all four tabs, twice")
    for target in order:
        frames.clear()
        started = time.perf_counter()
        page.evaluate(SWITCH, target)
        page.wait_for_timeout(700)
        elapsed = (time.perf_counter() - started) * 1000
        survivors = page.evaluate(SURVIVORS)
        big = sum(1 for size in frames if size > 2000)
        print(f"  {target:9} {elapsed:6.0f} ms after click | "
              f"tags left {survivors:4}/{tagged} | socket frames {len(frames)}, "
              f"big ones {big}")

    final = page.evaluate(SURVIVORS)
    print()
    if final == tagged:
        print(f"PASS: all {tagged} tagged elements survived - the panels are reused.")
    elif final > 0:
        print(f"PARTIAL: {final} of {tagged} survived - some panels are rebuilt.")
    else:
        print(f"FAIL: 0 of {tagged} survived - every switch rebuilds the DOM.")

    print("\nA switch that reuses the panels sends no element frames at all;")
    print("one that rebuilds sends a burst of them.")
    browser.close()
