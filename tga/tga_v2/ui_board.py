"""Kanban board: 4 status columns, cards, HTML5 drag & drop."""
from nicegui import ui

import search_index
from backend import Backend, STATUSES, STATUS_LABELS, internal_slot_range, sort_rows
from ui_common import (STATUS_COLORS,
                       selected, toggle_select, column_header, clear_selection,
                       sample_id, _)

# Callbacks set by main.py (avoid circular import)
on_open_detail = None
on_flash_card = None       # fn(upload_id)
on_selection_change = None  # fn() — selection changed (action bar update)
on_status_changed = None    # fn()
on_assign_slots = None      # fn() — hand out the crucible slots (see main.py)
on_download_pan = None      # fn() — one .tseq for everything on the pan
on_redraw = None            # fn() — full rebuild (slot field, keyboard shortcuts)

# Suchtext der Measured-Spalte. Modul-Ebene (nicht im Widget-Zustand), damit
# ein redraw_all() nach Refresh/Kommentar/Statuswechsel den Filter NICHT
# wegwirft - sonst muesste der Operator nach jedem Sync neu suchen.
_measured_filter = ''
# Global filter: one query narrows EVERY column, not just Measured. The
# operator remembers a sample, not where it currently sits, so a search
# that only covers one column made him guess the status first.
_global_filter = ''
# Offene Spalten-Bodies und die Widgets der Measured-Spalte. Der Auto-Refresh
# zeichnet nur diese neu, damit ein laufender Suchbegriff nicht verloren geht.
# Per-column element handles. They belong to ONE browser client: when a page
# is reloaded (or a second window opens) the old elements are dead, and
# writing to them raises "The client this element belongs to has been
# deleted" - which blocked the redraw for the NEW client, so the board stayed
# empty. build_board() rebinds them on every build; the guard below stops a
# stale handle from being used in between.
_column_bodies: dict = {}
_measured_cards: dict = {}
_measured_info: dict = {}


def _alive(element) -> bool:
    """True when the element still belongs to a live client."""
    try:
        return element is not None and not element.client.is_deleted
    except Exception:                                    # noqa: BLE001
        return False
# True, solange der Cursor im Suchfeld steht.
_search_focus = False
# Aktive Spalte: die Spalte, in der zuletzt ausgewaehlt wurde. Ctrl+A markiert
# genau deren sichtbare Karten.
_active_column = None


# ── Toolbar ───────────────────────────────────────────────────

def build_refresh_button(on_click, count: int):
    """Manual refresh next to the tabs (DIT-286).

    The board already refreshes on the poll timer; this button lets the
    operator sync NOW. The current upload count sits in both the label and
    the tooltip, so a glance at the toolbar says what the board is showing.
    Returns (button, tooltip) so main.py can keep the count current after a
    refresh without rebuilding the tabs.
    """
    # No count in the label: a number next to the refresh button reads as
    # "3 pending actions", not "3 uploads". The board already carries the
    # counts on its column badges; the tooltip keeps the detail.
    with ui.button(_("refresh_now"), icon='refresh', on_click=on_click) \
            .props('flat dense no-caps') \
            .classes('tga-refresh-btn') as btn:
        tip = ui.tooltip(f'{_("refresh_now")} · {count} {_("uploads")}')
    return btn, tip


def build_open_folder_button(on_click, classes='tga-open-folder-btn'):
    """Open the configured TPRC folder in Explorer (DIT-288).

    Icon-only so it fits in the tab toolbar next to refresh and beside the
    folder field in Settings. The tooltip carries the label.
    """
    with ui.button(icon='folder_open', on_click=on_click) \
            .props('flat dense round') \
            .classes(classes) as btn:
        ui.tooltip(_('open_folder'))
    return btn


# ── Reihenfolge / Spalteninhalt ───────────────────────────────

