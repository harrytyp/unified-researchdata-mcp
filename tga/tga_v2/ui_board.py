"""Kanban board: 4 status columns, cards, HTML5 drag & drop."""
from nicegui import ui

from backend import Backend, STATUSES, STATUS_LABELS, external_slot_range
from ui_common import (STATUS_COLORS,
                       selected, toggle_select, column_header, clear_selection,
                       sample_id, _)

# Callbacks set by main.py (avoid circular import)
on_open_detail = None       # fn(upload_id)
on_selection_change = None  # fn() — selection changed (action bar update)
on_status_changed = None    # fn()
on_assign_slots = None      # fn() — hand out the crucible slots (see main.py)
on_download_pan = None      # fn() — one .tseq for everything on the pan
on_redraw = None            # fn() — full rebuild (slot field, keyboard shortcuts)

# Suchtext der Measured-Spalte. Modul-Ebene (nicht im Widget-Zustand), damit
# ein redraw_all() nach Refresh/Kommentar/Statuswechsel den Filter NICHT
# wegwirft - sonst muesste der Operator nach jedem Sync neu suchen.
_measured_filter = ''
# Aktive Spalte: die Spalte, in der zuletzt ausgewaehlt wurde. Ctrl+A markiert
# genau deren sichtbare Karten.
_active_column = None


# ── Reihenfolge / Spalteninhalt ───────────────────────────────

def newest_first(rows):
    """Absteigend nach upload_create_time (neueste oben).

    NUR die Anzeige: die Slot-Vergabe bleibt `by_registration()` (aeltester
    Antrag bekommt die kleinste Nummer), sonst wandern die Tiegel-Nummern.
    """
    return sorted(rows or [],
                  key=lambda r: (str(r.get('upload_create_time') or ''),
                                 str(r.get('upload_id') or '')),
                  reverse=True)


def column_rows(backend: Backend, status: str):
    """Rows of one column in display order."""
    rows = [r for r in backend.uploads
            if backend.display_status(r['upload_id'], r['has_result']) == status]
    if status == 'assigned':
        return rows  # eigene Sortierung nach Slot, siehe build_column_body
    return newest_first(rows)


def measured_limit(backend: Backend) -> int:
    """Wie viele gemessene Einträge die Spalte zeigt (Settings)."""
    try:
        n = int(backend.config.get('measured_last_n', 25))
    except (TypeError, ValueError):
        n = 25
    return max(5, min(200, n))


def measured_rows(backend: Backend):
    """Die letzten N gemessenen Proben, neueste zuerst.

    Erst sortieren, dann abschneiden: die Spalte zeigt die N neuesten, nicht
    die neuesten von N zufaellig gegriffenen Eintraegen.
    """
    rows = newest_first([r for r in backend.uploads
                         if backend.display_status(r['upload_id'], r['has_result'])
                         == 'measured'])
    return rows[:measured_limit(backend)]


def matches_filter(backend: Backend, r: dict, needle: str) -> bool:
    """Suche in Sample-Name, Slot und kurzer Sample-ID (live, case-insensitive)."""
    needle = (needle or '').strip().lower()
    if not needle:
        return True
    slot = backend.slot_for(r['upload_id']) or ''
    hay = ' '.join((str(r.get('sample') or '').lower(),
                    str(r.get('name') or '').lower(),
                    slot.lower(), f'#{slot}'.lower(),
                    sample_id(r['upload_id']).lower(),
                    str(r['upload_id']).lower()))
    return needle in hay


def filter_measured(backend: Backend, rows, needle: str):
    return [r for r in rows if matches_filter(backend, r, needle)]


