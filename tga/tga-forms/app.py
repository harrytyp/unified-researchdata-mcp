"""TGA Measurement Request: a guided form hosted under the NOMAD login.

Lives under /nomad-oasis/api/tga-forms/ (cookie path of the NOMAD GUI), so it
inherits the NOMAD session via the 'Authorization' cookie and creates real
TgaMeasurement entries (upload + process_now -> .tprc) through the internal API.

Design: Linear-inspired (Inter, indigo accent, luminance surfaces), English,
dark/light toggle persisted per browser session.
"""
import base64
import html
import os
import re
import urllib.parse
import uuid

from nicegui import app, ui
from starlette.requests import Request

from session_email import email_from_token

import instructions as instructions_mod
import nomad_api
from segments_check import preflight_segments
import templates as templates_mod
import ui_notify
from notify import settings as settings_mod
from style_css import CSS

TITLE = 'TGA Measurement Request'
ACCENT = '#5e6ad2'

SEGMENT_TYPES = [
    # Only the temperature program is the requester's to define. Gas flow steps
    # are part of the lab's instrument setup and are not offered here.
    {'id': 'ramp', 'label': 'Ramp (heat / cool)'},
    {'id': 'isothermal', 'label': 'Isothermal (hold)'},
]
SEG_LABEL = {s['id']: s['label'] for s in SEGMENT_TYPES}
OPEN_LOGIN_JS = ('(e) => { try { window.__tgaLogin = window.open("/nomad-oasis/gui", "_blank"); } '
                 'catch (err) {} '
                 # No fallback to window.location: on the operator sign-in page that
                 # navigated the page AWAY to the NOMAD GUI, so the hand-off never
                 # happened and the app waited forever while the browser sat signed
                 # in on the TGA overview. The poller below reloads this page as soon
                 # as the cookie is there, so a blocked popup only means the user has
                 # to allow it (the button can be clicked again).
                 'if (!window.__tgaLogin) { alert("Please allow the popup: sign-in opens '
                 'in a second tab. Then use the button again."); } }')

# Wait until the Authorization cookie appears, then close the login window and
# reload this page (the page was built before the sign-in, so it has to be
# rebuilt with the session in place).
AUTH_POLL_JS = '''
    <script>
    (function pollAuth() {
        if (document.cookie.includes('Authorization=')) {
            try { if (window.__tgaLogin && !window.__tgaLogin.closed) window.__tgaLogin.close(); } catch (err) {}
            location.reload();
        } else {
            setTimeout(pollAuth, 1000);
        }
    })();
    </script>
'''

# Same idea for a session that ran out of time: here the (expired) cookie is
# still present, so waiting for it to appear would reload in a loop. Wait for a
# *new* value instead - signing in again replaces the cookie.
# Wait until the browser holds a different token, then reload this page.
# Started with ui.run_javascript, NOT by adding this as <script> to the body:
# HTML that arrives after the page is loaded does not execute its scripts, the
# browser drops them. The session panel therefore never came back on its own.
AUTH_POLL_JS = '''
    (function () {
        var find = function () {
            return (document.cookie.split('; ').find(function (c) {
                return c.indexOf('Authorization=') === 0;
            }) || '');
        };
        var start = find();
        (function pollAuth() {
            var now = find();
            if (now && now !== start) {
                try { if (window.__tgaLogin && !window.__tgaLogin.closed) window.__tgaLogin.close(); } catch (err) {}
                location.reload();
            } else {
                setTimeout(pollAuth, 1000);
            }
        })();
    })();
'''
AUTH_REFRESH_JS = '<script>' + AUTH_POLL_JS + '</script>'



# The purge gas flows are the lab's instrument setup. They are the same for
# every measurement and a wrong value would silently change the atmosphere, so
# the lab sets them and the form no longer offers them.
# Lab standards: N2 sample 200 / balance 200 mL/min, air sample 80 / balance
# 80 mL/min. 40 mL/min is the reserve / purge flow and is NOT written as a
# standard. The numbers below are the request default (N2 line, 200/200); the
# balance flow the instrument actually runs is set by the lab.
LAB_SAMPLE_FLOW = 200.0     # mL/min sample purge gas
LAB_BALANCE_FLOW = 80.0     # mL/min balance purge gas
LAB_FLOW_UNIT = 'mL/min'

# Crucibles: platinum is the lab standard. Metallic samples need an aluminium
# crucible; whether one is available (or has to be ordered) is part of the
# consultation, not of the form.
CRUCIBLES = ['Platinum']

# ── Sample rules (the "Sample requirements" panel shows these to the user) ──
PAN_MAX_MM = 5            # the sample has to fit the pan: max 5 x 5 mm
MASS_MAX_MG = 100.0       # hard upper limit for the weighed sample
MASS_OPT_MG = 50.0        # weight the lab aims for
RUNTIME_CONSULT_H = 24    # runs longer than a day have to be agreed first
PEDRO = 'p.braun@tum.de'
LUCA = 'luca.reichert@tum.de'
CONTACTS = f'Pedro Braun ({PEDRO}) or Luca Reichert ({LUCA})'
# Where the samples go - the requester only learns this together with the
# sample ID, so it is shown in the confirmation and nowhere else.
LAB_ADDRESS = (
    'TUM School of Engineering and Design',
    'Department of Materials Engineering',
    'Lehrstuhl für Werkstoffwissenschaften',
    'Boltzmannstr. 15',
    '85748 Garching',
    'Room MW 2228',
)
# Unit options per quantity: exactly the units NOMAD's unit system accepts for
# these quantities. The user enters the value in whichever of these they think
# in; nomad_api.build_archive converts it into the schema's canonical unit, so
# the NOMAD entry and the generated .tprc always carry canonical units.
UNIT_TEMP = ['°C', 'K']
UNIT_RATE = ['°C/min']  # heating rate is °C/min only - no switching offered
UNIT_TIME = ['min', 's', 'h']
UNIT_FLOW = ['mL/min', 'L/min']

# TGA operator group in NOMAD. It is written into every request as a co-author:
# the submitting user stays the owner (and keeps seeing the upload in the GUI),
# while any operator account can see the request and put the result into it.
OPERATOR_GROUP = 'tga-operators-6a7ae5e4cec5e87bf39df8a3'
# NOMAD GUI base, for the deep link to a created upload.
GUI_BASE = 'https://researchmcp.duckdns.org/nomad-oasis/gui'

# Short sample id handed to the requester on submit. It is the first
# characters of the NOMAD upload_id, so the same code appears on the operator's
# board card and can be matched back to the full upload id in NOMAD.
# Written on the sample by hand, so keep it short enough to write.
SAMPLE_ID_LEN = 5


# ── Per-session state (multi-user safe) ─────────────────────────────────────
def st() -> dict:
    return app.storage.client


def default_form() -> dict:
    return {
        'sample_name': '',
        # Platinum ist der Standard des Labors. Bei metallic schreibt
        # build_archive 'Alumina' ins Archiv - das Labor entscheidet, wenn der
        # Antrag angenommen wird.
        'crucible_type': 'Platinum',
        # The atmosphere and the flows belong to the lab, so they are prefilled
        # and not editable (see LAB_SAMPLE_FLOW). The crucible slot is assigned
        # by the operators, not by the requester, so the form carries no pan
        # number - and no sample mass: the operator weighs the sample.
        'gas_atmosphere': 'N2',
        # Keine Fluss-Werte im Antrag: die Purge-Fluesse sind die Einstellung
        # des Labors und werden von der Bediener-App beim Export in den
        # TRIOS-Ordner eingesetzt (tprc_builder.apply_flows).
        # procedure_name is left empty on purpose: it is suggested from the
        # segments (see update_method_suggestion) unless the user edits it.
        'procedure_name': '', 'last_suggestion': '', 'comments': '',
        # units the user enters values in (converted to canonical on submit).
        # The rate is fixed to °C/min - it is no longer switchable.
        'mass_unit': 'mg', 'temp_unit': '°C', 'rate_unit': '°C/min',
        'time_unit': 'min', 'flow_unit': LAB_FLOW_UNIT,
        # Sample rules: one statement that the sample fulfils them (what the
        # software cannot check), plus the metallic flag that switches the
        # crucible rule and the consultation.
        'rules_ack': False,
        # DIT-293: TGA heats the sample, so a run can destroy it. The requester
        # has to confirm that knowingly; wanting the sample back is a separate,
        # optional wish.
        'destructive_ack': False,
        'sample_reusable': False,
        'metallic': False, 'ms_coupling': False, 'consulted': False,
        # where the result should go - prefilled from the NOMAD session
        'requester_email': '',
        # Optional: ohne Haken bekommt der Antragsteller keine Mail. Die
        # Zustimmung gehoert zum Antrag, deshalb steht sie im Formular.
        'notify_requester': False,
    }


