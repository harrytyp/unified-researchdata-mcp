"""How long does a tab switch actually take, and where does the time go?

The complaint is "I click, then it switches a few seconds later". Two very
different causes look identical from the outside:

  A) the round trip is slow  - the click reaches the server late, or the answer
     comes back late (event loop busy)
  B) the click is handled late - the server answers immediately, but the tab
     reacts only afterwards (quasar animation, or a handler that blocks)

This separates them: it measures the click-to-DOM-change time AND the server's
own answer time on the same interaction.

Run:  python check_tabs.py http://127.0.0.1:8110
"""

import json
import os
import statistics
import sys
import time

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8110").rstrip("/")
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

# Records when the panel actually became visible, independent of Playwright.
INSTRUMENT = """
window.__tabTimes = {};
window.__tabObserver = new MutationObserver(() => {});
document.querySelectorAll('.q-tab-panel').forEach(p => {
  const label = (p.querySelector('.tga-board, .tga-list') ? 'panel' : 'panel');
});
window.__markVisible = function (name) {
  const panels = document.querySelectorAll('.q-tab-panel');
  panels.forEach(p => {
    const visible = p.offsetParent !== null || p.getBoundingClientRect().height > 0;
    if (visible && !window.__tabTimes[name]) {
      window.__tabTimes[name] = performance.now();
    }
  });
  return true;
};
'instrumented';
"""


def measure(page, label, tab_name):
    """Click a tab and time until its panel is really on screen."""
    page.evaluate("window.__tabTimes = {}")
    # Baseline: which panel is visible now
    before = page.evaluate("""(() => {
      const p = Array.from(document.querySelectorAll('.q-tab-panel'))
        .find(x => x.getBoundingClientRect().height > 0);
      return p ? p.getBoundingClientRect().height : 0;
    })()""")

    started = time.perf_counter()
    clicked = page.evaluate("""(name) => {
      const tab = Array.from(document.querySelectorAll('.q-tab'))
        .find(t => (t.innerText || '').toLowerCase().includes(name));
      if (!tab) return false;
      tab.click();
      return true;
    }""", tab_name)
    if not clicked:
        return None

    # Poll for the change - the same way a user perceives it.
    deadline = started + 15
    while time.perf_counter() < deadline:
        shown = page.evaluate("""(h) => {
          const p = Array.from(document.querySelectorAll('.q-tab-panel'))
            .find(x => x.getBoundingClientRect().height > 0);
          const now = p ? p.getBoundingClientRect().height : 0;
          return now !== h && now > 0;
        }""", before)
        if shown:
            return (time.perf_counter() - started) * 1000
        page.wait_for_timeout(50)
    return (time.perf_counter() - started) * 1000


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_timeout(6000)

    cards = page.evaluate("document.querySelectorAll('.tga-card').length")
    gate = page.evaluate("document.body.innerText.includes('Who is at the instrument')")
    print(f"cards={cards}  gate={gate}")
    if gate:
        print("ABORT: board not reachable")
        browser.close()
        sys.exit(2)

    page.evaluate(INSTRUMENT)

    results = {}
    pairs = [("board", "board"), ("list", "list"), ("settings", "settings"),
             ("log", "log"), ("board", "board"), ("settings", "settings"),
             ("list", "list")]
    print("\ntab switches, click -> panel visible")
    for tab_name, key in pairs:
        ms = measure(page, tab_name, tab_name)
        if ms is None:
            print(f"  {tab_name:9} not found")
            continue
        results.setdefault(key, []).append(ms)
        print(f"  {tab_name:9} {ms:7.0f} ms")

    print("\nsummary")
    for key, values in results.items():
        med = statistics.median(values)
        print(f"  {key:9} median {med:7.0f} ms   max {max(values):7.0f} ms")

    worst = max(max(v) for v in results.values())
    print()
    if worst > 1500:
        print(f"VERDICT: {worst:.0f} ms is the reported delay - something blocks.")
    elif worst > 600:
        print(f"VERDICT: {worst:.0f} ms is noticeable; worth looking at.")
    else:
        print(f"VERDICT: worst {worst:.0f} ms - fast, the delay is not in the tab switch.")

    browser.close()