def visible_uids(backend: Backend, status: str):
    """upload_ids currently SHOWN in one column (filter/search applied).

    Ctrl+A und Bulk-Move wirken auf das, was der Operator sieht - nicht auf
    alles, was die Config kennt.
    """
    if status == 'measured':
        return [r['upload_id'] for r in filter_measured(
            backend, measured_rows(backend), _measured_filter)]
    if status == 'assigned':
        rows = column_rows(backend, 'assigned')
        queued = [r for r in rows if not backend.slot_for(r['upload_id'])]
        slotted = [r for r in rows if backend.slot_for(r['upload_id'])]
        slotted.sort(key=lambda r: int(backend.slot_for(r['upload_id']) or 0))
        return [r['upload_id'] for r in queued + slotted]
    return [r['upload_id'] for r in column_rows(backend, status)]


def active_column(backend: Backend) -> str:
    """Column the keyboard selection applies to (last touched, else first filled)."""
    if _active_column in STATUSES:
        return _active_column
    for status in STATUSES:
        if visible_uids(backend, status):
            return status
    return 'pending'


def select_visible(backend: Backend):
    """Ctrl+A: mark every visible card on the board.

    All columns, not one: the usual job is "move these five samples at once",
    and a selection that silently stops at the column border makes the operator
    repeat the keystroke per column. Measured cards are limited to the last N
    anyway, so the selection never runs away.
    """
    global _active_column
    counted = 0
    for status in STATUSES:
        uids = visible_uids(backend, status)
        if uids:
            _active_column = status
        for uid in uids:
            selected.add(uid)
            counted += 1
    return counted


def pan_count(backend: Backend) -> int:
    """Anzahl der Pan-Positionen aus den Settings (Fallback NUM_SLOTS)."""
    from ui_common import NUM_SLOTS
    try:
        return max(1, min(100, int(backend.config.get('num_pans', NUM_SLOTS))))
    except (TypeError, ValueError):
        return NUM_SLOTS


# ── Board ─────────────────────────────────────────────────────

def build_board(backend: Backend, container: ui.column):
    """Build the full board inside the given container (refreshable body)."""
    container.clear()
    with container:
        # flex-nowrap: all 4 status columns stay in ONE row — nicegui rows
        # default to flex-wrap, which wrapped columns into 2 lines on narrow
        # windows (2+2 layout). NO horizontal scroll: columns scale to the
        # available width (flex-1, min-w-0) so all 4 are always fully visible
        # and the cards inside wrap instead of being cut off (user: "nicht
        # horizontal scrollbar innerhalb der tabs -> lieber skalieren").
        with ui.row().classes('gap-3 p-3 items-stretch flex-nowrap w-full'):
            for status in STATUSES:
                # The WHOLE column is the drop target (not just col_body which
                # is only as tall as its content — empty columns were ~0px).
                with ui.column().classes(
                        'flex-1 min-w-0 rounded-xl bg-gray-100 tga-col '
                        'p-2 min-h-[300px]') as col_outer:
                    build_column_header(backend, status)
                    if status == 'measured':
                        # Search field + counter sit ABOVE the cards and stay
                        # put while typing: only the cards are redrawn, the
                        # whole board is not (otherwise the search field loses
                        # focus on every keystroke).
                        with ui.row().classes('items-center gap-2 w-full px-1'):
                            search_in = ui.input(placeholder=_('measured_search')) \
                                .props('dense outlined clearable icon=search') \
                                .classes('w-full tga-measured-search')
                        info_label = ui.label('').classes(
                            'text-xs text-grey-6 tga-sub px-1 tga-measured-info')
                    with ui.scroll_area().classes('h-[calc(100vh-260px)] w-full'):
                        with ui.column().classes('gap-2 w-full') as col_body:
                            if status == 'measured':
                                with ui.column().classes('gap-2 w-full') as cards_box:
                                    render_measured(backend, cards_box, info_label,
                                                    height_ref=(cards_box, info_label))
                                search_in.on_value_change(
                                    lambda e: set_measured_filter(
                                        backend, e.value, cards_box, info_label))
                            else:
                                build_column_body(backend, status, col_body)
                    # Drop target on BOTH the column background AND the cards
                    # container: a human drop often lands on a card inside the
                    # column, not on the background — without this the drop
                    # silently does nothing until the next refresh (the
                    # reported "needs a reload to show the move").
                    make_column_drop_target(backend, status, col_outer)
                    make_column_drop_target(backend, status, col_body)


