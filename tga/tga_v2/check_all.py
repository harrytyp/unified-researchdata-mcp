"""Gesamttest der gebauten EXE: alle Funktionen, die der Bediener benutzt.

Laeuft gegen eine gestartete Instanz (Demo-Modus). Geprueft wird im echten
Browser, was der Bediener tut - nicht der Quelltext:

  Board     4 Spalten, Karten, Zaehler
  Suche     tippen filtert, Metadaten, Leeren stellt wieder her
  Detail    Kartenklick oeffnet das Panel mit Inhalt
  Drag       Karte und Zielspalte markiert, danach aufgeraeumt
  Auswahl   Klick auf das Symbol waehlt aus, Fussleiste erscheint
  Tabs      Liste, Settings, Log erreichbar
  Settings  Instrument-/Advanced-Felder sichtbar
  Pan       "Download this pan" schreibt eine .tseq wie der Geraeteexport

    python check_all.py [url]
"""
import glob
import os
import re
import struct
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8094/'
# TGA_TEST_OUT zeigt direkt auf den TRIOS-Ordner der Testinstanz. Frueher wurde
# hier blind 'tga_all_out' angehaengt - dann lag die geschriebene Datei im
# richtigen Ordner, der Test suchte aber einen Unterordner und meldete "Datei
# liegt nicht im TRIOS-Ordner", obwohl sie da war.
OUT = os.environ.get('TGA_TEST_OUT') or os.path.join(
    os.environ.get('TEMP', '.'), 'tga_all_out')
REF = os.environ.get('TGA_REF_TSEQ', 'C:/Users/go75bel/Downloads/sample.tseq')
fails = []
npass = 0


def check(label, cond, detail=''):
    global npass
    print(f'  [{"OK  " if cond else "FAIL"}] {label}'
          + (f' - {str(detail)[:140]}' if detail else ''))
    if cond:
        npass += 1
    else:
        fails.append(label)


def detail_panel(page):
    """Die Detail-Spalte ist eine nicegui-column mit w-80."""
    return page.evaluate("""() => {
        const d = [...document.querySelectorAll('.nicegui-column')]
            .find(e => (e.className||'').includes('w-80'));
        if (!d) return {found: false};
        return {found: true, hidden: (d.className||'').includes('hidden'),
                display: getComputedStyle(d).display,
                text: d.innerText.trim().slice(0, 70)};
    }""")


def measured(page):
    return page.evaluate("""() => {
        const c = [...document.querySelectorAll('.tga-col')].find(x => /Measured/i.test(x.innerText));
        if (!c) return {cards: -1};
        const i = c.querySelector('.tga-measured-info');
        return {cards: c.querySelectorAll('.tga-card').length,
                info: i ? i.innerText.trim() : null,
                names: [...c.querySelectorAll('.tga-title')].map(e => e.innerText.trim())};
    }""")


def wait_cards(page, n=3, timeout=45):
    """Warten, bis die Karten wirklich stehen.

    Das Board wird beim ersten Refresh neu gebaut - in diesem Moment ist es
    kurz leer. Ein fester Sleep prueft dann den falschen Zustand.
    """
    import time as _t
    end = _t.time() + timeout
    while _t.time() < end:
        if page.locator('.tga-card').count() >= n:
            return True
        page.wait_for_timeout(700)
    return False


def wait_until(page, expr, timeout=20000, step=250):
    """Warten, bis eine JS-Bedingung wahr ist - statt fester Sleeps.

    Die App arbeitet ueber den WebSocket: Klick -> Server -> Neuzeichnen. Feste
    Wartezeiten pruefen je nach Maschine den Zustand von vorher. Waehrend einer
    Navigation kann `page.evaluate` kurz fehlschlagen (kein document.body) -
    das ist kein Fehlschlag der Bedingung, sondern wird bis zum Timeout erneut
    versucht.
    """
    import time as _t
    end = _t.time() + timeout / 1000
    while _t.time() < end:
        try:
            if page.evaluate(expr):
                return True
        except Exception:
            pass            # Navigation/Reload laeuft noch
        page.wait_for_timeout(step)
    return False