def default_segments() -> list:
    return [{'type': 'ramp', 'end_temp': None, 'rate': None,
             'duration_min': None, 'flow_rate': None}]


def get_form() -> dict:
    s = st()
    if 'form' not in s:
        s['form'] = default_form()
    return s['form']


def get_segments() -> list:
    s = st()
    if 'segments' not in s:
        s['segments'] = default_segments()
    return s['segments']


def auth_token() -> str:
    return st().get('auth', '')


async def fresh_token() -> str:
    """The token to submit with - read from the browser, not from page load.

    st()['auth'] is frozen while the page is built. The page then stays open
    while the form is filled in, and NOMAD's GUI keeps refreshing the
    Authorization cookie in the browser - but this websocket connection still
    carries the cookie from page load. Submitting with that frozen value ends
    in 'HTTP 401 ... Expired token.' once it has aged out (reproduced with a
    60 s token: form loaded fine, submit failed), so ask the browser for the
    cookie it holds right now and fall back to the stored one.
    """
    raw = ''
    try:
        raw = await ui.run_javascript(
            'document.cookie.split("; ")'
            '.find(c => c.startsWith("Authorization="))'
            '?.substring("Authorization=".length) || ""', timeout=5)
    except Exception:
        raw = ''
    tok = urllib.parse.unquote(str(raw or '')).strip()
    if tok:
        st()['auth'] = tok
        return tok
    return auth_token()


def current_user() -> dict | None:
    tok = auth_token()
    return nomad_api.user_from_token(tok) if tok else None


async def prefill_session_fields():
    """Fill in what the session already knows - the requester can override it.

    Whether this finds an address depends on the login token: NOMAD's realm
    hands out a claim only if the Keycloak client includes the email scope. If
    it does not, the field simply stays empty for the requester to fill in.
    """
    try:
        tok = await fresh_token()
    except Exception:
        return
    email = email_from_token(tok)
    if not email:
        return
    form = get_form()
    if (form.get('requester_email') or '').strip():
        return  # the user typed one already, do not overwrite it
    form['requester_email'] = email
    field = unit_refs.get('requester_email')
    if field is not None:
        try:
            field.value = email
        except Exception:
            pass


# ── Segment card UI ──────────────────────────────────────────────────────────
def apply_segment_visibility(seg: dict, refs: dict):
    t = seg['type']
    vis = {'ramp': {'end_temp': True, 'rate': True, 'duration_min': False, 'flow_rate': False},
           'isothermal': {'end_temp': False, 'rate': False, 'duration_min': True, 'flow_rate': False}}
    # Unknown/legacy types keep the flow field visible: the type list no longer
    # offers gas flow steps, but an old session may still carry one.
    vis = vis.get(t, {'end_temp': False, 'rate': False, 'duration_min': False, 'flow_rate': True})
    for k, ref in refs.items():
        ref.set_visibility(vis[k])


def set_field(idx: int, key: str, value):
    segs = get_segments()
    if value in (None, ''):
        segs[idx][key] = None
    else:
        try:
            segs[idx][key] = float(value)
        except (TypeError, ValueError):
            segs[idx][key] = None
    # the method name is derived from the segments, so it has to follow every
    # edit of a segment value - and so do the run time estimate and the
    # consultation rule, which depend on the program
    update_method_suggestion()
    update_runtime_label()
    update_consult_box()


# ── Units ────────────────────────────────────────────────────────────────────
# The numbers the user sees are in the unit they picked; nomad_api.build_archive
# converts everything into the schema's canonical unit on submit. When a unit
# dropdown is changed, values already entered are converted so the physical
# value stays the same (same behaviour as NOMAD's own ELN form).
unit_refs = {}
# Widgets that the sample rules have to reach (metallic and MS warning block,
# consultation block, run-time label, required-checkbox). Per page build, like
# unit_refs.
rules_refs = {}


def _convert_value(kind: str, value, old_unit: str, new_unit: str):
    if value is None or old_unit == new_unit:
        return value
    canonical = nomad_api.to_canonical(kind, value, old_unit)
    return nomad_api.from_canonical(kind, canonical, new_unit)


def change_unit(kind: str, new_unit: str, seg_keys=None, form_keys=None):
    """Switch the unit for one quantity, keeping the physical values intact."""
    form = get_form()
    old_unit = form.get(f'{kind}_unit') or new_unit
    form[f'{kind}_unit'] = new_unit
    if old_unit == new_unit:
        return
    for key in (seg_keys or []):
        for seg in get_segments():
            seg[key] = _convert_value(kind, seg.get(key), old_unit, new_unit)
    for key in (form_keys or []):
        form[key] = _convert_value(kind, form.get(key), old_unit, new_unit)
        ref = unit_refs.get(key)
        if ref is not None:
            try:
                ref.value = form.get(key)
            except Exception:
                pass
    if seg_keys:
        rebuild_segments()
    else:
        update_method_suggestion()


def set_segment_type(idx: int, seg_type: str):
    get_segments()[idx]['type'] = seg_type


def move_segment(idx: int, delta: int):
    segs = get_segments()
    j = idx + delta
    if 0 <= j < len(segs):
        segs[idx], segs[j] = segs[j], segs[idx]
        rebuild_segments()


def remove_segment(idx: int):
    del get_segments()[idx]
    rebuild_segments()


def add_segment():
    get_segments().append({'type': 'ramp', 'end_temp': None, 'rate': None,
                           'duration_min': None, 'flow_rate': None})
    rebuild_segments()


seg_container = None
method_input = None


def update_method_suggestion():
    """Keep the method name in sync with the segments.

    The name is patched into the .tprc (it is the procedure name the operator
    sees in TRIOS), so the segments themselves are the most useful default.
    It is only filled while the field still holds the automatic suggestion (or
    is empty) - once the user types a name of their own, theirs wins.
    """
    form = get_form()
    name = nomad_api.suggest_method_name(
        get_segments(), temp_unit=form.get('temp_unit') or '°C',
        rate_unit=form.get('rate_unit') or '°C/min',
        time_unit=form.get('time_unit') or 'min',
        flow_unit=form.get('flow_unit') or 'mL/min',
        gas=form.get('gas_atmosphere'))
    current = form.get('procedure_name') or ''
    if current and current != (form.get('last_suggestion') or ''):
        return  # the user wrote their own name - leave it alone
    form['last_suggestion'] = name
    form['procedure_name'] = name
    if method_input is not None:
        try:
            method_input.value = name
        except Exception:
            pass


def on_sample_name_change(value):
    get_form()['sample_name'] = value
    # the consultation mail prefills the sample name, so it has to follow
    update_consult_box()


def update_runtime_label():
    """Show the estimated run time - the >1 day rule depends on it."""
    label = rules_refs.get('runtime')
    if label is None:
        return
    hours = estimated_runtime_h()
    if hours is None:
        label.set_text('Estimated run time: fill in the segments to see it.')
        label.classes(remove='tga-rules-warn')
        return
    text = f'Estimated run time: about {hours:.1f} h'
    if hours > RUNTIME_CONSULT_H:
        label.set_text(text + ' - longer than 1 day, needs a consultation first.')
        label.classes(add='tga-rules-warn')
    else:
        label.set_text(text + '.')
        label.classes(remove='tga-rules-warn')


def update_consult_box():
    """Render the consultation gate only when the request actually needs one.

    A metallic sample (the alumina crucible may have to be ordered), an
    MS-coupled measurement and a run above a day all have to be agreed with the
    lab first. The checkbox it contains is what validate() requires.
    """
    box = rules_refs.get('consult')
    if box is None:
        return
    reasons = consultation_reasons()
    box.clear()
    with box:
        if not reasons:
            return
        with ui.element('div').classes('tga-consult'):
            ui.icon('support_agent', color='#f59e0b').classes('text-3xl')
            ui.label('Consultation needed before this can be measured') \
                .classes('tga-rules-title')
            for reason in reasons:
                ui.label('- ' + reason).classes('tga-rules-text')
            ui.label(f'Please contact {CONTACTS} before submitting.') \
                .classes('tga-rules-text')
            ui.label('Write to them and say what has to be agreed - the sample name is '
                     'enough, the request does not exist yet. The link opens a mail with '
                     'what the form already knows.').classes('tga-rules-text')
            ui.link('Open the prefilled email to Pedro and Luca', consultation_mailto()) \
                .classes('tga-consult-link')
            ui.checkbox(f'I have contacted {CONTACTS} about this.',
                        value=bool(get_form().get('consulted')),
                        on_change=lambda e: get_form().update(consulted=bool(e.value)))


# ── Warnblocks for the two exceptions ───────────────────────────────────────
def _warn_block(box, icon: str, title: str, lines):
    """Draw one warning block, or clear it when the flag is off.

    Not a gate: the request stays submittable once the consultation is
    confirmed. The block only says what the requester is getting into.
    """
    if box is None:
        return
    box.clear()
    if not lines:
        return
    with box:
        with ui.element('div').classes('tga-consult'):
            ui.icon(icon, color='#f59e0b').classes('text-3xl')
            ui.label(title).classes('tga-rules-title')
            for line in lines:
                ui.label(line).classes('tga-rules-text')


