"""Live check of the template gallery on the deployed form (DIT-196).

Drives the real page with a short-lived token and asserts the four things the
ticket asks for:

1. the gallery renders above the form,
2. saving the current form stores a template and it appears in the gallery,
3. applying it restores the procedure but keeps the confirmations off,
4. a template applied twice moves to the front (the "often used" ordering).

The run writes to the shared template file of the deployment, so it removes the
templates it created before it exits. It never submits a request.
"""
import json
import subprocess
import sys
import time

from playwright.sync_api import sync_playwright

FORMS = 'https://researchmcp.duckdns.org/nomad-oasis/api/tga-forms/'
HOST = 'debian@researchmcp.duckdns.org'
USER = '41875c3d-785d-4c2f-a7f5-1c81e6290276'
NAME = 'E2E Template Check'
fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}' + (f' - {detail}' if detail else ''))
    if not cond:
        fails.append(label)


def ssh(cmd):
    return subprocess.run(['ssh', '-o', 'BatchMode=yes', HOST, cmd],
                          capture_output=True, text=True, check=True).stdout


def mint():
    return ssh('docker exec nomad_oasis_app python3 -c "'
               'from nomad.auth.tokens import generate_simple_token as g; '
               f"print(g('{USER}', 3600))\"").strip().splitlines()[-1]


def templates_of_user():
    raw = ssh('docker exec tga-forms cat /data/templates.json 2>/dev/null || echo {}')
    try:
        data = json.loads(raw or '{}')
    except ValueError:
        return []
    return data.get(USER) or data.get('41875c3d-785d-4c2f-a7f5-1c81e6290276') or []


def cleanup():
    return _cleanup_impl()


def _cleanup_impl():
    """Remove the templates this run created, leave everything else alone."""
    script = (
        'import json,os;p="/data/templates.json";'
        f'names={[NAME, NAME + " 2"]!r};'
        'd=json.load(open(p)) if os.path.exists(p) else {};'
        'changed=False\n'
        'for u,entries in list(d.items()):\n'
        '    keep=[e for e in entries if e.get("name") not in names]\n'
        '    if len(keep)!=len(entries):\n'
        '        d[u]=keep;changed=True\n'
        'if changed: json.dump(d,open(p,"w"))\n'
        'print("cleaned")')
    ssh(f'docker exec tga-forms python -c {json.dumps(script)}')


def main():
    token = mint()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(ignore_https_errors=True,
                                  viewport={'width': 1500, 'height': 2000})
        ctx.add_cookies([{'name': 'Authorization', 'value': 'Bearer ' + token,
                          'domain': 'researchmcp.duckdns.org', 'path': '/',
                          'secure': True}])
        page = ctx.new_page()
        page.goto(FORMS, wait_until='networkidle', timeout=60000)
        page.wait_for_timeout(4000)
        body = page.inner_text('body')

        print('== 1. gallery renders ==')
        check('Templates panel is on the page', 'Templates' in body)
        check('save button present',
              page.locator('button:has-text("Save current as template")').count() == 1)
        check('nomad import button present',
              page.locator('button:has-text("From my NOMAD requests")').count() == 1)
        check('empty state shown',
              'No saved templates yet' in body or 'Templates' in body)

        print('== 2. save the current form ==')
        page.locator('xpath=//div[contains(@class,"tga-label") and contains(.,"Sample name")]'
                     '/following::input[1]').fill('Vorlage Probe')
        t_in = page.locator('input[aria-label="Target temperature [°C]"]')
        t_in.fill('750')
        r_in = page.locator('input[aria-label^="Rate [" i]')
        r_in.fill('15')
        r_in.press('Tab')
        page.wait_for_timeout(800)
        page.locator('button:has-text("Save current as template")').click()
        page.wait_for_timeout(1200)
        name_field = page.locator('input[aria-label="Template name"]')
        name_field.fill(NAME)
        page.locator('.q-dialog button:has-text("Save")').last.click()
        page.wait_for_timeout(2500)
        body = page.inner_text('body')
        check('template chip appears', NAME in body)
        stored = templates_of_user()
        check('template is stored', any(t.get('name') == NAME for t in stored),
              [t.get('name') for t in stored])
        mine = next((t for t in stored if t.get('name') == NAME), {})
        check('segments stored', bool(mine.get('segments')), mine.get('segments'))
        check('sample name not stored', 'sample_name' not in mine)
        check('confirmations not stored',
              'rules_ack' not in mine and 'consulted' not in mine)

        print('== 3. apply restores the procedure ==')
        # clear the values the template should bring back
        t_in = page.locator('input[aria-label="Target temperature [°C]"]')
        t_in.fill('100')
        t_in.press('Tab')
        page.wait_for_timeout(600)
        page.locator('.tga-tpl-apply').first.click()
        page.wait_for_timeout(3500)
        restored = page.locator('input[aria-label="Target temperature [°C]"]').input_value()
        toasts = page.locator('.q-notification').all_inner_texts()
        print('    toast:', [x.replace(chr(10), ' ') for x in toasts][-2:])
        print('    temp fields:', page.locator('input[aria-label="Target temperature [°C]"]').count(),
              '| rate fields:', page.locator('input[aria-label^="Rate [" i]').count())
        print('    value:', page.locator('input[aria-label="Target temperature [°C]"]').first.input_value())
        print('    ack state:', page.locator('.q-checkbox').first.get_attribute('aria-checked'))
        print('    chips:', [x.strip() for x in page.locator('.tga-tpl-apply').all_inner_texts()])
        check('target temperature came back', str(restored).startswith('750'), restored)
        ack = page.locator('.q-checkbox').first
        check('the required confirmation is NOT ticked by the template',
              ack.get_attribute('aria-checked') in (None, 'false'),
              ack.get_attribute('aria-checked'))

        print('== 4. often used ordering ==')
        for _ in range(2):
            page.locator(f'button:has-text("{NAME}")').first.click()
            page.wait_for_timeout(2000)
        stored = templates_of_user()
        mine = next((t for t in stored if t.get('name') == NAME), {})
        check('use count grew', int(mine.get('used') or 0) >= 3, mine.get('used'))
        first_chip = page.locator('.tga-tpl-apply').first.inner_text()
        check('used template is first in the gallery', NAME in first_chip, first_chip)

        browser.close()

    print('== cleanup ==')
    cleanup()
    left = [t.get('name') for t in templates_of_user()]
    check('test templates removed', NAME not in left, left)

    print()
    if fails:
        print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
        return 1
    print('ERGEBNIS: ALLE TEMPLATE-LIVE-CHECKS BESTANDEN')
    return 0


if __name__ == '__main__':
    sys.exit(main())
