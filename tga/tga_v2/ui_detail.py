"""Detail panel: metadata, temperature segments, files (download), NOMAD link."""
from pathlib import Path

from nicegui import run, ui

from backend import Backend, STATUS_LABELS, STATUSES, i18n, segment_kind
from ui_common import _, sample_id

on_status_changed = None
on_close_detail = None  # fn() — collapse the detail panel (set by main.py)


def build_detail(backend: Backend, container: ui.column, uid: str | None):
    """Render the detail panel for one upload (or empty state)."""
    container.clear()
    with container:
        if not uid:
            ui.label(_('no_selection'))\
                .classes('text-grey-6 tga-sub p-4')
            return
        r = next((x for x in backend.uploads if x['upload_id'] == uid), None)
        if not r:
            ui.label(_('not_found')).classes('text-grey-6 tga-sub p-4')
            return

        status = backend.display_status(uid, r['has_result'])
        with ui.column().classes('gap-3 p-4 w-full'):
            # Header: name + status select + NOMAD link + close (collapse panel)
            with ui.row().classes('items-center gap-2 w-full'):
                ui.label(r['sample'] or r['name']).classes(
                    'text-lg font-bold flex-1 tga-title')
                ui.select({s: i18n(backend.config, s) for s in STATUSES},
                          value=status, label=_('status')).classes('w-40') \
                    .on_value_change(lambda e: change_status(backend, uid, e.value))
                ui.button('', on_click=lambda: close_detail()) \
                    .props('icon=close flat round dense text-grey-6') \
                    .tooltip(_('close_detail'))
            with ui.row().classes('items-center gap-2 w-full'):
                nomad_url = nomad_entry_url(backend, uid)
                if nomad_url:
                    ui.link(_('open_nomad'), target=nomad_url,
                            new_tab=True).classes('text-sm')
                else:
                    ui.label(_('nomad_na')).classes('text-xs text-grey-5 tga-sub')
                slot = backend.slot_for(uid)
                if slot:
                    ui.badge(f'Slot {slot}').props('color=deep-purple outline')

            # Metadata
            ui.label(_('metadata')).classes('font-bold text-sm tga-title')
            request_flags(r)
            meta_rows(backend, r)

            # Temperature segments
            segs = r.get('segments') or []
            ui.label(f'{_("segments")} ({len(segs)})').classes('font-bold text-sm tga-title')
            if segs:
                ui.table(
                    rows=[
                        {'n': i + 1,
                         'type': segment_kind(s),
                         'end': str(s.get('end_temp', '')),
                         # Flow steps have a flow rate instead of a heating rate.
                         'rate': str(s.get('rate', s.get('flow_rate', ''))),
                         'dur': str(s.get('duration_min', ''))}
                        for i, s in enumerate(segs) if isinstance(s, dict)
                    ],
                    columns=[
                        {'name': 'n', 'label': '#', 'field': 'n', 'align': 'left'},
                        {'name': 'type', 'label': 'Typ', 'field': 'type', 'align': 'left'},
                        {'name': 'end', 'label': 'End-Temp', 'field': 'end', 'align': 'left'},
                        {'name': 'rate', 'label': 'Rate', 'field': 'rate', 'align': 'left'},
                        {'name': 'dur', 'label': 'Dauer', 'field': 'dur', 'align': 'left'},
                    ],
                    row_key='n',
                ).props('dense flat bordered')
            else:
                ui.label(_('no_segments')).classes('text-xs text-grey-6 tga-sub')

            # Files
            ui.label(_('files')).classes('font-bold text-sm tga-title')
            for fname in r.get('files') or []:
                file_row(backend, uid, fname)

            # Purge gas for this sample (default from Settings, overridable here)
            gas_section(backend, uid)

            # Comments: what the requester wrote (read-only) and what the
            # operator writes here (stored locally, mirrored into the results
            # folder and pushed into the NOMAD entry).
            comments_section(backend, uid, r)


