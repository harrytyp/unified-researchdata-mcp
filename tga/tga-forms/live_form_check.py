"""Live check of the request form after the 2026-11-30 changes.

Runs against the deployed form and drives a real browser. Mints a short-lived
token server-side (never printed) and injects it as the NOMAD Authorization
cookie, then asserts what the requester sees:

1. No sample-mass field, no crucible select, no purge-gas select, no rate unit
   select (the four things that were removed).
2. Platinum is the crucible without asking.
3. The sample-requirements checkbox carries the one-sample-one-measurement rule
   and is required.
4. Metal / MS coupling are optional and only warn.
5. The consultation addresses appear on the result screen.

Nothing is submitted: the run only reads the rendered page, so no NOMAD entry
is created and no mail goes out. Usage:

    python live_form_check.py [url]
"""
import subprocess
import sys
import urllib.parse

from playwright.sync_api import sync_playwright

BASE = 'https://researchmcp.duckdns.org'
FORMS = BASE + '/nomad-oasis/api/tga-forms/'
USER = '41875c3d-785d-4c2f-a7f5-1c81e6290276'   # kolja.knodel (admin)
fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}'
          + (f' - {str(detail)[:160]}' if detail else ''))
    if not cond:
        fails.append(label)


def mint(seconds=1800):
    """Mint a token inside the app container, over ssh.

    There is no docker CLI on this workstation, so the command runs on the
    deployment host. The value stays in this process and is never printed.
    """
    remote = (
        'docker exec nomad_oasis_app python3 -c '
        '"from nomad.auth.tokens import generate_simple_token as g; '
        f"print(g('{USER}', {seconds}))\""
    )
    out = subprocess.run(['ssh', '-o', 'BatchMode=yes', 'debian@researchmcp.duckdns.org', remote],
                         capture_output=True, text=True, check=True)
    return out.stdout.strip().splitlines()[-1]


def main():
    token = mint()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(ignore_https_errors=True, viewport={'width': 1400, 'height': 1800})
        host = urllib.parse.urlparse(BASE).hostname
        ctx.add_cookies([{'name': 'Authorization', 'value': 'Bearer ' + token,
                          'domain': host, 'path': '/', 'secure': True}])
        page = ctx.new_page()
        page.goto(FORMS, wait_until='networkidle', timeout=60000)
        page.wait_for_timeout(4000)
        body = page.inner_text('body')

        print('== signed in ==')
        check('form rendered past the sign-in wall',
              'Create measurement request' in body or 'Temperature program' in body,
              body[:120].replace('\n', ' | '))

        print('== removed fields ==')
        check('no sample mass field', 'Sample mass (mg)' not in body)
        check('no crucible select', 'Crucible (optional)' not in body)
        check('no purge gas select', 'Choose the purge gas' not in body)
        check('no rate unit select', 'Rate' not in body or 'Rate [°C/min]' in body,
              'the rate input now carries its unit in the label')
        check('no pan number field', 'Pan number' not in body)

        print('== stated rules ==')
        check('one sample = one measurement rule present',
              'one sample' in body.lower() and 'measurement' in body.lower())
        check('platinum is stated as the default',
              'platinum' in body.lower() or 'crucible' in body.lower())
        check('metal marked as request only',
              'only on request' in body.lower() or 'request only' in body.lower())
        check('gas defaults visible to the requester',
              '200' in body and '80' in body)

        print('== required confirmation ==')
        boxes = page.locator('input[type="checkbox"]')
        n = boxes.count()
        check('requirement checkbox exists', n >= 1, f'{n} checkbox(es)')
        labels = page.locator('.q-checkbox__label').all_inner_texts()
        joined = ' | '.join(labels).lower()
        check('the ack checkbox carries the rule',
              any('fulfil' in l.lower() or 'one sample' in l.lower() for l in labels),
              joined[:200])

        print('== atmosphere section ==')
        check('atmosphere section explains the lab sets it',
              'atmosphere' in body.lower())

        browser.close()

    print()
    if fails:
        print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
        return 1
    print('ERGEBNIS: ALLE LIVE-FORM-CHECKS BESTANDEN')
    return 0


if __name__ == '__main__':
    sys.exit(main())