def set_measured_filter(backend: Backend, value, cards_box, info_label):
    """Nur die gemessenen Karten neu zeichnen (Suchfeld behaelt den Fokus)."""
    global _measured_filter
    _measured_filter = (value or '')
    render_measured(backend, cards_box, info_label)


def render_measured(backend: Backend, cards_box, info_label, height_ref=None):
    """Gemessene Karten: die letzten N, gefiltert, neueste oben."""
    base = measured_rows(backend)                       # schon auf N begrenzt
    shown = filter_measured(backend, base, _measured_filter)
    total = len([r for r in backend.uploads
                 if backend.display_status(r['upload_id'], r['has_result']) == 'measured'])
    parts = [f'{_("showing_last")} {len(base)} {_("of")} {total}']
    if _measured_filter.strip():
        parts.append(f'{len(shown)} {_("matches")}')
    info_label.set_text(' · '.join(parts))
    cards_box.clear()
    if not shown:
        with cards_box:
            ui.label(_('measured_empty')).classes('text-xs text-grey-6 tga-sub px-1')
        return
    with cards_box:
        for r in shown:
            make_card(backend, r, cards_box)


def build_column_header(backend: Backend, status: str):
    rows = column_rows(backend, status)
    color = STATUS_COLORS[status]
    total = pan_count(backend)
    with ui.row().classes('items-center gap-2 px-1 w-full min-w-0') \
            .on('click', lambda s=status: set_active_column(s)):
        ui.badge(len(rows)).props(f'color={color}').classes('text-xs shrink-0')
        ui.label(column_header(backend.config, status)).classes(
            'font-bold text-sm flex-1 min-w-0 break-words tga-title')
        if status == 'assigned':
            filled = sum(1 for r in backend.uploads
                         if backend.slot_for(r['upload_id']))
            ui.linear_progress(value=min(1.0, filled / max(1, total)), show_value=False) \
                .classes('w-16 shrink-0').props('color=deep-purple')
            ui.label(f'{filled}/{total}').classes('text-xs text-grey-6 tga-sub shrink-0')\
                .tooltip(f"{_('slots_external_hint')}: {external_slot_range(backend.config) or '-'}")


def set_active_column(status: str):
    global _active_column
    _active_column = status


def build_column_body(backend: Backend, status: str, col_body=None):
    """Cards for one column. The 'assigned' column shows the same cards,
    sorted by slot number with a #slot badge — no tiny grid (the 30-slot
    mini-grid was ~45px per cell and useless)."""
    if col_body is not None:
        col_body.clear()
        ctx = col_body
    else:
        ctx = None  # use the ambient slot (during initial build)

    if status == 'assigned':
        # The slot button lives here as well as in the action bar: the action bar
        # only shows up with a selection, and the lab wants one button that puts
        # every waiting sample into the pan (no selection needed).
        if on_assign_slots:
            ui.button(_('assign_slots'), on_click=on_assign_slots) \
                .props('flat dense no-caps').classes('text-xs self-start tga-sub px-1') \
                .tooltip(f"{_('slots_external_hint')}: {external_slot_range(backend.config) or '-'}")
        # One .tseq for everything on the pan, without selecting anything. The
        # operator works in pans, not in selections: what is in the instrument is
        # exactly what belongs in the run, and asking him to tick the same cards
        # first made the batch a test of the selection.
        pan_ids = backend.pan_upload_ids() if hasattr(backend, 'pan_upload_ids') else []
        if on_download_pan:
            count = len(pan_ids)
            btn = ui.button(_('download_pan').format(n=count) if count else _('download_pan_empty'),
                            on_click=on_download_pan) \
                .props('flat dense no-caps').classes('text-xs self-start px-1')
            if not count:
                # A greyed button with no reason reads as broken; enabled, the
                # handler answers with what is missing.
                btn.props(remove='disable')
            btn.tooltip(_('download_pan_hint'))
        # Queue first (assigned but no slot yet), then slotted cards sorted.
        queued = [r for r in backend.uploads
                  if backend.display_status(r['upload_id'], r['has_result']) == 'assigned'
                  and not backend.slot_for(r['upload_id'])]
        slotted = [r for r in backend.uploads
                   if backend.display_status(r['upload_id'], r['has_result']) == 'assigned'
                   and backend.slot_for(r['upload_id'])]
        slotted.sort(key=lambda r: int(backend.slot_for(r['upload_id']) or 0))
        # The slot field re-sorts the cards, so the column always reads in pan
        # order (01, 02, 03 ...), newest last only inside the queue.
        queued = newest_first(queued)
        if queued:
            ui.label(_('queue_no_slot')).classes(
                'text-xs text-grey-5 tga-sub px-1 w-full')
            for r in queued:
                make_card(backend, r, ctx)
        for r in slotted:
            make_card(backend, r, ctx)
        return

    # Neue zuerst: der Operator will den frisch angekommenen Auftrag oben sehen.
    for r in column_rows(backend, status):
        make_card(backend, r, ctx)