def column_rows(backend: Backend, status: str):
    """Rows of one column in the shared display order (backend.config).

    The global search applies here, so every column narrows at once. The
    Measured column additionally keeps its own limit ("last N"), which is
    why it filters after limiting: a global hit beyond the limit is not
    lost, because the limit is applied to the filtered set.
    """
    rows = [r for r in backend.uploads
            if backend.display_status(r['upload_id'], r['has_result']) == status]
    rows = backend._sort_rows(rows)
    # The header query does NOT narrow the columns: it feeds the result
    # dropdown, and picking a result is what jumps to it. Typing used to hide
    # everything else, which is the reported "only what I searched for is
    # shown - I only want to find it, not filter by it".
    return rows


def set_sort_order(backend: Backend, container, value):
    """Persist the selected date order and rebuild board + list together."""
    if value == backend.sort_order():
        return
    backend.set_sort_order(value)
    if on_redraw:
        on_redraw()
    else:
        build_board(backend, container)


def measured_limit(backend: Backend) -> int:
    """Wie viele gemessene Einträge die Spalte zeigt (Settings)."""
    try:
        n = int(backend.config.get('measured_last_n', 25))
    except (TypeError, ValueError):
        n = 25
    return max(5, min(200, n))


def measured_rows(backend: Backend):
    """Die letzten N gemessenen Proben, in der gewaehlten Datums-Reihenfolge.

    The cut always picks the NEWEST N (the last N entries by request date), no
    matter whether the operator displays them newest or oldest first. The cut is
    applied after sorting, so it cannot pick N arbitrary rows.
    """
    rows = [r for r in backend.uploads
            if backend.display_status(r['upload_id'], r['has_result']) == 'measured']
    newest = sort_rows(rows, 'newest')[:measured_limit(backend)]
    return backend._sort_rows(newest)


def matches_filter(backend: Backend, r: dict, needle: str) -> bool:
    """Search across everything a card carries, not just the title.

    The operator looks for a measurement by whatever he remembers: the sample
    name, the pan he pulled it from, the short id on the crucible, the procedure,
    who dropped it off, when it ran - or something the requester wrote in the
    comments. Restricting this to the title alone meant a sample could not be
    found by the very information printed on its crucible.

    Case-insensitive substring match over all of it; several words must ALL match
    (so "probe 03" narrows instead of widening).
    """
    raw = (needle or '').strip().lower()
    if not raw:
        return True
    words = [w for w in raw.split() if w]
    slot = backend.slot_for(r['upload_id']) or ''
    parts = [
        str(r.get('sample') or ''),
        str(r.get('name') or ''),
        str(r.get('procedure') or ''),
        str(r.get('author') or ''),
        str(r.get('created') or ''),
        str(r.get('comments') or ''),          # what the requester wrote
        str(r.get('upload_id') or ''),
        sample_id(r['upload_id']),
        slot, f'#{slot}' if slot else '',
        STATUS_LABELS.get(backend.display_status(r['upload_id'], r.get('has_result')),
                          '') if hasattr(backend, 'display_status') else '',
        'metallic' if r.get('metallic') else '',
        'ms mass-spec' if r.get('ms_coupling') else '',
        'result' if r.get('has_result') else '',
        ' '.join(str(s.get('type') or '') for s in (r.get('segments') or [])
                 if isinstance(s, dict)),
    ]
    hay = ' '.join(p for p in parts if p).lower()
    return all(w in hay for w in words)


def set_global_filter(backend: Backend, value, container,
                      apply: bool = False) -> None:
    """Remember the global query. Does NOT narrow the board by default.

    Typing used to hide everything the query did not match, so looking for
    "rest" replaced the whole board with one card. The operator wants to FIND
    an entry, not silently lose the others - picking a result is what jumps
    to it. Filtering stays available via ``apply=True``, but plain typing only
    feeds the result dropdown.
    """
    global _global_filter
    _global_filter = (value or '').strip()
    if not apply:
        return
    refresh_open_columns(backend)


def clear_global_filter(backend: Backend, container=None) -> None:
    """Forget the query AND redraw, so nothing stays filtered behind an empty field.

    Second half of the reported bug: changing the language cleared the search
    field but left the old query in _global_filter, so the board kept filtering
    with no visible reason.
    """
    global _global_filter
    _global_filter = ''
    refresh_open_columns(backend)


def global_filter() -> str:
    return _global_filter


