"""The detail panel must scroll when its content is taller than the window.

The panel had `overflow-y: auto`, but nothing above it bounded its height: the
page content was as tall as its children, so the panel grew with its content
and the overflow-hidden page simply cut it off at the window edge. A scroll
container only scrolls if it is shorter than what is inside it - and this one
never was.

Reading the CSS did not show it. Only a short window and a real wheel event do.

Run:  python check_detail_scroll.py http://127.0.0.1:8132
(the app with TGA_NATIVE=0, TGA_FAKE_CLIENT=1 and a signed-in operator)
"""

import sys

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8132").rstrip("/")
CHROMIUM = sys.argv[2] if len(sys.argv) > 2 else None
# (width, height, select a card first). Short windows so the fake upload's
# detail content does not fit; with a selection the action bar appears at the
# bottom and must not cover the end of the panel.
CASES = [(1280, 480, False), (1000, 420, False), (1600, 900, False),
         (1280, 480, True), (1080, 480, True), (900, 480, True)]

READ = """(() => {
  const d = document.querySelector('.tga-detail');
  if (!d) return null;
  const r = d.getBoundingClientRect();
  const kids = d.querySelectorAll('*');
  const last = kids.length ? kids[kids.length - 1].getBoundingClientRect() : r;
  const footer = document.querySelector('.q-footer');
  // The action bar is position:fixed, so offsetParent is always null - read
  // its box and visibility instead.
  const fr = footer && getComputedStyle(footer).display !== 'none'
             && getComputedStyle(footer).visibility !== 'hidden'
             && footer.getBoundingClientRect().top < window.innerHeight
             ? footer.getBoundingClientRect() : null;
  return {
    top: Math.round(r.top), bottom: Math.round(r.bottom),
    clientHeight: d.clientHeight, scrollHeight: d.scrollHeight,
    scrollTop: Math.round(d.scrollTop),
    lastBottom: Math.round(last.bottom),
    viewport: window.innerHeight,
    footerTop: fr && fr.height > 0 ? Math.round(fr.top) : null,
  };
})()"""

failures = []


def check(label, cond, detail=""):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}' + (f" - {detail}" if detail else ""))
    if not cond:
        failures.append(label)


with sync_playwright() as pw:
    browser = pw.chromium.launch(**({"executable_path": CHROMIUM} if CHROMIUM else {}))
    for width, height, select in CASES:
        print(f"== {width}x{height}{' with selection' if select else ''} ==")
        page = browser.new_page(viewport={"width": width, "height": height})
        page.goto(BASE, wait_until="domcontentloaded", timeout=90000)
        page.wait_for_selector(".tga-card", timeout=60000)
        # Small windows collapse the panel ~0.8 s after load (_auto_fit_detail).
        # Click after that, or the collapse closes the panel we just opened and
        # the check measures nothing.
        page.wait_for_timeout(1500)
        if select:
            # The selection lives on the server, so a previous case may have
            # left the card selected already.
            unchecked = page.locator(".tga-card-uid-AAA111 button",
                                     has_text="radio_button_unchecked")
            if unchecked.count():
                unchecked.first.click()
            page.wait_for_selector(".q-footer", state="visible", timeout=10000)
        # The card's title opens the panel (the card body is a drag handle).
        # Probe A is the fake upload that carries a segment table.
        page.locator(".tga-card-uid-AAA111 .font-bold").first.click()
        # "attached", not visible: in a short window the table starts below the
        # panel's visible part - which is the very case this check is about.
        page.wait_for_selector(".tga-detail .q-table", state="attached", timeout=20000)
        page.wait_for_timeout(500)

        m = page.evaluate(READ)
        print(f"  {m}")
        check("panel is open", m["clientHeight"] > 50, f'height {m["clientHeight"]}')
        if m["clientHeight"] <= 50:
            page.close()
            continue
        # The panel itself ends at the window edge; the action bar, when shown,
        # lies over it (as over the board), so there only the content has to
        # scroll clear of the bar.
        check("panel ends inside the window", m["bottom"] <= m["viewport"] + 1,
              f'bottom {m["bottom"]} vs viewport {m["viewport"]}')
        limit = m["footerTop"] if m["footerTop"] is not None else m["viewport"]
        if m["scrollHeight"] <= m["clientHeight"] + 1:
            check("content fits, nothing to scroll", m["lastBottom"] <= limit + 1,
                  f'last element ends at {m["lastBottom"]}')
            page.close()
            continue

        # A real wheel over the panel, as the operator would scroll.
        box = page.locator(".tga-detail").bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + min(box["height"] / 2, 150))
        for _ in range(30):
            page.mouse.wheel(0, 400)
        page.wait_for_timeout(400)
        after = page.evaluate(READ)
        check("wheel scrolls the panel", after["scrollTop"] > 0,
              f'scrollTop {after["scrollTop"]}')
        check("last line reachable after scrolling", after["lastBottom"] <= limit + 1,
              f'last element ends at {after["lastBottom"]}, visible to {limit}')
        page.close()
    browser.close()

print("\nRESULT:", "PASS" if not failures else f"FAIL ({len(failures)}): {failures}")
sys.exit(1 if failures else 0)