def update_metal_warning():
    form = get_form()
    _warn_block(rules_refs.get('metal_warn'), 'warning', 'Metallic sample', [
        'Metallic samples need an aluminium crucible. The lab has to check that '
        'one is available and may have to order it first.',
        'They are only accepted after agreeing the measurement with the lab.',
        f'Write to {CONTACTS} before submitting - the checkbox above the submit '
        'button asks for that confirmation.',
    ] if form.get('metallic') else [])


def update_ms_warning():
    form = get_form()
    _warn_block(rules_refs.get('ms_warn'), 'science',
                'Mass-spectrometer coupling', [
                    'The coupling is a manual workflow: the lab has to prepare the '
                    'instrument for it.',
                    'It is only available after agreeing the measurement with the lab.',
                    f'Write to {CONTACTS} before submitting - the checkbox above the '
                    'submit button asks for that confirmation.',
                ] if form.get('ms_coupling') else [])


def update_reuse_warning():
    """Plain note for the optional "use the sample afterwards" wish.

    No alarm styling: this is not a gate and not a problem with the request,
    only a consequence of a high final temperature that the requester should
    know about before submitting.
    """
    box = rules_refs.get('reuse_warn')
    if box is None:
        return
    box.clear()
    if get_form().get('sample_reusable'):
        with box:
            ui.label('A high final temperature is a problem for this, because the '
                     'program then only cools down.').classes('tga-hint')


def on_sample_reuse_change(value):
    get_form()['sample_reusable'] = bool(value)
    update_reuse_warning()


def on_destructive_change(value):
    """Update the confirmation and keep an already-shown error list honest.

    Ticking the box while the summary from a failed submit is on screen must
    remove its line there too, without moving focus away from the checkbox.
    """
    get_form()['destructive_ack'] = bool(value)
    show_field_error('destructive_ack', '')
    if rules_refs.get('errors_active'):
        announce_errors([message for _, message in validate()], focus=False)


def on_metallic_change(value):
    """Metallic sample: request only. Warn, keep the consultation gate."""
    get_form()['metallic'] = bool(value)
    update_metal_warning()
    update_consult_box()


def on_coupling_change(value):
    """MS coupling: request only. Warn, keep the consultation gate."""
    get_form()['ms_coupling'] = bool(value)
    update_ms_warning()
    update_consult_box()


def rebuild_segments():
    if seg_container is None:
        return
    seg_container.clear()
    with seg_container:
        segs = get_segments()
        if not segs:
            with ui.row().classes('items-center gap-2 text-grey-5'):
                ui.icon('info')
                ui.label('No segments yet. Add at least one to continue.')
        for i in range(len(segs)):
            segment_card(i)
    update_method_suggestion()
    # the run time and the consultation rule follow the segment list
    update_runtime_label()
    update_consult_box()


def segment_card(idx: int):
    seg = get_segments()[idx]

    def on_type(e):
        # A keystroke can race the page teardown (browser reload): the client
        # context is gone and rebuild_segments() would raise 'The parent
        # element this slot belongs to has been deleted.' - the reload rebuilds
        # the page anyway, so ignore the event.
        try:
            set_segment_type(idx, e.value)
            # rebuild to show the right fields for the new type
            rebuild_segments()
        except RuntimeError:
            return

    def on_field(key):
        return lambda e: set_field(idx, key, e.value)

    with ui.element('div').classes('tga-seg') as card:
        with ui.element('div').classes('tga-seg-head'):
            with ui.row().classes('items-center gap-2 w-full'):
                ui.icon('swap_vert' if False else 'thermostat').classes('tga-seg-icon')
                ui.label(f'Segment {idx + 1}').classes('tga-seg-title')
                ui.space()
                ui.button(icon='arrow_upward', on_click=lambda: move_segment(idx, -1)) \
                    .props('flat round dense size=sm')
                ui.button(icon='arrow_downward', on_click=lambda: move_segment(idx, +1)) \
                    .props('flat round dense size=sm')
                ui.button(icon='close', on_click=lambda: remove_segment(idx)) \
                    .props('flat round dense size=sm color=red-5').tooltip('Remove segment')
        ui.select({s['id']: s['label'] for s in SEGMENT_TYPES},
                  value=seg['type'], label='Segment type', on_change=on_type) \
            .props('outlined dense').classes('w-full')
        with ui.row().classes('w-full gap-3 items-start'):
            _f = get_form()
            inp_end = ui.number(f'Target temperature [{_f["temp_unit"]}]', value=seg.get('end_temp'),
                                on_change=on_field('end_temp')).props('outlined dense').classes('min-w-44')
            inp_rate = ui.number(f'Rate [{_f["rate_unit"]}]', value=seg.get('rate'),
                                 on_change=on_field('rate')).props('outlined dense').classes('min-w-44')
            inp_dur = ui.number(f'Hold time [{_f["time_unit"]}]', value=seg.get('duration_min'),
                                on_change=on_field('duration_min')).props('outlined dense').classes('min-w-44')
        # No gas flow field: the flow steps belong to the lab's setup, not to
        # the requester. A legacy segment that still carries a flow step simply
        # shows nothing extra here (the value is written on submit).
        apply_segment_visibility(seg, {'end_temp': inp_end, 'rate': inp_rate,
                                       'duration_min': inp_dur})


# ── Validation & submit ──────────────────────────────────────────────────────
# ── Sample rules: what the form can check by itself ─────────────────────────
def estimated_runtime_h() -> float | None:
    """Rough run time of the entered program, in hours.

    Ramps are estimated from room temperature (25 degC) to their target at the
    entered rate, holds count in full, mass/balance flow steps add no time.
    This is an estimate: it exists so the ">1 day needs a consultation" rule is
    visible *before* submitting, not to predict the exact run.
    """
    segs = get_segments()
    if not segs:
        return None
    total_min = 0.0
    known = False
    for seg in segs:
        t = seg.get('type')
        if t == 'ramp':
            end, rate = seg.get('end_temp'), seg.get('rate')
            if end is None or not rate:
                continue
            # the rate is entered in degC/min or K/min - same step size either way
            total_min += max(0.0, (float(end) - 25.0)) / abs(float(rate))
            known = True
        elif t == 'isothermal':
            dur = seg.get('duration_min')
            if dur is not None:
                total_min += float(dur)
                known = True
    return (total_min / 60.0) if known else None


def consultation_reasons() -> list:
    """Why this request has to be agreed with the lab before it is measured."""
    form = get_form()
    reasons = []
    if form.get('metallic'):
        reasons.append('metallic sample - the alumina crucible may have to be ordered')
    if form.get('ms_coupling'):
        reasons.append('mass-spectrometer coupled measurement')
    hours = estimated_runtime_h()
    if hours is not None and hours > RUNTIME_CONSULT_H:
        reasons.append(f'run time above 1 day (estimated ~{hours:.0f} h)')
    return reasons


def consultation_mailto() -> str:
    """A prefilled mail, so 'arrange a consultation' is one click and not a guess.

    The form asks for the consultation *before* the request is sent, so there is
    no sample id yet - the mail carries the sample name and the reason instead.
    """
    form = get_form()
    sample = (form.get('sample_name') or '').strip()
    subject = 'TGA measurement - consultation needed'
    if sample:
        subject += f' - {sample}'
    reasons = '; '.join(consultation_reasons()) or 'to be agreed'
    body = (
        'Hello,\n\n'
        'I would like to register a TGA measurement and need a consultation.\n\n'
        f'Sample: {sample or "(name not set yet)"}\n'
        f'Reason: {reasons}\n'
        f'Atmosphere: {form.get("gas_atmosphere") or "N2"}\n'
        f'Estimated run time: {estimated_runtime_h() or 0:.1f} h\n\n'
        'What I want to measure:\n\n\n'
        'Best regards\n'
    )
    return ('mailto:' + urllib.parse.quote(PEDRO) + ',' + urllib.parse.quote(LUCA)
            + '?subject=' + urllib.parse.quote(subject)
            + '&body=' + urllib.parse.quote(body))


def mark_ack_error(flag: bool = True):
    """Paint the required rules checkbox red while it is missing.

    ui.notify alone was easy to miss: the toast disappears after a few seconds
    and the 'Submit' click then looks like it did nothing. The checkbox keeps
    the error state until it is ticked.
    """
    box = rules_refs.get('ack')
    if box is None:
        return
    try:
        if flag:
            box.props('error')
        else:
            box.props(remove='error')
        box.update()
    except Exception:
        # the page may be torn down (reload) - the reload rebuilds it anyway
        pass