def comments_section(backend: Backend, uid: str, r: dict):
    """Requester note (read-only) + operator comment box."""
    ui.label(_('comments_title')).classes('font-bold text-sm tga-title')
    request_note = (r.get('comments') or '').strip()
    if request_note:
        ui.label(_('comments_from_requester')).classes('text-xs text-grey-5 tga-sub')
        ui.label(request_note).classes('text-sm whitespace-pre-wrap tga-title')
    else:
        ui.label(_('comments_none')).classes('text-xs text-grey-6 tga-sub')

    existing = backend.operator_comments(uid) if hasattr(backend, 'operator_comments') else []
    if existing:
        ui.label(_('comments_operator')).classes('text-xs text-grey-5 tga-sub mt-2')
        for entry in existing[-8:]:
            with ui.row().classes('gap-2 w-full items-start'):
                ui.label(str(entry.get('ts', ''))[:16]).classes(
                    'text-xs text-grey-5 tga-code w-32 shrink-0')
                ui.label(str(entry.get('text', ''))).classes(
                    'text-sm whitespace-pre-wrap flex-1 tga-title')

    box = ui.textarea(placeholder=_('comments_placeholder')) \
        .props('outlined dense autogrow').classes('w-full mt-2')
    save_btn = ui.button(_('comments_save')).props('outline dense icon=save')

    def save():
        text = (box.value or '').strip()
        if not text:
            return
        saved, nomad_ok = backend.save_operator_comment(uid, text)
        if not saved:
            ui.notify(_('comments_local_failed'), type='negative')
            return
        box.value = ''
        if nomad_ok:
            ui.notify(_('comments_saved'), type='positive')
        else:
            # The local copy and the file are written; only NOMAD refused.
            ui.notify(_('comments_nomad_failed'), type='warning')
        if on_status_changed:
            on_status_changed()

    save_btn.on_click(save)


def nomad_entry_url(backend: Backend, uid: str) -> str | None:
    """The NOMAD GUI URL for this upload's first TGA entry.

    Format (verified): {base}/gui/user/uploads/upload/id/{upload_id}/entry/id/{entry_id}
    """
    base = (backend.config.get('nomad_url', '') or '').rstrip('/')
    if not base:
        return None
    # The refresh() method stores the entry id on the row if available.
    r = next((x for x in backend.uploads if x['upload_id'] == uid), None)
    entry_id = (r or {}).get('entry_id')
    url = f'{base}/gui/user/uploads/upload/id/{uid}'
    if entry_id:
        url += f'/entry/id/{entry_id}'
    return url


def request_flags(r: dict):
    """Warning lines for the two request-only exceptions.

    Plain sentences, not icons only: the operator reads this panel to decide
    what to prepare before starting the run, and "metallic" has a consequence
    (crucible may have to be ordered) that a symbol cannot carry.
    """
    if r.get('metallic'):
        with ui.row().classes('items-start gap-2 w-full tga-warn-metal'):
            ui.icon('warning').classes('text-orange-8 text-base shrink-0')
            ui.label(_('flag_metal_long')).classes('text-xs text-orange-9 flex-1')
    if r.get('ms_coupling'):
        with ui.row().classes('items-start gap-2 w-full tga-warn-ms'):
            ui.icon('science').classes('text-deep-purple-6 text-base shrink-0')
            ui.label(_('flag_ms_long')).classes('text-xs text-deep-purple-9 flex-1')


def gas_section(backend: Backend, uid: str):
    """Purge gas and flows for THIS sample (DIT-191/228).

    The lab sets a default in Settings; a sample can need another atmosphere
    (air instead of nitrogen) or another flow. Until now the value only existed
    in the config with no way to change it per sample, which made the
    per-sample override unreachable for the operator.
    """
    if not hasattr(backend, 'flows_for'):
        return
    ui.label(_('gas_title')).classes('font-bold text-sm tga-title')
    current = backend.flows_for(uid)
    profiles = list((backend.config.get('gas_profiles') or {}).keys()) or ['N2']
    with ui.row().classes('items-center gap-2 w-full'):
        gas_sel = ui.select(profiles, value=current.get('gas'), label=_('gas_label')) \
            .classes('w-32')
        flow_in = ui.number(_('flow_sample'), value=float(current.get('sample') or 0),
                            min=0, max=1000, precision=1, step=10).classes('w-32')
        bal_in = ui.number(_('flow_balance'), value=float(current.get('balance') or 0),
                           min=0, max=1000, precision=1, step=10).classes('w-32')

    def on_gas(e):
        gas = str(e.value or '')
        if not gas:
            return
        backend.set_gas(uid, gas)
        prof = backend.flows_for(uid)
        flow_in.value = float(prof.get('sample') or 0)
        bal_in.value = float(prof.get('balance') or 0)
        if on_status_changed:
            on_status_changed()

    def on_flow(_):
        backend.set_flows(uid, sample=flow_in.value, balance=bal_in.value)

    gas_sel.on_value_change(on_gas)
    flow_in.on_value_change(on_flow)
    bal_in.on_value_change(on_flow)
    ui.label(_('gas_hint')).classes('text-xs text-grey-6 tga-sub')


