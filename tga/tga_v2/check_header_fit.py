"""The header must keep all four tabs visible at any window width.

This is the regression that slipped through: adding the search field to the
header took the tab strip's flexibility away, and as soon as the header got
tight the tabs were pushed out of view - the user saw "only Board, no List,
Settings, Log".

Reading the source did not show it. Only shrinking the window and checking what
is actually inside the viewport does.

Run:  python check_header_fit.py http://127.0.0.1:8132
"""

import json
import os
import sys

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8132").rstrip("/")
CONFIG = os.environ.get("TGA_CONFIG_DIR", "")
WIDTHS = [1600, 1400, 1200, 1100, 1000, 950, 900, 860, 780, 700]

READ = """(() => {
  const tabs = Array.from(document.querySelectorAll('.q-tab'));
  const inView = tabs.filter(t => {
    const b = t.getBoundingClientRect();
    return b.width > 1 && b.right <= window.innerWidth + 1 && b.left >= -1;
  });
  const field = document.querySelector('.tga-global-search');
  const refresh = document.querySelector('.tga-refresh-btn');
  // Sign-out overflowed the viewport by 40 px while the test stayed green,
  // because it was the one control the check did not look at. Every element
  // that can be pushed out has to be asserted, not just the tab strip.
  const signout = document.querySelector('.tga-signout-btn');
  const right = (el) => el ? Math.round(el.getBoundingClientRect().right) : null;
  return {
    width: window.innerWidth,
    tabsTotal: tabs.length,
    tabsVisible: inView.map(t => (t.innerText || '').split('\\n').pop().trim()),
    searchVisible: !!field && field.getBoundingClientRect().width > 40,
    refreshVisible: !!refresh && refresh.getBoundingClientRect().right <= window.innerWidth + 1,
    signoutVisible: !!signout && signout.getBoundingClientRect().right <= window.innerWidth + 1,
    rightmost: Math.max(...Array.from(document.querySelectorAll('.tga-topbar *'))
                        .map(e => right(e)).filter(v => v !== null)),
    bodyOverflow: document.body.scrollWidth > window.innerWidth + 2,
  };
})()"""

if CONFIG:
    path = os.path.join(CONFIG, ".tga_nomad_config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        data.setdefault("operator_account", {"name": "Header Check",
                                            "since": "2026-12-01T12:00:00"})
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)

failures = []

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page(viewport={"width": WIDTHS[0], "height": 900})
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_timeout(6000)

    if page.evaluate("document.body.innerText.includes('Who is at the instrument')"):
        print("ABORT: the gate did not lift")
        browser.close()
        sys.exit(2)

    print(f"checking {len(WIDTHS)} widths\n")
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(400)
        state = page.evaluate(READ)
        missing = 4 - len(state["tabsVisible"])
        ok = (missing == 0 and state["searchVisible"] and state["refreshVisible"]
              and state["signoutVisible"] and not state["bodyOverflow"])
        if not ok:
            failures.append((width, state))
        print(f"  {width:5}px  tabs {len(state['tabsVisible'])}/4 "
              f"{'OK ' if missing == 0 else 'FEHLEN ' + str(missing)}"
              f"  suche={'ja' if state['searchVisible'] else 'NEIN'}"
              f"  refresh={'ja' if state['refreshVisible'] else 'NEIN'}"
              f"  signout={'ja' if state['signoutVisible'] else 'NEIN'}"
              f"  {'ueberlauf' if state['bodyOverflow'] else ''}")
        if missing:
            print(f"           sichtbar: {state['tabsVisible']}")

    browser.close()

print()
if failures:
    print(f"FAIL: the header breaks at {[w for w, _ in failures]} px")
    sys.exit(1)
print(f"PASS: all four tabs, search and refresh stay in view from {WIDTHS[0]} "
      f"down to {WIDTHS[-1]} px")