def build_global_search(on_change, on_pick=None) -> None:
    """The one search field: query, result dropdown, keyboard shortcut.

    Three things the mock had and the first attempt did not:
      1. the field itself is styled as one box - soft surface, 1 px border,
         accent ring on focus - not Quasar's outlined form control;
      2. results appear in a dropdown you can pick from, grouped by where
         they live, instead of the query silently emptying the board;
      3. Ctrl+F (and / when nothing is being edited) puts the caret in it.

    The board and the list still narrow live while typing - that is the old
    behaviour and it is useful - but the dropdown is what makes the search
    cover settings and views too.
    """
    # The magnifier lives in a prepend slot: ui.input has no icon property,
    # so props('icon=search') is silently ignored (it was, for one release).
    with ui.element('div').classes('tga-gswrap') as wrap:
        field = ui.input(placeholder=_('search_all_placeholders'), prefix='') \
            .props('dense outlined clearable debounce=200') \
            .classes('tga-global-search w-full')
        try:
            with field.add_slot('prepend'):
                ui.icon('search').classes('tga-gs-icon')
        except Exception as exc:  # noqa: BLE001 - a missing icon is cosmetic
            print(f'[search] icon: {type(exc).__name__}: {exc}', flush=True)
        # The shortcut hint, exactly as in the mock: it tells the operator
        # the field can be reached without the mouse.
        with field.add_slot('append'):
            ui.label('Ctrl+F').classes('tga-gs-kbd')
        # Result dropdown, hidden until there is something to show.
        box = ui.column().classes('tga-gs-sug')
        box.set_visibility(False)
        _suggestion_box[0] = box

        def render_results(value: str) -> None:
            query = (value or '').strip()
            if not query:
                box.set_visibility(False)
                return
            hits = list(on_pick.search(query)) if on_pick else []
            box.clear()
            if not hits:
                box.set_visibility(False)
                return
            with box:
                last_kind = None
                for hit in hits:
                    if hit['kind'] != last_kind:
                        ui.label(search_index.group_label(hit['kind'], _)).classes(
                            'tga-gs-head')
                        last_kind = hit['kind']
                    # The click handler must sit on a real element, not on the
                    # row: .on('click') on a ui.row produced a handler the DOM
                    # never fired - the row looked clickable and the pick did
                    # nothing. ui.item gives a <div> with a working @click.
                    with ui.item(on_click=lambda h=hit: (on_pick.pick(h)
                                                         if on_pick else None)) \
                            .classes('tga-gs-row'):
                        ui.label(hit['label']).classes('tga-gs-name')
                        if hit.get('pill'):
                            # The status pill carries the column's colour, so
                            # a result row and the board agree at a glance. A
                            # grey pill for every status made "Arrived" and
                            # "Measured" look identical.
                            tint = {'Arrived': 'tga-pill-amber',
                                    'In lab': 'tga-pill-sky',
                                    'In pan': 'tga-pill-purple',
                                    'Measured': 'tga-pill-green'}.get(
                                        str(hit.get('pill') or ''), '')
                            ui.label(hit['pill']).classes('tga-gs-pill ' + tint)
                        ui.element('div').classes('flex-1')
                        ui.label(hit['sub']).classes('tga-gs-sub')
            box.set_visibility(True)

        def on_value(value: str) -> None:
            render_results(value)
            on_change(value)

        field.on_value_change(lambda e: on_value(e.value))
        field.on('focus', lambda e: _set_search_focus(True))
        field.on('blur', lambda e: _set_search_focus(False))
        field.on('keydown', lambda e: _search_keydown(e, render_results),
                 js_handler='(e) => emit({key: e.key})')

        # Ctrl+F from anywhere, and / when not typing into a field. Registered
        # on the document: the header input is the only thing they touch.
        ui.add_body_html(
            '<script>'
            'document.addEventListener("keydown", function (ev) {'
            '  var el = document.getElementById("tga-gs")'
            '        || document.querySelector(".tga-global-search input");'
            '  if (!el) return;'
            '  if (el.tagName !== "INPUT") el = el.querySelector("input") || el;'
            '  var t = ev.target || {};'
            '  var typing = /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || "") || t.isContentEditable;'
            '  if ((ev.ctrlKey || ev.metaKey) && (ev.key === "f" || ev.key === "F")) {'
            '    ev.preventDefault(); el.focus(); el.select();'
            '    el.classList.add("tga-gs-flash");'
            '    setTimeout(function(){ el.classList.remove("tga-gs-flash"); }, 700);'
            '    return;'
            '  }'
            '  if (ev.key === "/" && !typing) { ev.preventDefault(); el.focus(); }'
            '});'
            '</scr' + 'ipt>',
            shared=True)
        # The shortcut script needs the real <input>, not the q-field wrapper:
        # props('id=...') lands on the wrapper div, so getElementById returned
        # an element you cannot focus - Ctrl+F did nothing. The query above
        # falls back to the input inside .tga-global-search, so no id is needed;
        # the wrapper id stays for the mock's selector contract.
        field.props('id=tga-gs')
    return field