# ── Karte ────────────────────────────────────────────────────

def make_card(backend: Backend, r: dict, parent=None):
    """One sample card. Click → detail, drag → move between columns.

    NOTE: the card is a raw ``ui.element('div')`` because HTML5 drag & drop
    requires the ``draggable`` attribute on a plain DOM element — Quasar
    components (ui.card) do not reliably forward it.
    """
    uid = r['upload_id']
    status = backend.display_status(uid, r['has_result'])
    color = STATUS_COLORS[status]
    is_sel = uid in selected
    slot = backend.slot_for(uid)

    ctx = parent if parent is not None else ui
    with ctx:
        with ui.element('div') \
                .props('draggable') \
                .classes('cursor-grab active:cursor-grabbing select-none w-full '
                         'rounded-lg bg-white tga-card border p-2 gap-1 flex flex-col '
                         'shadow-sm hover:shadow-md transition '
                         'tga-card-uid-' + uid +
                         (' border-green-500 tga-selected' if is_sel else ' border-grey-3')) as card:
            # dataTransfer carries the upload_id; the drop handler reads it.
            # NOTE: a custom js_handler MUST call emit() or the Python handler
            # is never invoked (NiceGUI contract).
            card.on('dragstart', lambda e: None,
                    js_handler='(e) => { e.dataTransfer.setData("text/plain", "%s"); '
                               'e.dataTransfer.effectAllowed = "move"; emit(e); }' % uid)
            card.on('dragend', lambda e: None,
                    js_handler='(e) => { emit(e); }')
            with ui.row().classes('items-center gap-1 w-full min-w-0'):
                ui.element('div').classes(
                    f'w-1.5 self-stretch rounded bg-{color}-400')
                # Only the title opens the detail — the selection button below
                # is a separate click target, so no bubbling conflicts.
                ui.label(r['sample'] or r['name']) \
                    .classes('font-bold text-sm break-words min-w-0 flex-1 '
                             'tga-title cursor-pointer') \
                    .on('click', lambda s=uid: (set_active_column(status), open_detail(s))) \
                    .tooltip(_('details_tooltip'))
                if slot:
                    ui.badge(f'#{slot}').props('color=deep-purple outline').classes('text-xs')
                # The two request flags the operator must not miss. A small
                # icon on the card, the full sentence in the detail panel and
                # in the tooltip: the request mail is not open while working.
                if r.get('metallic'):
                    ui.icon('warning').classes('text-orange-7 text-base tga-flag-metal') \
                        .tooltip(_('flag_metal'))
                if r.get('ms_coupling'):
                    ui.icon('science').classes('text-deep-purple-5 text-base tga-flag-ms') \
                        .tooltip(_('flag_ms'))
                # Sync state: a sample whose upload/trigger is waiting or retrying
                # must look different from one that is simply done. Without this
                # the operator sees a card that "does nothing" while the app is
                # actually retrying in the background.
                _qm = backend.queue_marker(uid) if hasattr(backend, 'queue_marker') else None
                if _qm:
                    ui.icon(_qm.get('icon') or 'sync') \
                        .classes(f"text-{_qm.get('color', 'orange-7')} text-base tga-flag-queue") \
                        .tooltip(_qm.get('tooltip') or _qm.get('text') or '')
                # Selection toggle (separate click target on the card).
                # Update the icon + border immediately (no full redraw — the
                # board rebuild only happens on the next sync otherwise, which
                # made the checkmark feel seconds-late; verified with playwright).
                def do_select():
                    set_active_column(status)
                    toggle_select(uid)
                    now_sel = uid in selected
                    icon.set_name('check_circle' if now_sel else 'radio_button_unchecked')
                    icon.classes(add='text-green-600' if now_sel else 'text-grey-5 tga-sub',
                                 remove='text-grey-5 tga-sub' if now_sel else 'text-green-600')
                    # add/remove only — replace= would wipe the card layout
                    # classes and break the drag/drop + click targets.
                    card.classes(add='border-green-500 tga-selected' if now_sel else 'border-grey-3',
                                 remove='border-grey-3' if now_sel else 'border-green-500 tga-selected')
                    if on_selection_change:
                        on_selection_change()
                with ui.button('', on_click=do_select) \
                        .props('flat round dense padding=xs').classes('p-0 w-6 h-6'):
                    with ui.icon('check_circle' if is_sel else 'radio_button_unchecked') \
                            .classes('text-green-600' if is_sel else 'text-grey-5 tga-sub') as icon:
                        pass
            # The id written on the sample / entered in TRIOS. Sits right
            # under the sample name so a physical sample can be matched to a
            # card at a glance (two samples may share a name).
            ui.label(sample_id(uid)).classes('tga-code text-xs') \
                .tooltip(_('sample_id_tooltip'))
            ui.label(r['procedure'] or '—').classes(
                'text-xs break-words w-full text-grey-6 tga-sub')
            # The slot field belongs to the pan column only. In "In lab" and
            # "Arrived" there is nothing to place yet: the sample has to reach the
            # pan first, and offering the number there invited picking a slot for
            # a sample that is still on the shelf. The '#' badge above stays on
            # every card that holds a slot, so the information is not lost.
            if status == 'assigned':
                make_slot_field(backend, uid, slot)
            with ui.row().classes('items-center gap-2 w-full min-w-0 flex-wrap'):
                ui.label(r['author']).classes(
                    'text-xs break-words min-w-0 text-grey-5 tga-sub')
                if r.get('created'):
                    ui.label(r['created']).classes(
                        'text-xs text-grey-5 tga-sub').tooltip('Upload-Zeitpunkt')
                ui.icon('download', color='green' if r['has_tprc'] else 'grey-4').classes('text-sm')
                ui.icon('task_alt', color='green' if r['has_result'] else 'grey-4').classes('text-sm')