def show_field_error(field: str, message: str):
    """Put a validation message next to the field it belongs to.

    A toast in the corner names the problem but not the field, and it is gone
    after a few seconds. The label sits directly under the input, carries
    aria-invalid on the control and is announced once through the page's single
    polite live region (see announce_errors) - not on every keystroke.
    """
    ref = unit_refs.get(f'{field}_error')
    inp = unit_refs.get(field)
    # The ids are set explicitly via .props('id=...'); .html_id would hand back
    # NiceGUI's internal id (c130), which points at nothing in the page.
    err_id = f'tga-{field}-error'
    hint_id = {'sample_name': 'tga-name-hint',
               'requester_email': 'tga-email-hint',
               'destructive_ack': 'tga-destructive-hint'}.get(field)
    if ref is not None:
        try:
            ref.set_text(message)
        except Exception:
            pass
    if inp is not None:
        try:
            if message:
                inp.props('error')
                # aria-invalid must be set at the same moment the visual state
                # changes, otherwise screen readers announce it before the user
                # has done anything with the field.
                inp.props('aria-invalid=true')
                inp.props(f'aria-describedby={err_id}')
            else:
                inp.props(remove='error')
                # Back to the help text, not "no description": the field keeps
                # its explanation, and aria-invalid is never left unset (Firefox
                # and Safari report an empty required field as invalid on load).
                inp.props('aria-invalid=false')
                if hint_id:
                    inp.props(f'aria-describedby={hint_id}')
        except Exception:
            pass


def announce_errors(errs: list, focus: bool = True):
    """Announce the whole error list once, politely, and route focus.

    One role=status region for the page instead of one toast per problem: the
    operator (and a screen reader) gets the complete list in reading order.
    focus=False is for refreshing an already-visible list while the user is
    correcting a field (ticking the destructive confirmation) - it must not
    pull focus back to the first remaining problem.
    """
    rules_refs['errors_active'] = bool(errs)
    box = rules_refs.get('error_summary')
    if box is not None:
        try:
            box.clear()
            with box:
                if errs:
                    with ui.element('div').classes('tga-errors') \
                            .props('role=status aria-live=polite aria-atomic=true'):
                        ui.icon('error_outline').classes('tga-errors-icon')
                        with ui.column().classes('gap-0'):
                            ui.label('This request cannot be sent yet:').classes(
                                'tga-errors-title')
                            for e in errs:
                                ui.label(f'· {e}').classes('tga-errors-item')
        except Exception:
            pass
    if not focus:
        return
    try:
        # Native validation moves focus to the first invalid control by itself;
        # this form validates in Python, so it has to move it. A checkbox puts
        # its real control on the role=checkbox element (the native <input> is
        # hidden), so do not focus that hidden input.
        ui.run_javascript(
            "setTimeout(() => {"
            "  const el = document.querySelector('[aria-invalid=\"true\"]');"
            "  if (el) { const i = el.matches('input,textarea,select') ? el"
            "             : (el.querySelector('input:not(.q-checkbox__native),"
            "                               textarea,select') || el);"
            "             i.focus({preventScroll: false}); }"
            "}, 60);")
    except Exception:
        pass


def validate() -> list:
    """Return the blocking problems as (field, message) pairs.

    The field name matters: submit() puts the message under that control and
    moves focus to it. A bare list of strings forced the requester to hunt for
    the field a toast was talking about.
    """
    errs = []
    form = get_form()
    if not form['sample_name'].strip():
        errs.append(('sample_name', 'Please enter a sample name.'))
    email = (form.get('requester_email') or '').strip()
    if not email:
        errs.append(('requester_email',
                     'Please enter the email address the result should go to.'))
    elif '@' not in email or '.' not in email.split('@')[-1]:
        errs.append(('requester_email',
                     'That does not look like an email address.'))
    # Keine Massenpruefung mehr: der Operator wiegt die Probe, das Geraet
    # protokolliert sie. Der Tiegel folgt aus der Probe (build_archive).
    if not form.get('rules_ack'):
        errs.append(('rules_ack',
                     'Please confirm that your sample fulfils the sample requirements.'))
    if not form.get('destructive_ack'):
        errs.append(('destructive_ack',
                     'Please confirm that this measurement can be destructive to '
                     'your sample.'))
    reasons = consultation_reasons()
    if reasons and not form.get('consulted'):
        errs.append(('consulted',
                     'This request needs a consultation first (' + '; '.join(reasons)
                     + f'): please confirm that you have contacted {CONTACTS}.'))
    segs = get_segments()
    if not segs:
        errs.append(('segments', 'At least one temperature segment is required.'))
    # Same validator the .tprc builder uses. The form used to carry its own copy
    # of these rules, so a request could pass here and be rejected on the server
    # (or the other way round). One source of truth: if it would not build, the
    # request must not be submitted.
    for problem in preflight_segments(segs):
        errs.append(('segments', problem))
    return errs


def create_request(tok: str, archive: dict, file_name: str, display_name: str,
                   name_prefix: str) -> dict:
    """Create the request upload and wire up operator access.

    Runs OFF the UI thread (submit() awaits it through run.io_bound): NOMAD
    takes ~10 s to process a new upload, and the follow-up metadata edit that
    adds the operator group is rejected while that processing is still running
    ("'NoneType' object has no attribute 'is_blocking'"). Blocking the NiceGUI
    event loop for that long would freeze the page for every user.

    Returns {'status', 'uid', 'error', 'group_status'}.
    """
    out = {'status': None, 'uid': None, 'error': None, 'group_status': None}
    st_code, uid, body = nomad_api.create_tga_upload(
        tok, archive, file_name, display_name)
    out['status'] = st_code
    if st_code not in (200, 201):
        out['error'] = body[:140]
        return out
    if not uid:
        import time
        time.sleep(4)
        uid = nomad_api.find_newest_upload(tok, name_prefix)
    out['uid'] = uid
    if uid and OPERATOR_GROUP:
        # add_operator_group waits for the upload to be idle first
        try:
            gst, _ = nomad_api.add_operator_group(tok, uid, OPERATOR_GROUP)
            out['group_status'] = gst
        except Exception as e:
            out['group_status'] = f'error: {e}'
    return out


def show_session_expired(detail: str = '', box=None, message: str = ''):
    """Explain a 401/403 as an expired session and offer the way back in.

    A 401 is not a problem with the form: the session token NOMAD was handed
    is no longer valid (it aged out while the form was being filled). Nothing
    was created and the entries are still in the form, so signing in again and
    pressing submit once more is all it takes. Without this the user only saw
    the raw API error and had no idea whether their data was lost.

    box lets another page (the request list) draw this same panel; the wording
    and the script that reloads the page after signing in stay in one place.
    """
    target = result_box if box is None else box
    target.clear()
    with target:
        with ui.element('div').classes('tga-expired'):
            ui.icon('lock_clock', color='#f59e0b').classes('text-4xl')
            ui.label('NOMAD session expired').classes('tga-success-title')
            ui.label(message or
                     'Your sign-in was no longer valid when the request was sent, '
                     'so nothing was created. Sign in again and press submit once '
                     'more - your entries are kept.').classes('text-sm text-grey-5')
            ui.button('Sign in to NOMAD', icon='login') \
                .on('click', js_handler=OPEN_LOGIN_JS) \
                .props('unelevated').classes('tga-cta')
            if detail:
                ui.label(detail).classes('tga-mono')
    ui.run_javascript(AUTH_POLL_JS)


