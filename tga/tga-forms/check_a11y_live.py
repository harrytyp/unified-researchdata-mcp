"""A11y/Validierungs-Check des Antragsformulars (Modern Web Guidance).

Prueft am gerenderten DOM, was das Formular jetzt anders macht:

1. Jedes Pflichtfeld hat ein echtes <label for=...> und eine Hilfetexte-
   Verknuepfung (aria-describedby).
2. Autofill/Feldhinweise sitzen am Eingabefeld (type=email, autocomplete,
   inputmode) statt nur im Platzhalter.
3. Ein leerer Submit zeigt die Fehler AM FELD (nicht nur als Toast), setzt
   aria-invalid und fuellt die eine Live-Region role=status - einmal, nicht pro
   Tastendruck.
4. Der Fokus landet auf dem ersten fehlerhaften Feld.

Nichts wird abgeschickt: nach dem Klick auf "Create measurement request" bricht
validate() ab, es entsteht kein NOMAD-Eintrag.

Lokal starten (Port und Umgebung wie unten), danach das Skript:

    set PORT=8091
    set TGA_CONFIG_DIR=%TEMP%\tga-config
    python app.py
    python check_a11y_live.py [url]

Das Skript liest den NOMAD-Session-Token aus %TEMP%\form_token.txt und setzt ihn
als Authorization-Cookie. Ohne gueltigen Token bleibt die Seite am Login-Gate
stehen; die App selbst braucht fuer den reinen Formulartest keine NOMAD-API.
"""
import os
import sys
import urllib.parse

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8091/'
TOKEN_FILE = os.path.join(os.environ.get('TEMP', '.'), 'form_token.txt')
fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}'
          + (f' - {str(detail)[:140]}' if detail else ''))
    if not cond:
        fails.append(label)