def make_slot_field(backend: Backend, uid: str, slot: str | None):
    """Kleines Zahlenfeld: Pan-Slot direkt setzen oder freigeben (DIT-205).

    Umgeht den Drop-Handler komplett - der verlangt andere Proben und greift
    deshalb nicht, wenn nur ein einziges Sample existiert. Belegte Slots werden
    mit dem Namen des Besitzers abgelehnt, nie still ueberschrieben.
    """
    with ui.row().classes('items-center gap-1 w-full min-w-0'):
        ui.label(f'#{slot}' if slot else _('no_slot')).classes(
            'text-xs text-grey-6 tga-sub shrink-0 tga-slot-label')
        num = ui.input(value=(slot or ''), placeholder='NN') \
            .props('type=number dense outlined hide-bottom-space') \
            .classes('w-16 tga-slot-input') \
            .tooltip(_('slot_field_tooltip'))

        def apply_slot():
            raw = (num.value if isinstance(num.value, str) else str(num.value or '')).strip()
            if not raw:
                backend.clear_slot(uid)
                ui.notify(_('slot_cleared'), type='info')
                if on_redraw:
                    on_redraw()
                return
            try:
                n = int(float(raw))
            except (TypeError, ValueError):
                ui.notify(_('slot_invalid'), type='warning')
                return
            limit = pan_count(backend)
            if n < 1 or n > limit:
                ui.notify(_('slot_invalid').replace('NN', f'1-{limit}'), type='warning')
                return
            label = f'{n:02d}'
            owner = backend.slot_owner(label)
            if owner and owner != uid:
                ui.notify(_('slot_taken').format(slot=label,
                                                 owner=backend.sample_of(owner)),
                          type='warning')
                return
            backend.assign_slot(uid, label)
            ui.notify(f'#{label} {_("to_slot_ok")}', type='positive')
            if on_redraw:
                on_redraw()

        # Nur beim Verlassen des Feldes oder mit Enter setzen: on_value_change
        # feuert bei jedem Tastendruck, "12" wuerde erst Slot 01 vergeben.
        num.on('blur', lambda e: apply_slot())
        num.on('keydown.enter', lambda e: apply_slot())