async def submit():
    from nicegui import run
    errs = validate()
    if errs:
        # Clear the previous round, then show every problem once: per-field
        # messages (visual + aria-invalid) and a single live region for the
        # whole list, with focus moved to the first invalid control.
        for field in ('sample_name', 'requester_email', 'destructive_ack'):
            show_field_error(field, '')
        for field, message in errs:
            if field in ('sample_name', 'requester_email', 'destructive_ack'):
                show_field_error(field, message)
        # the required sample-rules checkbox has to be *visible* as the
        # culprit, not just a toast that fades away
        mark_ack_error(any(f == 'rules_ack' for f, _ in errs))
        announce_errors([msg for _, msg in errs])
        return
    mark_ack_error(False)
    announce_errors([])
    tok = await fresh_token()
    if not tok:
        ui.notify('Not logged in. Please sign in to NOMAD first.', type='negative')
        return
    form = dict(get_form())
    user = current_user() or {}
    # build_archive expects the flat form keys + segments (and converts every
    # value from the unit the user picked into the schema's canonical unit)
    payload = {k: v for k, v in form.items()}
    payload['segments'] = [dict(s) for s in get_segments()]
    # Tell the operator what the requester declared beyond the raw fields -
    # these drive work on their side (crucible ordering, MS setup, scheduling),
    # and the operator only sees the NOMAD entry, not this form.
    notes = []
    if form.get('metallic'):
        notes.append('WARNING: metallic sample - request only, alumina crucible, '
                      'confirm with the requester')
    if form.get('ms_coupling'):
        notes.append('WARNING: MS coupling requested - manual workflow, '
                      'the lab has to prepare the coupling')
    if form.get('rules_ack'):
        notes.append('one sample = one measurement, confirmed')
    hours = estimated_runtime_h()
    if hours is not None and hours > RUNTIME_CONSULT_H:
        notes.append(f'estimated run time {hours:.1f} h')
    if notes:
        existing = (payload.get('comments') or '').strip()
        payload['comments'] = ((existing + ' | ') if existing else '') \
            + 'Request notes: ' + '; '.join(notes)
    archive = nomad_api.build_archive(payload)
    sample = form['sample_name'].strip()
    safe = re.sub(r'[^A-Za-z0-9._-]+', '_', sample)[:60] or 'TGA'
    file_name = f'{safe}_{uuid.uuid4().hex[:8]}.archive.json'
    # Human readable upload name so the request is easy to find in the GUI
    # (without it NOMAD names the upload after the .archive.json file).
    display_name = f'TGA Request: {sample}'
    if user.get('name'):
        display_name += f' ({user["name"]})'
    btn_submit.disable()
    ui.notify('Creating measurement request…', type='info')
    try:
        res = await run.io_bound(create_request, tok, archive, file_name,
                                 display_name, safe)
        if res['error']:
            if res['status'] in (401, 403):
                # not a form problem - the session is gone; explain it and
                # offer the way back instead of dumping the API error
                show_session_expired(str(res['error']))
                return
            ui.notify(f'Failed to create request (HTTP {res["status"]}): {res["error"]}',
                      type='negative')
            return
        uid = res['uid']
        if uid:
            # Operator und Auftraggeber erfahren vom Antrag. Bewusst nach dem
            # Upload (die Links in der Mail muessen funktionieren) und bewusst
            # ohne den Antrag zu gefaehrden, falls das Einreihen scheitert.
            try:
                for _report in ui_notify.notify_new_request(
                        uid, archive, user, consultation_reasons()):
                    if _report.get('status') not in ('sent', 'queued'):
                        ui.notify(f"Notification {_report.get('event')}: "
                                  f"{_report.get('status')}", type='warning')
            except Exception as _notify_error:
                ui.notify(f'Notification failed: {_notify_error}', type='warning')
        if res['group_status'] not in (200, 201) and OPERATOR_GROUP:
            ui.notify(f'Operator group not added ({res["group_status"]})', type='warning')
        result_box.clear()
        with result_box:
            if uid:
                status = nomad_api.upload_state(tok, uid)
                ps = status.get('process_status', '')
                with ui.element('div').classes('tga-success'):
                    ui.icon('check_circle', color='#10b981').classes('text-4xl')
                    ui.label('Measurement request created!').classes('tga-success-title')
                    ui.label(f'Sample: {sample}').classes('text-sm')
                    # The requester writes this code on the sample they send
                    # in; the operator sees the same code on the board card.
                    with ui.element('div').classes('tga-sampleid'):
                        ui.label('Sample ID - write this on the sample you send in') \
                            .classes('tga-sampleid-hint')
                        ui.label(uid[:SAMPLE_ID_LEN]).classes('tga-sampleid-code')
                    ui.label(f'Upload ID: {uid}').classes('tga-mono')
                    if ps:
                        ui.label(f'Status: {ps}').classes('text-sm')
                    # The requester gets the code and the drop-off address in
                    # the same place - that is the moment they need both.
                    with ui.element('div').classes('tga-dropoff-box'):
                        ui.label('Bring the sample to the lab - after agreeing the '
                                 'drop-off with Pedro or Luca by email:') \
                            .classes('tga-dropoff-lead')
                        ui.label('\n'.join(LAB_ADDRESS)).classes('tga-dropoff-addr')
                    if get_form().get('requester_email'):
                        ui.label(f'Contact address for this request: '
                                 f'{get_form()["requester_email"]}').classes('tga-hint')
                    # Wer bei Fragen zustaendig ist, gehoert an dieselbe Stelle
                    # wie der Sample-Code: dort schaut der Antragsteller hin.
                    with ui.row().classes('items-center gap-2 tga-hint'):
                        ui.label('Questions about this measurement:')
                        ui.link('Pedro Braun', f'mailto:{PEDRO}').classes('tga-consult-link')
                        ui.label('or')
                        ui.link('Luca Reichert', f'mailto:{LUCA}').classes('tga-consult-link')
                    ui.button(
                        'Open this upload in NOMAD',
                        on_click=lambda: ui.navigate.to(
                            f'{GUI_BASE}/user/uploads/upload/id/{uid}', new_tab=True)) \
                        .props('flat dense no-caps').classes('tga-nomad-link')
                    ui.label('The operator will see this request in the TGA app. '
                             'The result files and the plots are added to this same '
                             'upload after the run, so everything stays in one place '
                             'and remains visible to you.').classes('text-grey-5 text-sm')
            else:
                ui.label('Request submitted. The operator app will pick it up shortly.') \
                    .classes('text-grey-5')
        if uid:
            ui.notify('Measurement request created ✓', type='positive', timeout=6000)
    except Exception as e:
        ui.notify(f'Error: {e}', type='negative')
    finally:
        btn_submit.enable()


# ── Global UI refs ───────────────────────────────────────────────────────────
btn_submit = None
result_box = None


# ── Templates: the gallery above the form and the save dialog ───────────────

def template_user_id(user: dict | None) -> str:
    """Stable key for one requester's template list.

    The NOMAD user id wins (it is what the entry, the operator app and the mail
    use); the login token carries it as ``sub`` (Keycloak) or ``user`` (NOMAD's
    own token). A name is only a last resort - it is not unique.
    """
    user = user or {}
    return str(user.get('sub') or user.get('user') or user.get('email')
               or user.get('username') or '').strip()


def template_apply(tpl: dict, refresh_ui=None):
    """Load a template into the session and redraw the dependent widgets."""
    form, segments = templates_mod.apply_template(tpl, get_form(), get_segments())
    get_form().clear()
    get_form().update(form)
    st()['segments'] = segments
    user = current_user() or {}
    uid = template_user_id(user)
    if uid and tpl.get('id'):
        try:
            templates_mod.mark_used(uid, tpl['id'])
        except Exception:
            pass          # counting is a nicety, never a reason to fail the apply
    update_method_suggestion()
    update_runtime_label()
    update_consult_box()
    update_metal_warning()
    update_ms_warning()
    update_reuse_warning()
    # Notify BEFORE the gallery redraws: redraw() deletes the chip whose click
    # handler is running, and every UI call after that raises "The parent
    # element this slot belongs to has been deleted" - the template then applies
    # silently and the requester never sees why the form changed.
    ui.notify(f'Template "{tpl.get("name", "")}" applied', type='positive')
    if refresh_ui:
        refresh_ui()


def template_save_dialog(segments_now, default_name='', refresh_ui=None):
    """Dialog: store the current form as a named template."""
    user = current_user() or {}
    uid = template_user_id(user)
    if not uid:
        ui.notify('Sign in again to save a template.', type='warning')
        return
    with ui.dialog() as dialog, ui.card().classes('w-[26rem] gap-3'):
        ui.label('Save as template').classes('tga-section-title')
        ui.label('Sample name, your email and the confirmations are not part of a '
                 'template - they belong to the request you are filling in now.'
                 ).classes('tga-hint')
        name_in = ui.input('Template name', value=default_name).props('outlined dense') \
            .classes('w-full')
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('Cancel', on_click=dialog.close).props('flat')

            def do_save():
                try:
                    templates_mod.save_template(uid, name_in.value or '',
                                                get_form(), segments_now)
                except ValueError as e:
                    ui.notify(str(e), type='warning')
                    return
                ui.notify(f'Template "{name_in.value.strip()}" saved',
                          type='positive')
                dialog.close()
                # The gallery is a sibling element, not a child of this dialog:
                # without the redraw the new template exists on disk but not on
                # screen until the page is reloaded.
                if refresh_ui:
                    refresh_ui()

            ui.button('Save', icon='save', on_click=do_save).props('unelevated')
    dialog.open()


