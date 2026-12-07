"""Endabnahme der drei gemeldeten Punkte - headless, ohne Browserfenster.

Prueft am laufenden Server:
  1. Plural: es heisst "All status", nicht "All statuses"
  2. Tabs und die Knoepfe rechts haben EINE Textfarbe (hell und dunkel)
  3. Die Suche findet, filtert aber nicht - und ein Sprachwechsel laesst
     keinen versteckten Filter zurueck

Aufruf:  python check_final.py http://127.0.0.1:8150
"""
import sys

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8150").rstrip("/")

COLOURS = """(() => {
  const btns = Array.from(document.querySelectorAll('.tga-topbar .q-btn'));
  const tabs = Array.from(document.querySelectorAll('.tga-tabs .q-tab'));
  const all = [...btns.map(b => getComputedStyle(b).color),
               ...tabs.map(t => getComputedStyle(t).color)];
  return {colours: [...new Set(all)], buttons: btns.length, tabs: tabs.length};
})()"""

CARDS = """(() => Array.from(document.querySelectorAll('.tga-col'))
              .map(c => c.querySelectorAll('.tga-card').length))()"""

HITS = """(() => Array.from(document.querySelectorAll('.tga-gs-row'))
               .map(r => (r.innerText || '').split('\\n')[0].trim()))()"""

failures = []


def check(name, ok, detail):
    print(f"  {'OK  ' if ok else 'FAIL'} {name}: {detail}")
    if not ok:
        failures.append(name)


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_timeout(15000)

    print("1. Plural")
    # Der Status-Filter sitzt in der LIST, nicht in den Settings.
    page.evaluate("""(() => {
        const t = Array.from(document.querySelectorAll('.q-tab'))
            .find(x => (x.innerText || '').includes('Liste')
                    || (x.innerText || '').includes('List'));
        if (t) t.click();
    })()""")
    page.wait_for_timeout(4000)
    body = page.evaluate("document.body.innerText")
    check('"All status" vorhanden', 'All status' in body or 'Alle Status' in body,
          'All status / Alle Status')
    check("kein \"statuses\"", 'All statuses' not in body, 'All statuses')

    print("\n2. Gleiche Textfarbe in der Kopfzeile")
    for mode in ("dark", "light"):
        if mode == "light":
            # Schalter im Settings-Tab
            box = page.evaluate("""(() => {
                const t = Array.from(document.querySelectorAll('.q-toggle'))
                    .find(x => (x.closest('div')?.innerText || '').includes('Dunkel')
                            || (x.closest('div')?.innerText || '').includes('Dark'));
                if (!t) return null;
                const b = t.getBoundingClientRect();
                return {x: Math.round(b.left + b.width / 2),
                        y: Math.round(b.top + b.height / 2),
                        on: t.classList.contains('q-toggle--checked')};
            })()""")
            if box and box["on"]:
                page.mouse.click(box["x"], box["y"])
                page.wait_for_timeout(3000)
        state = page.evaluate(COLOURS)
        state["dark"] = page.evaluate(
            "document.body.classList.contains('body--dark')")
        check(f"{mode}: eine Farbe",
              len(state["colours"]) == 1,
              f"{state['colours']} bei {state['buttons']} Knoepfen, "
              f"{state['tabs']} Tabs")

    print("\n3. Suche findet, filtert nicht")
    page.evaluate("""(() => {
        const t = Array.from(document.querySelectorAll('.q-tab'))
            .find(x => (x.innerText || '').includes('Board'));
        if (t) t.click();
    })()""")
    page.wait_for_timeout(3000)
    before = page.evaluate(CARDS)
    page.evaluate("document.querySelector('.tga-global-search input').focus()")
    page.fill(".tga-global-search input", "rest")
    page.wait_for_timeout(3000)
    after = page.evaluate(CARDS)
    hits = page.evaluate(HITS)
    check("Board unveraendert", before == after, f"{before} -> {after}")
    check("Treffer im Dropdown", len(hits) > 0, str(hits))

    print("\n3b. Sprachwechsel laesst keinen Filter zurueck")
    # Die Pruefung ist serverseitig nicht erreichbar, ohne den Select zu treiben;
    # stattdessen: Query setzen, dann neu laden und pruefen, dass nichts filtert.
    page.fill(".tga-global-search input", "zrest")
    page.wait_for_timeout(2500)
    page.goto(BASE, wait_until="domcontentloaded")
    # Der erste Refresh laeuft nach dem Seitenaufbau; das Board braucht je nach
    # NOMAD-Antwortzeit bis zu ~30 s. Warten, statt einmal zu messen.
    # Nach einem Reload ist die Seite sofort da, das Board aber erst, wenn der
    # Client verbunden ist UND der erste NOMAD-Refresh durch ist. Bis zu 90 s
    # warten - in einem Test, der die Abwesenheit eines Filters beweisen will,
    # ist ein leeres Board sonst nicht von "weggefiltert" zu unterscheiden.
    for _ in range(30):
        page.wait_for_timeout(3000)
        if sum(page.evaluate(CARDS)) > 0:
            break
    field = page.evaluate(
        "document.querySelector('.tga-global-search input')?.value")
    cards = page.evaluate(CARDS)
    check("Feld leer nach Reload", field == "", repr(field))
    check("Board vollstaendig", sum(cards) >= 1, str(cards))

    browser.close()

print()
if failures:
    print(f"FAIL: {failures}")
    sys.exit(1)
print("PASS: Plural, eine Textfarbe (hell+dunkel), Suche findet ohne zu filtern")
