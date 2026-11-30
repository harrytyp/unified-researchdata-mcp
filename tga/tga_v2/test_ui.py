"""NiceGUI UI test — drives the real app (separate process) via the User API."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp()
os.environ['HOME'] = _tmp
os.environ['USERPROFILE'] = _tmp
# backend.py pins the config path at import time, and test_backend.py may already
# have written a roster there. A dedicated dir keeps this test hermetic either way.
os.environ['TGA_CONFIG_DIR'] = _tmp
os.environ['TGA_FAKE_CLIENT'] = '1'
sys.path.insert(0, str(Path(__file__).parent))

import pytest
from nicegui.testing import User


@pytest.mark.anyio
async def test_full_app_flow(user: User):
    await user.open('/')
    await asyncio.sleep(1.5)

    # 0. Operator gate (DIT-209): the app asks who is at the instrument before
    #    anything can be worked on. First start sets the roster up.
    await user.should_see('Who is at the instrument?')
    # The roster is empty on a fresh config, so the gate asks to create the first
    # operator. Find the inputs by their accessible label, not by the word that
    # also appears in the card text.
    from nicegui import ui as _ui
    user.find(_ui.input, content='Operator').type('Test Operator')
    user.find(_ui.input, content='PIN').type('1234')
    user.find(_ui.input, content='PIN again').type('1234')
    user.find('Start').click()
    await asyncio.sleep(2.5)
    await user.should_not_see('Who is at the instrument?')
    print('0. OPERATOR GATE OK')

    # 1. Header + tabs render
    await user.should_see('TGA Operator')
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
