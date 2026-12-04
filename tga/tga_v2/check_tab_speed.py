"""How long does a tab switch really take, first visit vs. the ones after?

The earlier measurement used a fixed 700 ms wait, which measured the test rather
than the app. This polls for the panel to be painted and reports first vs.
repeat visits separately - that is the number that matters, because the user
complains about the steady state, not the first load.

Run:  python check_tab_speed.py http://127.0.0.1:8118
"""

import json
import os
import statistics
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

# Reports the visible panel's own text and whether it is painted.
STATE = """() => {
  const panels = Array.from(document.querySelectorAll('.q-tab-panel'));
  for (const p of panels) {
    const box = p.getBoundingClientRect();
    if (box.height > 0 && box.width > 0) {
      return {text: (p.innerText || '').slice(0, 60), h: Math.round(box.height)};
    }
  }
  return {text: '', h: 0};
}"""

SWITCH = """(name) => {
  const tab = Array.from(document.querySelectorAll('.q-tab'))
    .find(t => (t.innerText || '').toLowerCase().includes(name));
  if (!tab) return false;
  tab.click();
  return true;
}"""

MARKERS = {
    "board": ("Board", "Sort by date", "measured"),
    "list": ("List", "Sample", "Requests"),
    "settings": ("Settings", "Language", "Appearance", "NOMAD"),
    "log": ("Log", "Refresh", "Queue"),
}


def switch_and_time(page, target):
    """Click the tab and poll until its content is painted. Returns ms."""
    before = page.evaluate(STATE)["text"]
    started = time.perf_counter()
    if not page.evaluate(SWITCH, target):
        return None
    deadline = started + 10
    while time.perf_counter() < deadline:
        state = page.evaluate(STATE)
        if state["h"] > 0 and state["text"] and state["text"] != before:
            return (time.perf_counter() - started) * 1000
        page.wait_for_timeout(10)
    return (time.perf_counter() - started) * 1000


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_timeout(6000)

    if page.evaluate("document.body.innerText.includes('Who is at the instrument')"):
        print("ABORT: gate did not lift")
        browser.close()
        sys.exit(2)

    first = {}
    repeat = []
    print("first visit to each tab")
    for target in ("settings", "list", "log", "board"):
        ms = switch_and_time(page, target)
        first[target] = ms
        print(f"  {target:9} {ms:7.0f} ms")

    print("\nrepeat visits (what the user actually does)")
    for _ in range(4):
        for target in ("settings", "list", "log", "board"):
            ms = switch_and_time(page, target)
            repeat.append((target, ms))

    per_tab = {}
    for target, ms in repeat:
        per_tab.setdefault(target, []).append(ms)
    for target, values in per_tab.items():
        print(f"  {target:9} median {statistics.median(values):6.0f} ms   "
              f"max {max(values):6.0f} ms")

    flat = [ms for _, ms in repeat]
    print(f"\nall repeats: median {statistics.median(flat):.0f} ms, "
          f"max {max(flat):.0f} ms")
    print(f"first visit: "
          f"{', '.join(f'{k} {v:.0f} ms' for k, v in first.items())}")

    worst = max(flat)
    print()
    if worst < 120:
        print(f"VERDICT: worst {worst:.0f} ms - a switch is essentially instant.")
    elif worst < 400:
        print(f"VERDICT: worst {worst:.0f} ms - fast, below what reads as lag.")
    else:
        print(f"VERDICT: worst {worst:.0f} ms - still noticeable, worth another look.")

    browser.close()