def open_detail(uid: str):
    if on_open_detail:
        on_open_detail(uid)


def make_column_drop_target(backend: Backend, status: str, col_body):
    """Drop on the column background OR its cards container = status change.

    Two targets per column (background + cards) both call the same handler;
    the drop event bubbles from cards → col_body → col_outer, so the handler
    guards against double execution per drop (uid + status + short window).
    """
    _last = {}

    def _on_drop(e):
        uid = (e.args or {}).get('uid')
        key = (status, uid)
        now = _last.get(key, 0)
        import time as _t
        if _t.time() - now < 1.0:
            return  # same drop already handled via bubbling
        _last[key] = _t.time()
        set_active_column(status)
        handle_column_drop(backend, status, uid)

    col_body.on('dragover.prevent', lambda: None)
    col_body.on('drop.prevent', _on_drop,
                js_handler='(e) => emit({ uid: e.dataTransfer.getData("text/plain") })')


def handle_column_drop(backend: Backend, status: str, uid: str | None = None):
    if not uid:
        ui.notify(_('no_upload_id'), type='warning')
        return
    if status == 'assigned':
        # A sample without a .tprc cannot be measured — reject with a clear
        # message instead of silently assigning a slot (reported bug).
        row = next((r for r in backend.uploads if r['upload_id'] == uid), None)
        if row is None:
            ui.notify(f'{uid[:8]} nicht gefunden', type='negative')
            return
        if not row.get('has_tprc'):
            ui.notify(f'{row.get("sample") or uid[:8]} hat keine .tprc — kein Slot möglich',
                      type='negative')
            return
        # Already in a slot? Keep it (no surprise relocation). Only cards
        # WITHOUT a slot get auto-assigned to the lowest free one.
        if backend.slot_for(uid):
            ui.notify(f'{uid[:8]} {_("stays_slot")} {backend.slot_for(uid)}', type='info')
            return
        for n in range(1, pan_count(backend) + 1):
            label = f'{n:02d}'
            if not backend.slot_owner(label):
                backend.assign_slot(uid, label)
                ui.notify(f'{uid[:8]} → Slot {label} {_("to_slot_auto")}', type='positive')
                break
        else:
            ui.notify(_('pan_full'), type='negative')
            return
    else:
        # Leaving the pan column must release the slot. Without this the card
        # moved to "In lab" but kept its pan number, so the slot stayed occupied
        # forever and the card still counted as being in the pan - the operator
        # saw a card in one column and a slot taken in another. A slot IS the
        # place in the instrument: no place, no slot.
        if backend.slot_for(uid):
            backend.clear_slot(uid)
            ui.notify(f'{uid[:8]} {_("slot_released")}', type='info')
        backend.set_status(uid, status)
        ui.notify(f'{uid[:8]} → {STATUS_LABELS[status]}', type='positive')
    if on_status_changed:
        on_status_changed()