def template_import_nomad(uid: str, token: str, refresh_ui=None):
    """Offer the requester's own past requests as templates.

    Reads the entries the account can already see (no extra permission), turns
    each TgaMeasurement into a template and stores the chosen one. This is the
    "from NOMAD import" half of DIT-196: the form and NOMAD do not share a file
    format, but they do share the entry.
    """
    rows = []
    try:
        rows = nomad_api.list_my_tga_entries(token) or []
    except Exception as e:
        ui.notify(f'Could not read past requests: {e}', type='negative')
        return
    if not rows:
        ui.notify('No past TGA requests found for this account.', type='info')
        return
    with ui.dialog() as dialog, ui.card().classes('w-[34rem] gap-3'):
        ui.label('Import a past request as template').classes('tga-section-title')
        ui.label('Pick one of your earlier requests. Sample name and email are '
                 'not copied - only the procedure and the settings.'
                 ).classes('tga-hint')
        picked = {'value': None}
        with ui.column().classes('w-full gap-1 max-h-72 overflow-auto'):
            for row in rows[:40]:
                with ui.row().classes('w-full items-center gap-2 tga-tpl-row'):
                    ui.label(str(row.get('label') or row.get('sample') or '-')[:70]) \
                        .classes('flex-1 text-sm truncate')
                    ui.button('Use', icon='download',
                              on_click=lambda r=row: picked.update(value=r)) \
                        .props('flat dense no-caps').classes('text-xs')
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('Cancel', on_click=dialog.close).props('flat')

            def do_import():
                row = picked['value']
                if not row:
                    ui.notify('Pick a request first.', type='warning')
                    return
                tpl = templates_mod.from_nomad_entry(row.get('entry') or {})
                if not tpl:
                    ui.notify('That request carries nothing to import.',
                              type='warning')
                    return
                try:
                    templates_mod.save_template(uid, tpl['name'], tpl['form'],
                                                tpl['segments'], source='nomad')
                except ValueError as e:
                    ui.notify(str(e), type='warning')
                    return
                ui.notify(f'Imported "{tpl["name"]}"', type='positive')
                dialog.close()
                if refresh_ui:
                    refresh_ui()

            ui.button('Import', icon='file_download', on_click=do_import) \
                .props('unelevated')
    dialog.open()


def build_template_gallery(user: dict | None, render_form=None):
    """One row above the form: apply a saved template, save, import, delete.

    "Often used" is not a second list: a template moves to the front as soon as
    it was applied twice, which is what the low-priority wish in DIT-233 asked
    for without adding an extra grouping the requester has to understand.
    """
    uid = template_user_id(user)
    with ui.element('div').classes('tga-panel tga-tpl-panel'):
        with ui.row().classes('items-center gap-2 w-full'):
            ui.icon('bookmarks', color=ACCENT).classes('tga-section-icon')
            with ui.column().classes('gap-0 flex-1'):
                ui.label('Templates').classes('tga-section-title')
                ui.label('Reuse a saved procedure, or keep the one you just typed '
                         'for next time.').classes('tga-section-sub')
        box = ui.row().classes('w-full gap-2 flex-wrap mt-2 items-center')

        def redraw():
            box.clear()
            with box:
                entries = []
                if uid:
                    try:
                        entries = templates_mod.list_templates(uid)
                    except Exception:
                        entries = []
                if not entries:
                    ui.label('No saved templates yet.').classes('tga-hint')
                for tpl in entries:
                    often = int(tpl.get('used') or 0) >= 2
                    with ui.row().classes('items-center gap-1 tga-tpl-chip'):
                        label = tpl.get('name', '?')
                        btn = ui.button(label, icon='star' if often else 'bookmark',
                                        on_click=lambda t=tpl: (template_apply(t, redraw),
                                                                render_form and render_form()))
                        btn.props('outline dense no-caps').classes('tga-tpl-apply')
                        if often:
                            btn.tooltip('Often used')
                        ui.button('', icon='delete_outline',
                                  on_click=lambda t=tpl: (
                                      templates_mod.delete_template(uid, t['id']),
                                      redraw())) \
                            .props('flat dense round size=sm color=grey-6') \
                            .tooltip('Delete this template')
                with ui.row().classes('items-center gap-1'):
                    ui.button('Save current as template', icon='add',
                              on_click=lambda: template_save_dialog(
                                  [dict(s) for s in get_segments()],
                                  get_form().get('sample_name') or 'New template',
                                  refresh_ui=redraw)) \
                        .props('flat dense no-caps').classes('tga-tpl-save')
                    ui.button('From my NOMAD requests', icon='cloud_download',
                              on_click=lambda: template_import_nomad(
                                  uid, auth_token(), redraw)) \
                        .props('flat dense no-caps').classes('tga-tpl-import')
        redraw()


# ── Instruction photos (DIT-285) ────────────────────────────────────────────

def _instruction_photo_src(photo: dict) -> str:
    """Inline the stored photo so the page needs no extra file route."""
    try:
        data = instructions_mod.read_photo_file(photo)
    except Exception:
        return ''
    if not data:
        return ''
    encoded = base64.b64encode(data).decode('ascii')
    return f'data:{instructions_mod.mime_for(photo)};base64,{encoded}'


def build_instruction_photos(user: dict | None):
    """The lab's instruction photos, with edit controls for administrators.

    Requesters only see the photos and their captions. The upload, caption and
    delete controls use the same permission check as the admin page
    (``instructions.can_edit`` -> ``settings.is_admin``). A fresh install has
    neither photos nor an index; then the panel is hidden for requesters and
    shows the empty upload state for administrators.
    """
    editing = instructions_mod.can_edit(user)
    try:
        any_photos = any(instructions_mod.list_photos(item['id'])
                         for item in instructions_mod.INSTRUCTIONS)
    except Exception:
        any_photos = False
    if not editing and not any_photos:
        return

    with ui.element('div').classes('tga-panel'):
        with ui.row().classes('items-start gap-3 w-full'):
            ui.icon('photo_library', color=ACCENT).classes('tga-section-icon')
            with ui.column().classes('gap-0 flex-1'):
                ui.label('Lab instructions').classes('tga-section-title')
                ui.label('Photos the lab attached to its instructions: sample '
                         'preparation, crucible handling and pan placement.')\
                    .classes('tga-section-sub')

        for item in instructions_mod.INSTRUCTIONS:
            iid, title = item['id'], item['title']
            photos = instructions_mod.list_photos(iid)
            if not editing and not photos:
                continue
            with ui.column().classes('tga-instruction-block w-full'):
                ui.label(title).classes('tga-instruction-title')
                box = ui.column().classes('tga-instruction-photos w-full')

                def draw(instruction_id=iid, photo_box=box, heading=title):
                    photo_box.clear()
                    current = instructions_mod.list_photos(instruction_id)
                    with photo_box:
                        if not current:
                            ui.label('No photos attached yet.').classes('tga-hint')
                        for photo in current:
                            src = _instruction_photo_src(photo)
                            caption = (photo.get('caption') or '').strip()
                            alt = caption or heading

                            def move(photo_id, delta):
                                ids = [p['id'] for p in
                                       instructions_mod.list_photos(instruction_id)]
                                try:
                                    at = ids.index(photo_id)
                                except ValueError:
                                    return
                                new_at = at + delta
                                if 0 <= new_at < len(ids):
                                    ids[at], ids[new_at] = ids[new_at], ids[at]
                                    instructions_mod.reorder_photos(instruction_id, ids)
                                    draw()

                            def remove(photo_id):
                                instructions_mod.delete_photo(instruction_id, photo_id)
                                draw()

                            with ui.element('div').classes('tga-instruction-card'):
                                if src:
                                    # A real <img> with the caption as alt text.
                                    # A broken file is marked but never stops the
                                    # rest of the form from rendering.
                                    ui.html(
                                        '<img class="tga-instruction-thumb" '
                                        f'src="{src}" '
                                        f'alt="{html.escape(alt, quote=True)}" '
                                        'loading="lazy" '
                                        'onerror="this.classList.add('
                                        "'tga-photo-broken');"
                                        "this.alt='Photo could not be loaded';\">")
                                else:
                                    with ui.column().classes('tga-instruction-thumb '
                                                             'tga-photo-broken'):
                                        ui.icon('broken_image').classes('text-3xl')
                                with ui.column().classes('tga-instruction-meta'):
                                    if editing:
                                        ui.input('Caption', value=caption,
                                                 on_change=lambda e, p=photo:
                                                 instructions_mod.update_photo(
                                                     instruction_id, p['id'],
                                                     caption=e.value)) \
                                            .props('outlined dense').classes('w-full')
                                    elif caption:
                                        ui.label(caption).classes(
                                            'tga-instruction-caption')
                                    if editing:
                                        with ui.row().classes('items-center gap-1'):
                                            ui.button('', icon='arrow_back',
                                                      on_click=lambda p=photo:
                                                      move(p['id'], -1)) \
                                                .props('flat dense round size=sm '
                                                       'color=grey-6') \
                                                .tooltip('Move photo left')
                                            ui.button('', icon='arrow_forward',
                                                      on_click=lambda p=photo:
                                                      move(p['id'], 1)) \
                                                .props('flat dense round size=sm '
                                                       'color=grey-6') \
                                                .tooltip('Move photo right')
                                            ui.button('', icon='delete_outline',
                                                      on_click=lambda p=photo:
                                                      remove(p['id'])) \
                                                .props('flat dense round size=sm '
                                                       'color=grey-6') \
                                                .tooltip('Delete this photo')

                draw()

                if editing:
                    with ui.column().classes('tga-instruction-upload w-full'):
                        caption_input = ui.input('Caption for the new photo') \
                            .props('outlined dense').classes('w-full')

                        async def upload(event, instruction_id=iid,
                                         cap=caption_input, redraw=draw):
                            try:
                                data = await event.file.read()
                                instructions_mod.save_photo(
                                    instruction_id, data,
                                    filename=getattr(event.file, 'name', ''),
                                    caption=cap.value or '')
                            except ValueError as exc:
                                ui.notify(str(exc), type='negative')
                            except Exception as exc:
                                ui.notify(f'Photo could not be saved: {exc}',
                                          type='negative')
                            else:
                                try:
                                    cap.value = ''
                                except Exception:
                                    pass
                                ui.notify('Photo added', type='positive')
                                redraw()

                        ui.upload(
                            label='Add photo (PNG, JPG or WebP, max 5 MB)',
                            on_upload=upload, auto_upload=True,
                            max_file_size=instructions_mod.MAX_PHOTO_BYTES) \
                            .props('accept=image/png,image/jpeg,image/webp') \
                            .classes('w-full')