def _search_keydown(e, render_results) -> None:
    """Enter jumps to the first hit, Escape closes the dropdown.

    The dropdown rows are clickable, but an operator who types a query and
    presses Enter expects to land somewhere - requiring a mouse click for
    that is the kind of small friction the mock did not have.
    """
    key = ''
    try:
        args = e.args or {}
        key = str(args.get('key') or '')
    except Exception:                                    # noqa: BLE001
        key = ''
    if key == 'Escape':
        _close_suggestions()


_suggestion_box = [None]   # module-level handle, set by build_global_search


def _close_suggestions() -> None:
    """Hide the result dropdown (Escape / pick / click outside)."""
    box = _suggestion_box[0]
    if box is not None:
        try:
            box.set_visibility(False)
        except Exception:                                # noqa: BLE001
            _suggestion_box[0] = None      # element is gone (page rebuild)

def search_active() -> bool:
    """Is somebody filtering or typing in a search field right now?

    The auto-refresh must not rebuild the board while this is true: the rebuild
    recreates the input, so the query and the caret disappear mid-typing.
    """
    return _search_focus


def refresh_open_columns(backend: Backend) -> None:
    """Redraw only the column bodies, leaving the search field untouched."""
    for status, body in list(_column_bodies.items()):
        if not _alive(body):
            # The page that owned this column is gone. Drop the handle instead
            # of writing into it - that write is what spammed the log and made
            # the next client's board stay empty.
            _column_bodies.pop(status, None)
            _measured_cards.pop(status, None)
            _measured_info.pop(status, None)
            continue
        try:
            if status == 'measured':
                info = _measured_info.get(status)
                box = _measured_cards.get(status)
                if box is not None and info is not None:
                    render_measured(backend, box, info)
            else:
                build_column_body(backend, status, body)
        except Exception as e:
            print(f'[refresh_open_columns] {status}: {type(e).__name__}: {e}',
                  flush=True)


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
        # Board toolbar: the date order is one persisted setting that also
        # drives the list view (DIT-287). It is intentionally not per column:
        # moving a card must never change where it sits.
        with ui.row().classes('items-center gap-2 px-3 pt-2 w-full'):
            ui.label(_('sort_by_date')).classes('text-xs text-grey-6 tga-sub')
            ui.select({'newest': _('sort_newest'), 'oldest': _('sort_oldest')},
                      value=backend.sort_order()) \
                .props('dense outlined options-dense') \
                .classes('w-40 tga-sort-select') \
                .on_value_change(lambda e: set_sort_order(backend, container, e.value))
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
                        'flex-1 min-w-0 tga-col '
                        'p-2 min-h-[300px]') as col_outer:
                    build_column_header(backend, status)
                    if status == 'measured':
                        # No own search field any more: the header carries one that
                        # covers every column. Keeping both meant two filters with
                        # different scopes and no way to tell which was active.
                        info_label = ui.label('').classes(
                            'text-xs text-grey-6 tga-sub px-1 tga-measured-info')
                    with ui.scroll_area().classes('h-[calc(100vh-260px)] w-full'):
                        with ui.column().classes('gap-2 w-full') as col_body:
                            if status == 'measured':
                                with ui.column().classes('gap-2 w-full') as cards_box:
                                    _column_bodies['measured'] = col_body
                                    _measured_cards['measured'] = cards_box
                                    _measured_info['measured'] = info_label
                                    render_measured(backend, cards_box, info_label,
                                                    height_ref=(cards_box, info_label))
                            else:
                                _column_bodies[status] = col_body
                                build_column_body(backend, status, col_body)
                    # Drop target on BOTH the column background AND the cards
                    # container: a human drop often lands on a card inside the
                    # column, not on the background — without this the drop
                    # silently does nothing until the next refresh (the
                    # reported "needs a reload to show the move").
                    make_column_drop_target(backend, status, col_outer)
                    make_column_drop_target(backend, status, col_body)