def type_search(page, text, want_match=True, tries=3):
    """In das Suchfeld tippen, bis der Filter wirklich greift.

    Der 30-s-Auto-Refresh baut das Board neu, waehrend getippt wird - dann ist
    das Feld weg und der Text landet nirgends. Deshalb wiederholen und auf den
    Zaehler warten statt auf Glueck.
    """
    expr = ("() => { const c=[...document.querySelectorAll('.tga-col')]"
            ".find(x=>/Measured/i.test(x.innerText));"
            "return c && " + ("/match/i" if want_match else "!/match/i") + ".test(c.innerText); }")
    for _ in range(tries):
        s = page.locator('input[placeholder*="Search measured"]')
        if not s.count():
            page.wait_for_timeout(1500)
            continue
        # Erst wirklich leeren UND den Server das sehen lassen: das Feld ist an
        # den Filter gekoppelt, ein reines fill('') kann im Neuaufbau versacken.
        s.first.fill('')
        wait_until(page, "() => { const c=[...document.querySelectorAll('.tga-col')]"
                         ".find(x=>/Measured/i.test(x.innerText));"
                         "return c && !/match/i.test(c.innerText); }", 6000)
        page.wait_for_timeout(400)
        s = page.locator('input[placeholder*="Search measured"]')
        if not s.count():
            continue
        if s.first.input_value() != '':
            # Feld traegt noch Text - dann wuerde getippt ANGEHAENGT.
            continue
        s.first.click()
        s.first.type(text, delay=70)
        if wait_until(page, expr, 8000):
            return True
        page.wait_for_timeout(800)
    return False