# ── Dark mode (element created per page build; never cache across clients) ──


# ── Page ─────────────────────────────────────────────────────────────────────
# ── Seiten rund um Benachrichtigungen und ELN ────────────────────────────────
# Antraege (mit Ergebnissen), das eigene eLabFTW-Ziel und die Konfiguration
# liegen in ui_notify und teilen Login, Token und Styling mit diesem Formular.
ui_notify.register(
    get_user=current_user,
    identified=ui_notify._identified,
    get_token=auth_token,
    # Dieselben Helfer, die das Formular beim Absenden benutzt: das Token frisch
    # aus dem Browser lesen und eine abgelaufene Sitzung gleich erklaeren.
    fresh_token=fresh_token,
    show_session_expired=show_session_expired,
    auth_poll_js=AUTH_POLL_JS,
    accent=ACCENT,
    css=CSS,
    title=TITLE,
    open_login_js=OPEN_LOGIN_JS,
    nomad_api=nomad_api,
    state=st,
    navigate=lambda target: ui.navigate.to(target),
)


@ui.page('/')
def index(request: Request):
    ui.add_head_html(CSS)
    unit_refs.clear()  # widget refs are per page build
    rules_refs.clear()
    global method_input
    method_input = None
    cookie = request.cookies.get('Authorization', '')
    if cookie:
        st()['auth'] = cookie
    else:
        st().pop('auth', None)
    user = current_user()

    ui.colors(primary=ACCENT)

    # Gemeinsamer Kopf (ui_notify.header): gleiche Eintraege, gleiche Position
    # von Dunkelmodus und Name auf jeder Seite.
    ui_notify.header("New request", user)

    # ── Not signed in ──
    if not user:
        with ui.column().classes('tga-login-wrap items-center'):
            with ui.element('div').classes('tga-login-card'):
                ui.icon('lock', color=ACCENT).classes('text-5xl')
                ui.label('Signed in to NOMAD required').classes('tga-login-title')
                ui.label('This form uses your NOMAD account. Sign-in opens in a '
                         'separate window and closes automatically once you are '
                         'signed in, returning you to this page.').classes('tga-login-sub')
                ui.button('Sign in to NOMAD', icon='login')                     .on('click', js_handler=OPEN_LOGIN_JS)                     .props('unelevated size=lg').classes('tga-cta')
        ui.run_javascript(AUTH_POLL_JS)
        return

    # ── Form ──
    with ui.column().classes('w-full tga-page'):
        with ui.column().classes('w-full tga-hero'):
            ui.label(f'New measurement request').classes('tga-hero-title')
            ui.label('Describe the sample and the temperature program. Submitting creates '
                     'a NOMAD entry that the TGA operator will run on the instrument.') \
                .classes('tga-hero-sub')


        # Templates sit above the sample section: reusing a procedure is the
        # first thing a returning requester wants (DIT-196).
        build_template_gallery(user, render_form=rebuild_segments)

        # 1. Sample
        with ui.element('div').classes('tga-panel'):
            with ui.row().classes('items-start gap-3 w-full'):
                ui.icon('science', color=ACCENT).classes('tga-section-icon')
                with ui.column().classes('gap-0'):
                    ui.label('1 · Sample').classes('tga-section-title')
                    ui.label('Name the sample and check it against the sample '
                             'requirements.').classes('tga-section-sub')
            # The lab's sample rules. Only what the software cannot check is
            # written out here - the mass limit is enforced by the field, and
            # what the requester has to confirm is one statement below.
            with ui.element('div').classes('tga-rules'):
                ui.label('Sample requirements').classes('tga-rules-title')
                for what, text in (
                    ('Size', f'max {PAN_MAX_MM} x {PAN_MAX_MM} mm - it has to fit the pan'),
                    ('Form', 'pieces or powder'),
                    ('Mass', f'we weigh it: aim for {MASS_OPT_MG:.0f} mg, at most '
                             f'{MASS_MAX_MG:.0f} mg - no need to weigh it yourself'),
                    ('Liquid', 'only if not volatile'),
                    ('Metal', 'alumina crucible only'),
                    ('Acids/bases', 'cannot be measured'),
                    ('Waiting', 'samples run in sequence, so yours may sit on the pan for '
                                'more than a day at room conditions'),
                    ('One sample, one measurement', 'want to test the same material under '
                                                     'several conditions? Hand in ONE sample '
                                                     'per condition instead of one large '
                                                     'sample with several measurements'),
                ):
                    with ui.row().classes('tga-rules-row'):
                        ui.label(what).classes('tga-rules-what')
                        ui.label(text).classes('tga-rules-text')
            with ui.row().classes('w-full gap-4 mt-1'):
                with ui.column().classes('gap-1 flex-1'):
                    name_lbl = ui.label('Sample name *').classes('tga-label')

                    def _on_name(value):
                        on_sample_name_change(value)
                        show_field_error('sample_name', '')

                    name_in = ui.input(value=get_form()['sample_name'],
                                       on_change=lambda e: _on_name(e.value)) \
                        .props('outlined dense autocomplete=off autocorrect=off '
                               'spellcheck=false aria-describedby=tga-name-hint') \
                        .classes('w-full')
                    # Associate the visible heading with the control (label for=id).
                    name_lbl.props(f'for={name_in.html_id}')
                    # show_field_error() needs the control, not only its error
                    # slot, or the sample name never gets aria-invalid.
                    unit_refs['sample_name'] = name_in
                    unit_refs['sample_name_error'] = ui.label('').classes(
                        'tga-field-error').props('id=tga-name-error')
                    unit_refs['name_hint'] = ui.label(
                        'This name becomes the entry title in NOMAD and the file '
                        'name in TRIOS - make it recognisable later.').classes(
                        'tga-hint').props('id=tga-name-hint')
            # Kein Massenfeld und keine Tiegelauswahl mehr: der Operator wiegt
            # die Probe, das Geraet protokolliert die Masse, und der Tiegel
            # folgt aus der Probe (Platinum, bei metallic Alumina).

            # Everything the software cannot check is stated once. If the sample
            # does not fulfil the requirements, the way to go is the consultation
            # above the submit button, not a submission.
            with ui.column().classes('gap-1 w-full mt-3'):
                # Pflichtfeld: der Text steht mit Sternchen, die Checkbox wird bei
                # fehlendem Haken sichtbar als Fehler markiert (siehe submit()).
                rules_refs['ack'] = ui.checkbox(
                    'My sample fulfils the requirements above, and one sample = one '
                    'measurement (I hand in one sample per condition). *',
                    value=get_form()['rules_ack'],
                    on_change=lambda e: (get_form().update(rules_ack=bool(e.value)),
                                         mark_ack_error(False))).props('dense')
                ui.label('Required. Without this confirmation the request cannot be sent.') \
                    .classes('tga-hint')
                ui.label('If it does not, or you are unsure, clarify it with the lab by '
                         'email first - the form asks for that above the submit button.')\
                    .classes('tga-hint')
                # Pflichtfeld: heating can change or consume the sample, so the
                # requester has to confirm that knowingly. Same field-error path
                # as the text inputs (inline message, aria-invalid, live region).
                unit_refs['destructive_ack'] = ui.checkbox(
                    'I confirm this measurement can be destructive to my sample. *',
                    value=get_form()['destructive_ack'],
                    on_change=lambda e: on_destructive_change(e.value)) \
                    .props('dense aria-describedby=tga-destructive-hint')
                ui.label('Required. A TGA run heats the sample, which can change or '
                         'destroy it.').classes('tga-hint').props('id=tga-destructive-hint')
                unit_refs['destructive_ack_error'] = ui.label('').classes(
                    'tga-field-error').props('id=tga-destructive_ack-error')
                # Optional and independent of the confirmation above.
                ui.checkbox('I want to use the sample afterwards.',
                            value=get_form()['sample_reusable'],
                            on_change=lambda e: on_sample_reuse_change(e.value)) \
                    .props('dense')
                rules_refs['reuse_warn'] = ui.column().classes('w-full')
                ui.checkbox('Metallic sample (only on request - the lab confirms it '
                            'first).',
                            value=get_form()['metallic'],
                            on_change=lambda e: on_metallic_change(e.value))
                rules_refs['metal_warn'] = ui.column().classes('w-full')

        # Photos for the lab's own instructions (sample prep, crucible, pan).
        # Operators edit them; a requester only sees them.
        build_instruction_photos(user)

        # 2. Atmosphere
        with ui.element('div').classes('tga-panel'):
            with ui.row().classes('items-start gap-3 w-full'):
                ui.icon('air', color=ACCENT).classes('tga-section-icon')
                with ui.column().classes('gap-0'):
                    ui.label('2 · Atmosphere & gases').classes('tga-section-title')
                    ui.label('The atmosphere is set by the lab, together with the purge '
                             'gas flows. There is nothing to choose here.').classes('tga-section-sub')
                    ui.label(f'Standard: nitrogen, {LAB_SAMPLE_FLOW:g} {LAB_FLOW_UNIT} sample '
                             f'and 200 {LAB_FLOW_UNIT} balance gas. Air runs '
                             f'{LAB_BALANCE_FLOW:g} / {LAB_BALANCE_FLOW:g} '
                             f'{LAB_FLOW_UNIT}; 40 {LAB_FLOW_UNIT} is the reserve purge '
                             'flow. Any other atmosphere or flow needs a consultation '
                             f'with {CONTACTS} first.').classes('tga-hint')

            # MS coupling belongs to the gas path: it analyses the purge gas
            # leaving the instrument. It is possible, but only on request and
            # after a consultation - which the block above the submit button
            # collects.
            with ui.column().classes('gap-1 w-full mt-2'):
                ui.checkbox('Mass-spectrometer coupling (on request only).',
                            value=get_form()['ms_coupling'],
                            on_change=lambda e: on_coupling_change(e.value)).props('dense')
                rules_refs['ms_warn'] = ui.column().classes('w-full')

        # 3. Temperature program
        with ui.element('div').classes('tga-panel'):
            with ui.row().classes('items-start gap-3 w-full'):
                ui.icon('show_chart', color=ACCENT).classes('tga-section-icon')
                with ui.column().classes('gap-0 flex-1'):
                    ui.label('3 · Temperature program').classes('tga-section-title')
                    ui.label('Segments run in the order shown. Add as many as you need: ramps '
                             'and holds; the gas flow steps are set by the lab. Pick the '
                             'unit for the temperature and the hold time.').classes('tga-section-sub')
                    ui.label('A run longer than 1 day needs a consultation first '
                             '(the estimate below the segments shows where you are).') \
                        .classes('tga-hint')
            with ui.row().classes('w-full gap-3 items-end mt-2'):
                with ui.column().classes('gap-1 w-32'):
                    ui.label('Temperature').classes('tga-label')
                    ui.select(UNIT_TEMP, value=get_form()['temp_unit'],
                              on_change=lambda e: change_unit(
                                  'temp', e.value, seg_keys=['end_temp'])) \
                        .props('outlined dense').classes('w-full')
                with ui.column().classes('gap-1 w-32'):
                    ui.label('Hold time').classes('tga-label')
                    ui.select(UNIT_TIME, value=get_form()['time_unit'],
                              on_change=lambda e: change_unit(
                                  'time', e.value, seg_keys=['duration_min'])) \
                        .props('outlined dense').classes('w-full')
            global seg_container
            seg_container = ui.column().classes('w-full gap-3 mt-1')
            rebuild_segments()
            ui.button('+ Add segment', icon='add', on_click=add_segment) \
                .props('outline dense').classes('self-start tga-addseg')
            # the >1 day rule depends on the program, so show the estimate
            rules_refs['runtime'] = ui.label('').classes('tga-hint')

        # 4. Method & contact
        with ui.element('div').classes('tga-panel'):
            with ui.row().classes('items-start gap-3 w-full'):
                ui.icon('edit_note', color=ACCENT).classes('tga-section-icon')
                with ui.column().classes('gap-0 flex-1'):
                    ui.label('4 · Method & contact').classes('tga-section-title')
                    ui.label('Anything the operator should know, and where the result '
                             'should go.').classes('tga-section-sub')
            # Prefilled from the NOMAD session (the email is in the login token,
            # NOMAD reads it the same way) and stored with the request, because
            # NOMAD's own user record does not carry an address here - without
            # this the requester cannot be reached when the measurement is done.
            with ui.column().classes('gap-1 w-full mt-1'):
                # A real <label for=...> instead of a styled <div>: the inputs
                # carried a visible heading nobody could click, and a screen
                # reader announced the field as unlabelled. `for` + `id` also
                # lets a click/focus on the label reach the input.
                email_lbl = ui.label('Your email *').classes('tga-label')

                def _on_email(value, _=None):
                    # Clearing the message on input is what the guidance asks
                    # for: announce on submit/blur, remove as soon as the field
                    # is being corrected - no error shouting while typing.
                    get_form().update(requester_email=(value or '').strip())
                    show_field_error('requester_email', '')

                unit_refs['requester_email'] = ui.input(
                    value=get_form()['requester_email'],
                    on_change=lambda e: _on_email(e.value)) \
                    .props('outlined dense type=email autocomplete=email '
                           'inputmode=email autocapitalize=none autocorrect=off '
                           'spellcheck=false aria-describedby=tga-email-hint') \
                    .classes('w-full')
                email_lbl.props(f'for={unit_refs["requester_email"].html_id}')
                # Error slot: filled by submit() and announced once through the
                # page's single polite live region. HTML5 `required` on its own
                # would announce "invalid entry" the moment the user tabs in,
                # before they typed anything.
                unit_refs['requester_email_error'] = ui.label('').classes(
                    'tga-field-error').props('id=tga-email-error')
                unit_refs['email_hint'] = ui.label(
                    'Taken from your NOMAD login - change it if the result should '
                    'go somewhere else.').classes('tga-hint').props('id=tga-email-hint')
                # Optional und bewusst nicht vorab angehakt: eine Zustimmung muss
                # man geben, nicht wegnehmen.
                ui.checkbox('Inform me by email when the results are ready',
                            value=bool(get_form().get('notify_requester')),
                            on_change=lambda e: get_form().update(
                                notify_requester=bool(e.value))).props('dense')
                ui.label('Optional. With this tick your address is used to tell you '
                         'when the measurement is done and how to pull it into your '
                         'ELN. Without it nothing is sent to you, and the operators '
                         'still get their notifications as before.'
                         ).classes('tga-hint')
            # Method name is optional and pre-filled from the segments: it is
            # patched into the .tprc and becomes the procedure name in TRIOS.
            with ui.expansion('Method name (optional)', icon='label').classes('tga-adv w-full mt-1'):
                ui.label('Suggested from the temperature program above and written into '
                         'the .tprc file, where it becomes the procedure name in TRIOS. '
                         'Edit it if you prefer a different name.').classes('tga-adv-note')
                method_input = ui.input(value=get_form()['procedure_name'],
                                        on_change=lambda e: get_form().update(
                                            procedure_name=e.value)) \
                    .props('outlined dense').classes('w-full')
            with ui.column().classes('gap-1 w-full mt-2'):
                ui.label('Comments (optional)').classes('tga-label')
                ui.textarea(value=get_form()['comments'],
                            on_change=lambda e: get_form().update(comments=e.value)) \
                    .props('outlined dense autogrow').classes('w-full')
                ui.label('One sample = one measurement. If you want the same material '
                         'measured under several conditions, hand in one sample per '
                         'condition. *').classes('tga-hint')

        # Consultation gate - stays empty unless this request needs one
        # (metallic sample, MS coupling, run above a day). validate() requires
        # its checkbox in exactly those cases.
        rules_refs['consult'] = ui.column().classes('w-full')

        # One live region for the whole error list (filled by announce_errors).
        rules_refs['error_summary'] = ui.column().classes('w-full')

        # Submit
        with ui.row().classes('w-full items-center gap-4 py-4'):
            global btn_submit
            btn_submit = ui.button('Create measurement request', icon='send',
                                   on_click=submit).props('unelevated size=lg').classes('tga-cta')
        global result_box
        result_box = ui.column().classes('w-full items-center gap-2')

        # initial state of the live rule hints
        update_runtime_label()
        update_metal_warning()
        update_ms_warning()
        update_reuse_warning()
        update_consult_box()
        # the email sits in the login token; read it once the page exists
        ui.timer(0.6, prefill_session_fields, once=True)


ui.run(host='0.0.0.0', port=int(os.environ.get('PORT', '8090')),
       title=TITLE, storage_secret=os.environ.get('STORAGE_SECRET', uuid.uuid4().hex),
       reload=False, show=False, language='en')