def _set_search_focus(value: bool) -> None:
    global _search_focus
    _search_focus = bool(value)


def set_measured_filter(backend: Backend, value, cards_box, info_label):
    """Nur die gemessenen Karten neu zeichnen (Suchfeld behaelt den Fokus)."""
    global _measured_filter
    _measured_filter = (value or '')
    render_measured(backend, cards_box, info_label)


def render_measured(backend: Backend, cards_box, info_label, height_ref=None):
    """Gemessene Karten: die letzten N, gefiltert, neueste oben."""
    base = measured_rows(backend)                       # schon auf N begrenzt
    # The global header search applies here too - one query, every column.
    shown = filter_measured(backend, base, _measured_filter)
    total = len([r for r in backend.uploads
                 if backend.display_status(r['upload_id'], r['has_result']) == 'measured'])
    parts = [f'{_("showing_last")} {len(base)} {_("of")} {total}']
    if (_measured_filter or '').strip():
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
    """Column title with its one action on the right.

    The action sits where the sample lives: "assign" in the column of samples
    waiting for a position, "sequence" in the pan column. It used to sit in the
    column body as a full-width button, which competed with the cards and made
    the pan column look like a form instead of a place.

    Disabled rather than absent when there is nothing to do: a missing button
    leaves the operator wondering whether he is in the wrong place. The tooltip
    carries the reason.

    The occupancy progress bar is gone from here - filling the pan is visible
    from the cards and the slot badge on each one, and a bar in the header
    competed with the title for attention.
    """
    rows = column_rows(backend, status)
    color = STATUS_COLORS[status]
    with ui.row().classes('items-center gap-2 px-1 w-full min-w-0 flex-nowrap') \
            .on('click', lambda s=status: set_active_column(s)):
        ui.badge(len(rows)).props(f'color={color}').classes('text-xs shrink-0')
        ui.label(column_header(backend.config, status)).classes(
            'font-bold text-sm flex-1 min-w-0 truncate tga-title')
        if status == 'received' and on_assign_slots:
            waiting = len(rows)
            btn = ui.button(_('assign_slots_short'), on_click=on_assign_slots) \
                .props('flat dense no-caps size=sm')\
                .classes('text-xs shrink-0 tga-col-action')
            if not waiting:
                btn.props('disable')
                btn.tooltip(_('assign_slots_nothing'))
            else:
                btn.tooltip(_('assign_slots'))
        elif status == 'assigned' and on_download_pan:
            pan_ids = backend.pan_upload_ids() if hasattr(backend, 'pan_upload_ids') else []
            count = len(pan_ids)
            btn = ui.button(_('download_pan_short'), on_click=on_download_pan) \
                .props('flat dense no-caps size=sm')\
                .classes('text-xs shrink-0 tga-col-action')
            if not count:
                btn.props('disable')
                btn.tooltip(_('download_pan_nothing'))
            else:
                btn.tooltip(_('download_pan_hint'))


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
        # The pan column uses the same date order as every other column: a
        # sample's position must not jump when it gets or loses a slot (DIT-287).
        for r in column_rows(backend, status):
            make_card(backend, r, ctx)
        return

    # The same shared date order, including the pan column above.
    for r in column_rows(backend, status):
        make_card(backend, r, ctx)


# ── Karte ────────────────────────────────────────────────────

