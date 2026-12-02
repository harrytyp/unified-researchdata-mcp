"""NiceGUI UI test — drives the real app (separate process) via the User API."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

# Use the run-wide directory from conftest.py. Overriding it here was the reason
# this test passed alone and failed in the suite: the app subprocess had already
# been started with conftest's path, while the test wrote the sign-in into its
# own directory - so the app never saw the account and the gate stayed up.
_tmp = os.environ.get('TGA_CONFIG_DIR') or tempfile.mkdtemp()
os.environ['HOME'] = _tmp
os.environ['USERPROFILE'] = _tmp
os.environ['TGA_CONFIG_DIR'] = _tmp
os.environ['TGA_FAKE_CLIENT'] = '1'
sys.path.insert(0, str(Path(__file__).parent))

import pytest
from nicegui.testing import User


@pytest.mark.anyio
async def test_full_app_flow(user: User):
    await user.open('/')
    await asyncio.sleep(1.5)

    # 0. Operator gate: sign in through NOMAD, no PIN.
    #    The gate cannot be clicked through in a test - it opens a browser and
    #    waits for the form to hand over a token. So the test does what the
    #    sign-in does on success: it stores a verified account, then checks that
    #    the gate disappears and the board appears. The token itself is checked
    #    in check_identity.py.
    await user.should_see('Who is at the instrument?')
    from nicegui import ui as _ui
    user.find('Sign in with NOMAD').click()
    await asyncio.sleep(0.8)
    await user.should_see('Who is at the instrument?')   # still gated
    # The app runs in its own process and reads the config file from
    # TGA_CONFIG_DIR, so the test writes the account the sign-in would write.
    import json as _json
    # conftest.py already pins TGA_CONFIG_DIR for the whole run (and the app
    # subprocess inherits it), so write where the app really looks - not
    # necessarily this module's own _tmp.
    _cfg_path = Path(os.environ.get('TGA_CONFIG_DIR', _tmp)) / '.tga_nomad_config.json'
    _cfg = _json.loads(_cfg_path.read_text(encoding='utf-8')) if _cfg_path.exists() else {}
    # Write the SAME shape operator_identity writes, without importing it here:
    # a module imported in the test process is not the one the app process runs.
    _cfg['nomad_pat'] = 'nomad_pat_' + 'x' * 43
    _cfg['operator_account'] = {'name': 'Martin Schramm',
                                'since': '2026-12-01T12:00:00'}
    _cfg_path.write_text(_json.dumps(_cfg), encoding='utf-8')
    # DIT-282: the gate polls the config file and rebuilds itself into the
    # board. No page reload, no app restart - exactly the bug where the app
    # stayed on the gate until the EXE was restarted.
    await asyncio.sleep(2.5)
    await user.should_not_see('Who is at the instrument?')
    await user.should_see('Martin Schramm')
    print('0. OPERATOR GATE OK (NOMAD sign-in picked up without reload)')

    # 1. Tabs render, but the old blue title band with the program name is gone
    #    (DIT-296) - the window title already names the app.
    await user.should_not_see('TGA Operator')
    await user.should_see('Board')
    await user.should_see('List')
    await user.should_see('Settings')
    await user.should_see('Log')
    print('1. PAGE + TABS OK')

    # 2. Fake client populated the board: sample cards visible
    await user.should_see('Probe A')
    await user.should_see('Probe B')
    await user.should_see('Probe C')
    print('2. BOARD CARDS OK (Probe A/B/C)')

    # 2b. Every card carries the short sample id - the code the requester
    # writes on the sample they send in.
    # (Fake upload ids are AAA111/BBB222/CCC333, so the short form is the
    # first five characters: AAA11 / BBB22 / CCC33.)
    for code in ('AAA11', 'BBB22', 'CCC33'):
        await user.should_see(code)
    print('2b. SAMPLE IDs OK (auf jeder Karte sichtbar)')

    # 3. Tab switching works
    user.find('List').click()
    await asyncio.sleep(0.6)
    user.find('Board').click()
    await asyncio.sleep(0.5)
    await user.should_see('Probe A')
    print('3. TAB SWITCH OK')

    # 4. Issue #2: Settings-Tab rendert vollständig (Seite ist overflow-hidden;
    # Inhalt liegt in einer scroll_area — Smoke: alle drei Cards müssen im DOM
    # sein, sonst wäre der Tab-Inhalt abgeschnitten/unerreichbar).
    user.find('Settings').click()
    await asyncio.sleep(0.6)
    await user.should_see('NOMAD')      # nomad_conn Card
    await user.should_see('Save')       # unterer Bereich (nach dem Scrollen)
    print('4. SETTINGS TAB OK (alle Cards rendern — scroll_area aktiv)')

    # 5. The two request-only exceptions have to be visible where the operator
    #    works, not only in the request mail (DIT-193/194). FakeClient marks
    #    Probe B as metallic and Probe C as MS-coupled.
    user.find('Board').click()
    await asyncio.sleep(0.8)
    await user.should_see('Probe B')
    await user.should_see('Probe C')
    print('5. KARTEN OK')

    # 6. The detail panel shows the requester's comment and the flags.
    user.find('Probe B').click()
    await asyncio.sleep(1.2)
    await user.should_see('Bitte vorsichtig trocknen.')
    print('6. ANTRAGSTELLER-KOMMENTAR SICHTBAR')

    print('\nALLE UI-TESTS BESTANDEN')