def main():
    os.makedirs(OUT, exist_ok=True)
    for f in glob.glob(os.path.join(OUT, '*.tseq')):
        os.remove(f)

    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        page = b.new_page(viewport={'width': 1700, 'height': 1100})
        page.route('**fonts.googleapis.com**', lambda r: r.abort())
        page.route('**fonts.gstatic.com**', lambda r: r.abort())
        page.goto(BASE, wait_until='domcontentloaded', timeout=90000)
        page.wait_for_timeout(3000)
        wait_cards(page)

        body = page.inner_text('body')

        print('== Board ==')
        check('vier Statusspalten', page.locator('.tga-col').count() == 4)
        check('Karten sichtbar', page.locator('.tga-card').count() >= 3)

        print('== Title bar ==')
        # DIT-296: the window title already names the app, so the blue band
        # with the program name is gone. Only the band goes: the toolbar and
        # its controls stay, and the board must start near the top (no empty
        # strip left behind where the band was).
        check('kein sichtbarer Programmtitel "TGA Operator"',
              'TGA Operator' not in body)
        check('Refresh-Knopf weiter vorhanden',
              page.locator('button.tga-refresh-btn').count() == 1,
              page.locator('button.tga-refresh-btn').count())
        check('Ordner-Knopf weiter vorhanden',
              page.locator('button.tga-open-folder-btn').count() == 1,
              page.locator('button.tga-open-folder-btn').count())
        check('Sign-out-Knopf weiter vorhanden',
              page.locator('button.tga-signout-btn').count() == 1,
              page.locator('button.tga-signout-btn').count())
        first_col = page.locator('.tga-col').first
        col_box = first_col.bounding_box() if page.locator('.tga-col').count() else None
        check('erste Spalte beginnt oben (kein leerer Streifen)',
              bool(col_box) and col_box['y'] < 200,
              f"y={col_box['y'] if col_box else None}")

        print('== Suche ==')
        search = page.locator('input[placeholder*="Search measured"]')
        check('Suchfeld vorhanden', search.count() == 1, search.count())
        if search.count():
            before = measured(page)
            check('Zaehler zeigt alle Karten', 'showing last' in (before['info'] or ''),
                  before['info'])

            # Zwei Woerter werden UND-verknuepft: "probe a" trifft alle, weil
            # jedes Sample "Probe" heisst - daher hier ein eindeutiges Wort.
            check('Filter greift beim Tippen', type_search(page, 'BBB22'))
            one = measured(page)
            check('Tippen filtert die Liste', one['cards'] == 1,
                  f"{before['cards']} -> {one['cards']}")
            check('genau der Treffer bleibt', one['names'][-1:] == ['Probe B'], one['names'])
            check('Zaehler nennt die Trefferzahl', 'match' in (one['info'] or ''), one['info'])

            # Mehrere Woerter grenzen ein statt zu weiten
            search.first.fill('')
            page.wait_for_timeout(1000)
            # "probe c" trifft beide Karten (jedes Sample heisst "Probe"),
            # "trocknen vorsichtig" nur eine - beide Woerter muessen passen.
            type_search(page, 'trocknen vorsichtig')
            two = measured(page)
            check('mehrere Woerter verengen (UND)', two['cards'] == 1
                  and two['names'][-1:] == ['Probe B'], two['names'])

            # Metadaten: der Kommentar von Probe B enthaelt "trocknen"
            type_search(page, 'trocknen')
            meta = measured(page)
            check('Suche findet Metadaten (Kommentar)', meta['cards'] == 1, meta)

            # Leeren stellt alles wieder her (der gemeldete Bug)
            search.first.fill('')
            wait_until(page, "() => { const c=[...document.querySelectorAll('.tga-col')]"
                             ".find(x=>/Measured/i.test(x.innerText));"
                             "return c && !/match/i.test(c.innerText); }")
            page.wait_for_timeout(800)
            page.wait_for_timeout(600)
            after = measured(page)
            field_now = (page.locator('input[placeholder*="Search measured"]').first.input_value()
                         if page.locator('input[placeholder*="Search measured"]').count() else '?')
            check('Leeren findet wieder alle Karten', after['cards'] == before['cards'],
                  f"{after['cards']} vs {before['cards']}")
            check('Feld ist wirklich leer', field_now == '', repr(field_now))

        print('== Detail-Panel ==')
        # Den Suchfeld-Fokus loesen: ein Klick auf den Titel geht sonst ins
        # gerade erst verlassene Feld.
        page.locator('body').click(position={'x': 5, 'y': 5})
        page.wait_for_timeout(600)
        # Nur Hinweis: nach einem Auto-Refresh kann es offen sein.
        _p = detail_panel(page)
        print(f"  (Hinweis) Panel vor dem Klick: found={_p.get('found')} "
              f"hidden={_p.get('hidden')}")
        page.locator('.tga-card .tga-title').first.click()
        wait_until(page, "() => { const d=[...document.querySelectorAll('.nicegui-column')]"
                         ".find(e=>(e.className||'').includes('w-80'));"
                         "return d && !(d.className||'').includes('hidden'); }")
        d = detail_panel(page)
        check('Kartenklick oeffnet das Panel', d['found'] and not d['hidden'], d)
        check('Panel zeigt den Eintrag', 'Probe' in (d['text'] or ''), d['text'])
        check('Panel hat Aktionen', any(k in (d['text'] or '')
                                        for k in ('Status', 'NOMAD', 'Slot')), d['text'])

        print('== Drag & Drop ==')
        start = page.evaluate("""() => {
            const c = document.querySelector('.tga-card');
            const dt = new DataTransfer();
            c.dispatchEvent(new DragEvent('dragstart', {bubbles: true, dataTransfer: dt}));
            return {marked: document.querySelectorAll('.tga-dragging').length,
                    uid: dt.getData('text/plain')};
        }""")
        check('Karte wird beim Ziehen markiert', start['marked'] == 1, start)
        check('Ziehen traegt die upload_id', bool(start['uid']), start)

        over = page.evaluate("""() => {
            const c = [...document.querySelectorAll('.tga-col')][1];
            const t = c.querySelector('.q-scrollarea') || c;
            t.dispatchEvent(new DragEvent('dragenter',
                {bubbles: true, dataTransfer: new DataTransfer()}));
            return document.querySelectorAll('.tga-drop-active').length;
        }""")
        check('Zielspalte wird markiert', over >= 1, over)

        end = page.evaluate("""() => {
            document.querySelector('.tga-card').dispatchEvent(
                new DragEvent('dragend', {bubbles: true, dataTransfer: new DataTransfer()}));
            return {drag: document.querySelectorAll('.tga-dragging').length,
                    drop: document.querySelectorAll('.tga-drop-active').length};
        }""")
        check('Markierungen nach dem Loslassen weg',
              end['drag'] == 0 and end['drop'] == 0, end)

        print('== Mehrfachauswahl ==')
        # Das Symbol sitzt in einem runden Button; der Klick muss auf den Button,
        # nicht auf das <i> darin.
        sel_btn = page.locator('.tga-card button').filter(
            has=page.locator('i:text-is("radio_button_unchecked")'))
        if not sel_btn.count():
            # schon ausgewaehlt (Zustand aus einem frueheren Lauf)
            sel_btn = page.locator('.tga-card button').filter(
                has=page.locator('i:text-is("check_circle")'))
        check('Auswahl-Symbol auf der Karte', sel_btn.count() >= 1, sel_btn.count())
        if sel_btn.count():
            sel_btn.first.click()
            wait_until(page, "() => !!document.querySelector('.tga-selected')")
            st = page.evaluate("""() => {
                const f = [...document.querySelectorAll('.q-footer')][0];
                return {marked: document.querySelectorAll('.tga-selected').length,
                        footer: f ? {display: getComputedStyle(f).display,
                                     text: f.innerText.trim().slice(0, 80)} : null};
            }""")
            check('Karte ist als ausgewaehlt markiert', st['marked'] >= 1, st)
            check('Fussleiste mit Aktionen erscheint',
                  bool(st['footer']) and st['footer']['display'] != 'none', st['footer'])
            check('Fussleiste nennt die Anzahl',
                  'selected' in (st['footer']['text'] if st['footer'] else ''), st['footer'])

            # wieder abwaehlen
            page.keyboard.press('Escape')
            page.wait_for_timeout(1200)

        print('== Tabs ==')
        for name in ('LIST', 'SETTINGS', 'LOG'):
            tab = page.locator(f'.q-tab:has-text("{name}")')
            check(f'Tab {name} vorhanden', tab.count() >= 1, tab.count())

        print('== Settings ==')
        tab = page.locator('.q-tab:has-text("SETTINGS")')
        if tab.count():
            tab.first.click()
            wait_until(page, "() => /Pan positions/i.test(document.body.innerText)", 20000)
            sb = page.inner_text('body')
            for label in ('Pan positions', 'Sample flow', 'Balance flow',
                          'Measured entries shown', 'Poll interval',
                          'Reserved for internal use'):
                check(f'Setting "{label}" sichtbar', label.lower() in sb.lower())
            # DIT-288: the second folder button lives next to the TPRC field.
            check('Ordner-Knopf neben dem TPRC-Feld',
                  page.locator('button.tga-open-folder-settings-btn').count() == 1,
                  page.locator('button.tga-open-folder-settings-btn').count())
            check('Settings haben einen Speichern-Knopf',
                  page.locator('button:has-text("Save"), button:has-text("SAVE")').count() >= 1)

        print('== Manual refresh ==')
        # Der Knopf sitzt in der Tab-Leiste, nicht im Header: der Operator soll
        # den Sync direkt neben BOARD/LIST/SETTINGS/LOG sehen.
        refresh_btn = page.locator('button.tga-refresh-btn')
        check('Refresh-Knopf in der Tab-Leiste', refresh_btn.count() == 1,
              refresh_btn.count())
        if refresh_btn.count():
            label = refresh_btn.first.inner_text().strip()
            tip = page.evaluate("""() => {
                const b = document.querySelector('button.tga-refresh-btn');
                if (!b) return '';
                const t = b.querySelector('.q-tooltip');
                return t ? t.innerText.trim() : '';
            }""")
            check('Knopf traegt die Upload-Anzahl',
                  bool(re.search(r'\d+', label)) or bool(re.search(r'\d+', tip)),
                  f'label={label!r} tooltip={tip!r}')

            refresh_btn.first.click()
            got = wait_until(
                page,
                "() => [...document.querySelectorAll('.q-notification')]"
                ".some(e => /\\d+/.test(e.innerText) && "
                "/upload|geladen|fetched/i.test(e.innerText))",
                20000)
            toast = page.evaluate("""() => [...document.querySelectorAll('.q-notification')]
                .map(e => e.innerText.trim())""")
            check('Klick zeigt die Refresh-Meldung mit Anzahl', got, toast[-2:])

        print('== Open TPRC folder ==')
        # DIT-288: the folder button sits in the tab toolbar next to refresh
        # (the same one is beside the TPRC field in Settings). Whether Explorer
        # itself opens cannot be asserted in a headless browser - so prove the
        # button + tooltip and that a click raises no error toast.
        folder_btn = page.locator('button.tga-open-folder-btn')
        check('Ordner-Knopf in der Tab-Leiste', folder_btn.count() == 1,
              folder_btn.count())
        if folder_btn.count():
            tip = page.evaluate("""() => {
                const b = document.querySelector('button.tga-open-folder-btn');
                if (!b) return '';
                const t = b.querySelector('.q-tooltip');
                return t ? t.innerText.trim() : '';
            }""")
            check('Ordner-Knopf traegt den richtigen Tooltip',
                  bool(re.search(r'folder|ordner', tip, re.I)), repr(tip))
            refresh_btn = page.locator('button.tga-refresh-btn')
            if refresh_btn.count():
                fb = folder_btn.first.bounding_box()
                rb = refresh_btn.first.bounding_box()
                check('Ordner-Knopf sitzt in derselben Reihe wie Refresh',
                      bool(fb and rb and abs(fb['y'] - rb['y']) <= 4),
                      f"folder y={fb['y'] if fb else None} "
                      f"refresh y={rb['y'] if rb else None}")
            folder_btn.first.click()
            page.wait_for_timeout(1200)
            errors = page.evaluate("""() => [...document.querySelectorAll('.q-notification')]
                .filter(e => /negative|warning/i.test(e.className || '')
                             || /could not|konnte nicht|failed|fehlgeschlagen|error|fehler/i
                                 .test(e.innerText))
                .map(e => e.innerText.trim())""")
            check('Ordner-Knopf loest keine Fehlermeldung aus', not errors, errors)

        print('== Pan-Download (.tseq) ==')
        board = page.locator('.q-tab:has-text("BOARD")')
        if board.count():
            board.first.click()
            wait_cards(page)
        pan = page.locator('button:has-text("Download this pan")')
        # Der Knopf steht im Kopf der Spalte "In pan" - nicht im Detail-Panel.
        # Er heisst "Download this pan (n)" und nur ohne belegten Pan
        # "Download this pan"; beide Formen muessen als vorhanden gelten.
        # Er erscheint erst, wenn der Board-Refresh durch ist (gemessen: bis
        # ~6 s nach dem Aufbau), deshalb gezielt auf ihn warten statt einmal
        # zu zaehlen.
        if not pan.count():
            board_tab = page.locator('.q-tab:has-text("BOARD")')
            if board_tab.count():
                board_tab.first.click()
                wait_cards(page)
            for _ in range(15):
                if pan.count():
                    break
                page.wait_for_timeout(2000)
        check('"Download this pan" vorhanden', pan.count() > 0, pan.count())
        if pan.count():
            check('Knopf nennt die Anzahl im Pan', re.search(r'\(\d+\)', pan.first.inner_text()),
                  pan.first.inner_text())
            pan.first.click()
            page.wait_for_timeout(6000)
            toast = page.evaluate("""() => [...document.querySelectorAll('.q-notification')]
                .map(e => e.innerText.trim())""")
            check('Meldung nennt die geschriebene Datei',
                  any('Batch written' in t for t in toast), toast[-2:])
            # DIT-290: the file is written to the folder from Settings - the
            # toast has to name that folder, not the Windows user profile. A
            # browser download is deliberately NOT offered (its save dialog
            # starts in the profile and cannot be pointed elsewhere portably).
            folder_norm = os.path.normcase(os.path.abspath(OUT))
            check('Meldung nennt den konfigurierten TPRC-Ordner',
                  any('Batch written' in t
                      and folder_norm in os.path.normcase(t) for t in toast),
                  [t for t in toast if 'Batch written' in t][-1:])

            files = sorted(glob.glob(os.path.join(OUT, '*.tseq')))
            check('Datei liegt im TRIOS-Ordner', bool(files), files)
            if files:
                data = open(files[0], 'rb').read()
                ref = open(REF, 'rb').read()
                print(f'  {os.path.basename(files[0])}: {len(data)} B')
                check('18-Byte-Kopf wie Geraet', data[:18] == ref[:18], data[:18])

                off, recs = 18, []
                while off < len(data) - 1:
                    lt = data.find(b'\x0cLengthTagged', off)
                    if lt < 0:
                        break
                    ps_abs = lt + 13
                    payload = struct.unpack_from('<I', data, ps_abs)[0]
                    end = min(ps_abs + 4 + payload + 4, len(data))
                    rec = data[off:end]
                    ps = ps_abs - off                       # relativ zum Record
                    g = re.search(rb'\$[0-9a-fA-F-]{36}', rec)
                    tri = re.findall(rb'[ -~]{6,}\.tri', rec)
                    recs.append({
                        'len': end - off,
                        'title_empty': rec[ps + 16:ps + 20] == bytes(4),
                        'guid_rel': g.start() - ps if g else -1,
                        'payload_ok': ps_abs + 4 + payload + 4 == end,
                        'tri': tri[0].decode() if tri else '',
                    })
                    off = end

                check('Records zerlegbar', len(recs) >= 1, len(recs))
                check('alle Records: Titelfeld leer (wie Geraet)',
                      all(r['title_empty'] for r in recs),
                      [r['title_empty'] for r in recs])
                check('alle Records: GUID an Geraeteposition (ps+136)',
                      all(r['guid_rel'] == 136 for r in recs),
                      [r['guid_rel'] for r in recs])
                check('alle Records: Payload endet 4 B vor Record',
                      all(r['payload_ok'] for r in recs),
                      [r['payload_ok'] for r in recs])
                check('alle Records: .tri auf dem Geraet',
                      all(r['tri'].lstrip("'!$ %&").startswith('H:\\16_TRIOS')
                          for r in recs), [r['tri'] for r in recs][:3])
                check('Pan-Nummer im Methodennamen',
                      all(re.search(r'\d\d - ', r['tri']) for r in recs),
                      [r['tri'] for r in recs][:3])

        print('== Sign out in the toolbar ==')
        # DIT-295: sign-out belongs in the toolbar row with the other controls
        # (refresh), not next to the operator name in the header.
        signout_btn = page.locator('button.tga-signout-btn')
        check('Sign-out-Knopf in der Toolbar', signout_btn.count() == 1,
              signout_btn.count())
        if signout_btn.count():
            in_header = page.evaluate("""() => {
                const b = document.querySelector('button.tga-signout-btn');
                return !!(b && b.closest('.q-header'));
            }""")
            check('Sign-out nicht mehr im Header', not in_header, in_header)

            refresh_btn = page.locator('button.tga-refresh-btn')
            if refresh_btn.count():
                sb = signout_btn.first.bounding_box()
                rb = refresh_btn.first.bounding_box()
                # Same row: compare the vertical position, not the centre, so a
                # taller label on one button cannot hide a wrapped row.
                same_row = bool(sb and rb and abs(sb['y'] - rb['y']) <= 4)
                check('Sign-out sitzt in derselben Reihe wie Refresh', same_row,
                      f"signout y={sb['y'] if sb else None} "
                      f"refresh y={rb['y'] if rb else None}")
                check('Sign-out steht rechts von den anderen Bedienelementen',
                      bool(sb and rb and sb['x'] > rb['x']),
                      f"signout x={sb['x'] if sb else None} "
                      f"refresh x={rb['x'] if rb else None}")

            tip = ''
            try:
                signout_btn.first.hover()
                page.wait_for_timeout(700)
                tip = page.evaluate("""() => {
                    const t = [...document.querySelectorAll('.q-tooltip')]
                        .find(e => e.offsetParent !== null
                                   || getComputedStyle(e).display !== 'none');
                    return t ? t.innerText.trim() : '';
                }""")
            except Exception:
                pass
            check('Sign-out traegt einen Tooltip', bool(tip), repr(tip))
            caps = page.evaluate("""() => {
                const b = document.querySelector('button.tga-signout-btn');
                return b ? getComputedStyle(b).textTransform : '';
            }""")
            check('Sign-out ohne Grossbuchstaben (no-caps)', caps == 'none', caps)

            # The handler signs out and reloads the page. Back up the test
            # instance's config, prove the single click lands on the gate, then
            # restore the account and reload - the run must not end signed out.
            # No backup (no config file) means no click: better a skipped
            # destructive check than a broken run.
            cfg_dir = os.environ.get('TGA_CONFIG_DIR')
            cfg_file = ((Path(cfg_dir) if cfg_dir else Path.home())
                        / '.tga_nomad_config.json')
            before_name = (page.locator('.tga-operator-name').first.inner_text()
                           if page.locator('.tga-operator-name').count() else '')
            backup = cfg_file.read_bytes() if cfg_file.exists() else None
            if backup is None:
                print('  (Hinweis) keine Config gefunden - Klick nicht ausgefuehrt')
            else:
                try:
                    signout_btn.first.click()
                    gone = wait_until(
                        page,
                        "() => /Who is at the instrument|Wer steht am Geraet/i"
                        ".test(document.body.innerText)",
                        20000)
                    check('ein Klick meldet ab (Anmelde-Tor erscheint)', gone)
                    # The gate only appears after the handler has written the
                    # signed-out config; give that atomic write a moment before
                    # putting the backup back, so it cannot overwrite it.
                    page.wait_for_timeout(400)
                finally:
                    cfg_file.write_bytes(backup)
                    # The header is built before index() re-reads the config
                    # file (that sync exists for the gate), so the first reload
                    # refreshes the process copy and the second renders the
                    # name again.
                    page.reload(wait_until='domcontentloaded', timeout=90000)
                    wait_cards(page)
                    page.reload(wait_until='domcontentloaded', timeout=90000)
                    try:
                        page.locator('.tga-operator-name').first.wait_for(
                            state='visible', timeout=30000)
                    except Exception:
                        pass
                    wait_cards(page)
                    back = (page.locator('.tga-operator-name').first.inner_text()
                            if page.locator('.tga-operator-name').count() else '')
                    check('Session nach dem Klick wiederhergestellt',
                          bool(before_name) and back == before_name,
                          f'{before_name!r} -> {back!r}')

        page.screenshot(path=os.path.join(os.environ.get('TEMP', '.'), 'all_board.png'),
                        timeout=8000)
        b.close()

    print()
    if fails:
        print(f'ERGEBNIS: {npass} ok, {len(fails)} FEHLER: {"; ".join(fails)}')
        return 1
    print(f'ERGEBNIS: ALLE FUNKTIONEN BESTANDEN ({npass} Checks)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