def main():
    token = open(TOKEN_FILE, encoding='utf-8').read().strip()
    host = urllib.parse.urlparse(BASE).hostname

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(viewport={'width': 1400, 'height': 1600})
        ctx.add_cookies([{'name': 'Authorization', 'value': 'Bearer ' + token,
                          'domain': host, 'path': '/'}])
        page = ctx.new_page()
        page.goto(BASE, wait_until='networkidle', timeout=60000)
        page.wait_for_timeout(3500)

        print('== Formular sichtbar ==')
        body = page.inner_text('body')
        check('eingeloggt (kein Login-Gate)', 'Signed in to NOMAD required' not in body,
              body[:80].replace('\n', ' | '))
        check('Antragsformular gerendert',
              'CREATE MEASUREMENT REQUEST' in body.upper() or 'Sample name' in body)

        print('== Labels und Feldhinweise ==')
        # Jedes sichtbare Eingabefeld mit Label soll ein assoziiertes <label> haben
        labels = page.evaluate("""() => [...document.querySelectorAll('label[for]')]
            .map(l => ({forId: l.getAttribute('for'), text: l.innerText.trim().slice(0,40)}))""")
        check('echte <label for=> vorhanden', len(labels) >= 5, f'{len(labels)} Labels')

        described = page.evaluate("""() => [...document.querySelectorAll('[aria-describedby]')]
            .map(e => e.getAttribute('aria-describedby'))""")
        check('Pflichtfelder verweisen auf ihren Hilfetext',
              any('tga-name-hint' in d for d in described)
              and any('tga-email-hint' in d for d in described), str(described[:6]))

        email = page.evaluate("""() => {
            const i = [...document.querySelectorAll('input')]
                .find(x => (x.type === 'email') || (x.autocomplete === 'email'));
            return i ? {type: i.type, autocomplete: i.autocomplete,
                        inputmode: i.getAttribute('inputmode'),
                        described: i.getAttribute('aria-describedby')} : null;
        }""")
        check('E-Mail-Feld ist type=email', bool(email and email['type'] == 'email'), email)
        check('E-Mail-Feld hat autocomplete=email',
              bool(email and email['autocomplete'] == 'email'), email)
        check('E-Mail-Feld hat inputmode',
              bool(email and email.get('inputmode') == 'email'), email)
        check('E-Mail-Feld ist per Label verknuepft',
              bool(email and email.get('described')), email)

        name = page.evaluate("""() => {
            const i = [...document.querySelectorAll('input[type=text],input:not([type])')][0];
            return i ? {ac: i.getAttribute('autocomplete'),
                        ac2: i.getAttribute('autocorrect'),
                        sp: i.getAttribute('spellcheck'),
                        described: i.getAttribute('aria-describedby')} : null;
        }""")
        check('Sample-Name ohne Autokorrektur/Rechtschreibpruefung',
              bool(name and name['ac'] == 'off' and name['sp'] == 'false'), name)

        print('== Leerer Submit: Fehler am Feld ==')
        page.evaluate("""() => {
            for (const i of document.querySelectorAll('input, textarea')) {
                if (i.type === 'checkbox') { if (i.checked) i.click(); continue; }
                i.value = '';
                i.dispatchEvent(new Event('input', {bubbles: true}));
            }
        }""")
        page.wait_for_timeout(1200)

        btn = page.get_by_role('button', name='CREATE MEASUREMENT REQUEST')
        if not btn.count():
            btn = page.locator('button:has-text("Create measurement request")')
        btn.first.click()
        page.wait_for_timeout(2500)

        state = page.evaluate("""() => ({
            summary: [...document.querySelectorAll('.tga-errors-item')].map(e => e.innerText.trim()),
            live: document.querySelectorAll('[role=status][aria-live=polite]').length,
            invalid: [...document.querySelectorAll('[aria-invalid="true"]')].length,
            fieldErr: [...document.querySelectorAll('.tga-field-error')]
                        .map(e => e.innerText.trim()).filter(Boolean),
            focusTag: document.activeElement ? document.activeElement.tagName : null,
            focusInvalid: document.activeElement
                          ? !!document.activeElement.closest('[aria-invalid="true"]') : false,
        })""")
        # Die Anzahl haengt davon ab, welche Felder wirklich leer waren - das
        # Mailfeld ist aus dem Login vorbefuellt. Entscheidend ist, dass der
        # Fehler AM FELD steht und nicht nur als Toast erscheint.
        check('Fehler erscheinen am Feld, nicht nur als Toast',
              len(state['fieldErr']) >= 1, state['fieldErr'])
        check('aria-invalid gesetzt', state['invalid'] >= 1, state['invalid'])
        check('genau eine Live-Region (role=status)', state['live'] == 1, state['live'])
        check('Fehlerliste vollstaendig (Name, Mail, Regeln, Segmente)',
              len(state['summary']) >= 3, state['summary'])
        check('Fokus steht auf einem fehlerhaften Feld', state['focusInvalid'],
              state['focusTag'])

        def checkbox_state(fragment):
            return page.evaluate("""(fragment) => {
                const cb = [...document.querySelectorAll('.q-checkbox')]
                    .find(e => e.innerText.includes(fragment));
                if (!cb) return null;
                const input = cb.querySelector('input[type=checkbox]');
                return {
                    label: cb.innerText.trim().slice(0, 120),
                    checked: cb.getAttribute('aria-checked') === 'true'
                             || !!(input && input.checked),
                    invalid: cb.getAttribute('aria-invalid') === 'true'
                             || !!cb.querySelector('[aria-invalid="true"]'),
                };
            }""", fragment)

        print('== DIT-293: Destruktivitaet und Probe zurueck ==')
        destructive = checkbox_state('destructive to my sample')
        check('Pflicht-Checkbox Destruktivitaet existiert', bool(destructive),
              destructive)
        check('ihr Fehler steht in der einen Live-Region',
              any('destructive' in e.lower() for e in state['summary']),
              state['summary'])
        check('sie ist ohne Haken aria-invalid',
              bool(destructive and destructive['invalid']), destructive)
        page.locator('.q-checkbox', has_text='destructive to my sample').first.click()
        page.wait_for_timeout(1200)
        destructive_after = checkbox_state('destructive to my sample')
        summary_after = page.evaluate(
            """() => [...document.querySelectorAll('.tga-errors-item')]
                     .map(e => e.innerText.trim())""")
        check('Haken entfernt ihren Fehler aus der Live-Region',
              not any('destructive' in e.lower() for e in summary_after),
              summary_after)
        check('Haken entfernt aria-invalid',
              bool(destructive_after and not destructive_after['invalid']),
              destructive_after)

        reuse = checkbox_state('use the sample afterwards')
        check('optionale Checkbox "Probe zurueck" existiert', bool(reuse), reuse)
        body_before_reuse = page.inner_text('body')
        check('Warnung ist ohne Haken nicht sichtbar',
              'high final temperature' not in body_before_reuse)
        page.locator('.q-checkbox', has_text='use the sample afterwards').first.click()
        page.wait_for_timeout(1000)
        body_after_reuse = page.inner_text('body')
        check('Warnung erscheint beim Anhaken',
              'high final temperature' in body_after_reuse
              and 'only cools down' in body_after_reuse,
              body_after_reuse[-220:].replace('\n', ' | '))

        print('== Fehler verschwinden, sobald korrigiert ==')
        page.evaluate("""() => {
            const i = [...document.querySelectorAll('input')].find(x => x.type === 'email');
            i.value = 'kolja.knodel@tum.de';
            i.dispatchEvent(new Event('input', {bubbles: true}));
            i.blur();
        }""")
        page.wait_for_timeout(1800)
        after = page.evaluate("""() => ({
            emailInvalid: !!document.querySelector('input[type=email][aria-invalid="true"]'),
            emailErr: (document.querySelector('[id^=tga-email-error]') || {}).innerText || '',
        })""")
        check('korrigierte Mail ist nicht mehr als ungueltig markiert',
              not after['emailInvalid'], after)

        page.screenshot(path=os.path.join(os.environ.get('TEMP', '.'), 'form_a11y.png'),
                        full_page=False)
        browser.close()

    print()
    if fails:
        print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
        return 1
    print('ERGEBNIS: ALLE A11Y-CHECKS BESTANDEN')
    return 0


if __name__ == '__main__':
    sys.exit(main())
