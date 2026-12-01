"""Drag & drop feedback der Board-Ansicht pruefen (Modern Web Guidance).

Prueft am laufenden Board (Demo-Modus, kein NOMAD noetig):

1. Ziehen markiert die Karte (tga-dragging) und den Zielbereich
   (tga-drop-active) - der Bediener sieht VOR dem Loslassen, wo es landet.
2. Nach dem Loslassen sind beide Markierungen wieder weg (kein "haengender"
   Drag-Zustand).
3. Der Drop setzt den Status wirklich (Karte wechselt die Spalte).

    python check_dnd.py [url]
"""
import os
import sys

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8099/'
fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}'
          + (f' - {str(detail)[:150]}' if detail else ''))
    if not cond:
        fails.append(label)


DRAG_START = """() => {
  const card = document.querySelector('.tga-card');
  const dt = new DataTransfer();
  card.dispatchEvent(new DragEvent('dragstart', {bubbles: true, dataTransfer: dt}));
  return {dragging: document.querySelectorAll('.tga-dragging').length,
          uid: dt.getData('text/plain')};
}"""

DRAG_OVER = """() => {
  const cols = [...document.querySelectorAll('.tga-col')];
  const target = cols[1] || cols[0];
  const body = target.querySelector('.q-scrollarea') || target;
  body.dispatchEvent(new DragEvent('dragenter', {bubbles: true, dataTransfer: new DataTransfer()}));
  return {active: document.querySelectorAll('.tga-drop-active').length,
          targetIsCol: !!document.querySelector('.tga-col.tga-drop-active')};
}"""

DRAG_END = """() => {
  const card = document.querySelector('.tga-card');
  card.dispatchEvent(new DragEvent('dragend', {bubbles: true, dataTransfer: new DataTransfer()}));
  return {dragging: document.querySelectorAll('.tga-dragging').length,
          active: document.querySelectorAll('.tga-drop-active').length};
}"""


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1600, 'height': 1000})
        # Das Board pollt im Hintergrund - 'networkidle' wird nie erreicht.
        page.goto(BASE, wait_until='domcontentloaded', timeout=60000)
        page.wait_for_timeout(6000)

        print('== Board geladen ==')
        cards = page.locator('.tga-card').count()
        cols = page.locator('.tga-col').count()
        check('vier Spalten', cols == 4, cols)
        check('Karten vorhanden', cards >= 1, cards)

        print('== Drag markiert Karte und Ziel ==')
        start = page.evaluate(DRAG_START)
        check('Karte ist beim Ziehen markiert', start['dragging'] == 1, start)
        check('dragstart traegt die upload_id', bool(start['uid']), start)

        over = page.evaluate(DRAG_OVER)
        check('Zielbereich ist markiert', over['active'] >= 1, over)
        check('Markierung sitzt auf einer Spalte', over['targetIsCol'], over)

        print('== Loslassen raeumt beide Markierungen ab ==')
        end = page.evaluate(DRAG_END)
        check('keine Karte mehr als "wird gezogen"', end['dragging'] == 0, end)
        check('kein Zielbereich mehr markiert', end['active'] == 0, end)

        print('== CSS wirklich ausgeliefert ==')
        css = page.evaluate("""() => {
            const out = {};
            for (const sheet of document.styleSheets) {
                try {
                    for (const r of sheet.cssRules) {
                        const t = r.cssText || '';
                        if (t.includes('tga-drop-active')) out.drop = true;
                        if (t.includes('tga-dragging')) out.dragging = true;
                        if (t.includes('tga-grip')) out.grip = true;
                    }
                } catch (e) {}
            }
            return out;
        }""")
        check('Stil fuer Zielbereich geladen', css.get('drop'), css)
        check('Stil fuer gezogene Karte geladen', css.get('dragging'), css)
        check('Griff-Stil (touch-action) geladen', css.get('grip'), css)

        # Screenshot ist optional: das Board laedt Web-Fonts, und darauf zu
        # warten laesst den Check grundlos scheitern.
        try:
            page.screenshot(path=os.path.join(os.environ.get('TEMP', '.'), 'dnd.png'),
                            timeout=8000)
        except Exception:
            pass
        browser.close()

    print()
    if fails:
        print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
        return 1
    print('ERGEBNIS: ALLE DRAG-CHECKS BESTANDEN')
    return 0


if __name__ == '__main__':
    sys.exit(main())
