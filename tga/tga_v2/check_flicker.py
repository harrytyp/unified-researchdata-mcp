"""Counts DOM rebuilds on the board over real refresh ticks.

The question: does the 30 s timer still tear the cards down and rebuild them
when nothing changed? Runs against a live instance with the fake client, and
counts element additions/removals on the board container across at least two
timer ticks.

Run:  python check_flicker.py http://127.0.0.1:8106
"""

import json
import os
import sys
import time

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8106").rstrip("/")
CONFIG = os.environ.get("TGA_CONFIG_DIR", "")

# The operator gate reads the account from the config file. Write it the way the
# sign-in would, so the board renders without a browser round trip to NOMAD.
if CONFIG:
    path = os.path.join(CONFIG, ".tga_nomad_config.json")
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    data["nomad_pat"] = "nomad_pat_" + "x" * 43
    data["operator_account"] = {"name": "Martin Schramm", "since": "2026-12-01T12:00:00"}
    os.makedirs(CONFIG, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)

MARK = """(() => {
  document.querySelectorAll('.tga-card').forEach((c, i) => { c.dataset.mark = 'old' + i; });
  return document.querySelectorAll('[data-mark]').length;
})()"""

STILL_MARKED = "document.querySelectorAll('[data-mark]').length"


def card_count(page):
    return page.evaluate("document.querySelectorAll('.tga-card').length")


def marked(page):
    """How many cards still carry the marker set before the action.

    A rebuild replaces the card elements, so surviving markers mean "nothing was
    repainted". Counting DOM mutations is unreliable here - the container is
    swapped, and an observer bound to the old node misses it.
    """
    return page.evaluate(STILL_MARKED)


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_timeout(5000)

    cards = page.evaluate("document.querySelectorAll('.tga-card').length")
    on_gate = page.evaluate("document.body.innerText.includes('Who is at the instrument')")
    print(f"cards after load : {cards}")
    print(f"still on the gate: {on_gate}")
    if on_gate:
        print("ABORT: the gate did not lift, the board is not reachable")
        browser.close()
        sys.exit(2)

    before = page.evaluate(MARK)
    print(f"\nmarked {before} cards, now watching two refresh ticks (70 s), no input")
    for step in range(7):
        page.wait_for_timeout(10000)
        still = marked(page)
        nav = page.evaluate("performance.getEntriesByType('navigation')[0].type")
        print(f"  t+{(step + 1) * 10:3}s  cards={card_count(page)}  still-marked={still}  nav={nav}")

    idle_marked = marked(page)
    print(f"\nautomatic ticks: {idle_marked} of {before} cards still carry the old marker")
    # Counter-check: a manual refresh carries `force` and must repaint.
    page.evaluate(MARK)
    clicked = page.evaluate("""(() => {
      const b = Array.from(document.querySelectorAll('button'))
        .find(x => (x.innerText || '').includes('Refresh now'));
      if (!b) return false;
      b.click();
      return true;
    })()""")
    if not clicked:
        print("  (refresh button not found)")
    page.wait_for_timeout(6000)
    page.wait_for_timeout(6000)
    manual_marked = marked(page)
    print(f"manual refresh : {manual_marked} of {before} cards survived "
          f"(0 = repainted, {before} = swallowed)")

    print()
    ok = True
    if idle_marked < before:
        print("FAIL: an idle tick still rebuilt the board - flicker remains")
        ok = False
    else:
        print("ok: idle ticks leave every card alone")
    if manual_marked:
        print("FAIL: a manual refresh did not repaint - the guard swallows real work")
        ok = False
    else:
        print("ok: a manual refresh repaints (force works)")

    browser.close()
    sys.exit(0 if ok else 1)