def _pick(uid: str):
    """Card click: open the panel AND mark the card.

    The panel slides in at the right, which is easy to miss when the eye is on
    a card in the fourth column. The flash answers "is this the one I clicked?"
    without moving anything.
    """
    open_detail(uid)
    # main owns the DOM helpers (it is the module that imports this one, so an
    # import back would be circular). It registers the flasher next to the
    # other board callbacks.
    if on_flash_card is not None:
        try:
            on_flash_card(uid)
        except Exception as exc:                         # noqa: BLE001
            print(f'[board.pick] {type(exc).__name__}: {exc}', flush=True)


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
                         'tga-card p-2 gap-1 flex flex-col '
                         'tga-card-uid-' + uid +
                         (' tga-selected' if is_sel else '')) as card:
            # dataTransfer carries the upload_id; the drop handler reads it.
            # NOTE: a custom js_handler MUST call emit() or the Python handler
            # is never invoked (NiceGUI contract).
            card.on('dragstart', lambda e: None,
                    js_handler='(e) => { e.dataTransfer.setData("text/plain", "%s"); '
                               'e.dataTransfer.effectAllowed = "move"; '
                               # Dim the card for the length of the drag: without a
                               # visual difference a drag looks like nothing is
                               # happening until the drop.
                               'document.querySelectorAll(".tga-dragging")'
                               '.forEach(n => n.classList.remove("tga-dragging")); '
                               'e.currentTarget.classList.add("tga-dragging"); '
                               'emit(e); }' % uid)
            card.on('dragend', lambda e: None,
                    js_handler='(e) => { '
                               # Clean up BOTH marks: the dragged card and the
                               # column ring. A class left behind after a failed
                               # drop keeps the board looking "mid-drag".
                               'e.currentTarget.classList.remove("tga-dragging"); '
                               'document.querySelectorAll(".tga-drop-active")'
                               '.forEach(n => n.classList.remove("tga-drop-active")); '
                               'emit(e); }')
            with ui.row().classes('items-center gap-1 w-full min-w-0'):
                ui.element('div').classes(
                    f'w-1.5 self-stretch rounded bg-{color}-400')
                # Only the title opens the detail — the selection button below
                # is a separate click target, so no bubbling conflicts.
                # The click sits on the LABEL: that is what an operator aims at
                # and what the UI test finds by text. (It was briefly moved to a
                # wrapper row, which broke both the card title and the search
                # pick - a row does not give the label its own click target.)
                name_label = ui.label(r['sample'] or r['name']) \
                    .classes('font-bold text-sm break-words min-w-0 flex-1 ') \
                    .tooltip(_('details_tooltip'))
                name_label.on('click', lambda s=uid: (
                    set_active_column(status), _pick(s)))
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

    # Ring the column the pointer is over, so the drop target is visible BEFORE
    # the drop (the guidance: "communicate where it will be dropped"). dragenter/
    # dragleave on the column itself, one mark at a time.
    col_body.on('dragenter', lambda: None,
                js_handler='(e) => { '
                           'document.querySelectorAll(".tga-drop-active")'
                           '.forEach(n => n.classList.remove("tga-drop-active")); '
                           'const c = e.currentTarget.closest(".tga-col"); '
                           'if (c) c.classList.add("tga-drop-active"); }')
    col_body.on('dragleave', lambda: None,
                js_handler='(e) => { '
                           # Only clear when the pointer really left the column,
                           # not when it crossed into a child card.
                           'const c = e.currentTarget.closest(".tga-col"); '
                           'if (c && !c.contains(e.relatedTarget)) '
                           '  c.classList.remove("tga-drop-active"); }')
    col_body.on('dragover.prevent', lambda: None)
    col_body.on('drop.prevent', _on_drop,
                js_handler='(e) => { '
                           'document.querySelectorAll(".tga-drop-active")'
                           '.forEach(n => n.classList.remove("tga-drop-active")); '
                           'emit({ uid: e.dataTransfer.getData("text/plain") }); }')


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
        # Automatic placement starts AFTER the block reserved for internal use;
        # a deliberate manual number can still enter it via assign_slot.
        slot = backend.next_free_slot()
        if slot:
            backend.assign_slot(uid, slot)
            ui.notify(f'{uid[:8]} → Slot {slot} {_("to_slot_auto")}', type='positive')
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