def meta_rows(backend: Backend, r: dict):
    # The id written on the sample - first row on purpose, in mono so it can
    # be read and typed into TRIOS. Short form of the upload id.
    with ui.row().classes('gap-2 w-full items-center'):
        ui.label(_('sample_id_label')).classes('text-xs text-grey-5 tga-sub w-24')
        ui.label(sample_id(r['upload_id'])).classes('text-sm tga-code flex-1') \
            .tooltip(_('sample_id_tooltip'))
    for label, value in (
        ('Procedure', r['procedure'] or '—'),
        ('Author', r['author']),
        ('Entry-Typ', r['entry_type']),
        ('Upload-ID', r['upload_id']),
    ):
        with ui.row().classes('gap-2 w-full'):
            ui.label(label).classes('text-xs text-grey-5 tga-sub w-24')
            ui.label(str(value)).classes('text-sm truncate flex-1 tga-title')


def file_row(backend: Backend, uid: str, fname: str):
    lower = fname.lower()
    # Result files: .tri/.xlsx OR real TRIOS .json (NOT NOMAD '*.archive.json'
    # mainfiles — those are entry metadata, not measurement results).
    is_result = (lower.endswith(('.tri', '.xlsx'))
                 or (lower.endswith('.json') and not lower.endswith('.archive.json')))
    with ui.row().classes('items-center gap-2 w-full'):
        ui.icon('description').classes('text-grey-6')
        ui.label(fname).classes('text-sm truncate flex-1 tga-title')
        badge = 'positive' if (is_result and row_has_result(backend, uid)) else (
            'positive' if lower.endswith('.tprc') else 'warning')
        ui.badge(_('uploaded') if is_result else _('ready')).props(f'color={badge} outline').classes('text-xs')

        async def download(f=fname):
            # Was `ui.run.io_bound`: ui.run is the function that STARTS the app,
            # so every click failed with "'function' object has no attribute
            # 'io_bound'". The helper is nicegui.run.
            # No ui.download either: the packaged EXE is a pywebview window,
            # which does not save browser downloads. Files go to a folder and
            # the message says which (same rule as the batch, DIT-290).
            try:
                if f.lower().endswith('.tprc'):
                    # The same path as the action bar and auto-download: the
                    # purge flows from Settings go into the file and it gets
                    # the slot name. A raw copy would carry neither.
                    saved = await run.io_bound(backend.download_tprc, uid)
                    folder = backend.config.get('trios_import_dir', '')
                    if saved:
                        names = ', '.join(Path(p).name for p in saved)
                        ui.notify(_('dl_saved_in').format(name=names, folder=folder),
                                  type='positive')
                    else:
                        names = ', '.join(backend.tprc_files_in_folder(uid)) or Path(f).name
                        ui.notify(_('dl_already_in').format(name=names, folder=folder),
                                  type='info')
                else:
                    target = Path(await run.io_bound(backend.save_raw_copy, uid, f))
                    ui.notify(_('dl_saved_in').format(name=target.name, folder=target.parent),
                              type='positive')
            except Exception as e:
                ui.notify(f'{_("download")} {_("dl_failed")} {e}', type='negative')

        ui.button('', on_click=download).props('icon=download flat round dense')


def row_has_result(backend: Backend, uid: str) -> bool:
    r = next((x for x in backend.uploads if x['upload_id'] == uid), None)
    return bool(r and r['has_result'])


def close_detail():
    """Collapse the detail panel (callback wired by main.py)."""
    if on_close_detail:
        on_close_detail()


def change_status(backend: Backend, uid: str, status: str):
    backend.set_status(uid, status)
    ui.notify(f'{_("status_to")}{i18n(backend.config, status)}', type='positive')
    if on_status_changed:
        on_status_changed()
