"""List view: compact rows (no AG Grid — enterprise rowSelection broke it).

Own rows give us: checkboxes, status badges, filtering, sorting — all in
Python, dark-mode safe via tga-* CSS classes, no JavaScript.
"""
from nicegui import ui

from backend import Backend, STATUS_LABELS, i18n
from ui_board import global_filter, matches_filter
from ui_common import STATUS_COLORS, selected, toggle_select, column_header, _

on_open_detail = None
on_flash_card = None
on_selection_change = None
on_redraw = None

# Active non-date column sort. Date order ('created') always comes from the
# backend config, so the list and board cannot disagree (DIT-287).
_sort = ('created', False)


def build_list(backend: Backend, container: ui.column):
    container.clear()
    with container:
        # The header owns the query; read it so the list shows what the board
        # shows. NO_FILTER when the header is empty.
        state = {'filter': global_filter().strip().lower(), 'status': 'alle'}

        # Toolbar: filter + status filter
        with ui.row().classes('items-center gap-2 w-full px-2 py-1'):
            # No own search field: the header carries ONE query that applies to
            # the board and the list alike. A second field here meant two filters
            # with different scopes and no way to tell which was active -
            # reported as "the search only works for the board, the list has its
            # own, which is nonsense".
            ui.select({'alle': _('all_statuses'),
                    **{s: i18n(backend.config, s) for s in STATUS_LABELS}}, value='alle',
                      label=_('status')).classes('w-44') \
                .on_value_change(lambda e: (state.update(status=e.value),
                                            render_rows(backend, body, state)))
            ui.label(f'{len(backend.uploads)} {_("samples")}').classes(
                'text-sm text-grey-6 tga-sub')

        # Header row (clickable for sorting). Date is the shared rule: clicking
        # it either selects the persisted order or toggles it, and rebuilds the
        # board too, so both views always show the same order.
        def _on_sort_click(field):
            if field == 'created':
                if _sort[0] == 'created':
                    backend.set_sort_order(
                        'oldest' if backend.sort_order() == 'newest' else 'newest')
                set_sort('created')
                if on_redraw:
                    on_redraw()
                else:
                    render_rows(backend, body, state)
                return
            set_sort(field)
            render_rows(backend, body, state)

        with ui.row().classes('w-full items-center gap-2 px-2 py-1 font-bold '
                              'text-xs text-grey-7 tga-title '
                              'border-b border-grey-3 tga-row'):
            ui.label('').classes('w-10')
            for field, label, w in (('sample', 'Sample', 'flex-1'),
                                    ('procedure', 'Procedure', 'flex-1'),
                                    ('author', 'Author', 'w-32'),
                                    ('status', 'Status', 'w-32'),
                                    ('slot', 'Slot', 'w-12'),
                                    ('tprc', 'TPRC', 'w-10'),
                                    ('tri', 'TRI', 'w-10'),
                                    ('created', 'Erstellt', 'w-20')):
                header_label = ui.label(label).classes(f'{w} cursor-pointer truncate') \
                    .on('click', lambda f=field: _on_sort_click(f))
                header_label.tooltip(_('click_sort'))

        # Rows container
        body = ui.column().classes('w-full gap-0')
        render_rows(backend, body, state)


def set_sort(field):
    global _sort
    if field == 'created':
        _sort = ('created', False)   # direction comes from backend.config
    elif _sort[0] == field:
        _sort = (field, not _sort[1])
    else:
        _sort = (field, True)


def sort_rows(rows, backend=None):
    field, asc = _sort
    if field == 'created':
        # ONE implementation: the backend applies upload_create_time and the
        # operator's persisted newest/oldest choice (DIT-287).
        return backend._sort_rows(rows) if backend is not None else list(rows)
    return sorted(rows, key=lambda r: str(r.get(field, '') or '').lower(),
                  reverse=not asc)


def render_rows(backend: Backend, body: ui.column, state):
    body.clear()
    rows = []
    for r in backend.uploads:
        uid = r['upload_id']
        status = backend.display_status(uid, r['has_result'])
        if state['status'] != 'alle' and status != state['status']:
            continue
        if state['filter']:
            # Same fields as the board search, via one shared function.
            if not matches_filter(backend, r, state['filter']):
                continue
        rows.append(r)
    for r in sort_rows(rows, backend):
        make_row(backend, r, body, state)


def make_row(backend: Backend, r: dict, body: ui.column, state):
    uid = r['upload_id']
    status = backend.display_status(uid, r['has_result'])
    color = STATUS_COLORS.get(status, 'grey')
    slot = backend.slot_for(uid) or '—'
    is_sel = uid in selected

    with body:
        with ui.row().classes(
                'w-full items-center gap-2 px-2 py-1.5 border-b '
                'border-grey-2 tga-row tga-row-uid-' + uid + ' '
                + ('bg-primary-50 tga-selected cursor-default'
                   if is_sel else 'hover:bg-grey-2 cursor-pointer')) as row:
            # Checkbox button (dedicated click target — no bubbling surprises).
            # NOTE: do_select must NOT call render_rows — rebuilding the whole
            # list inside the click handler replaces the clicked button mid-
            # event, which makes rapid multi-clicks drop selections (verified
            # with playwright: 17 clicks -> 15 selected). Update only the icon.
            def do_select():
                toggle_select(uid)
                now_sel = uid in selected
                icon.set_name('check_box' if now_sel else 'check_box_outline_blank')
                icon.classes(add='text-green-600' if now_sel else 'text-grey-5 tga-sub',
                             remove='text-grey-5 tga-sub' if now_sel else 'text-green-600')
                # add/remove only — replace= would wipe the row's layout
                # classes (w-full, gap-2, tga-row) and break clicks (verified
                # with playwright stress test: 17 clicks -> 10 selected).
                row.classes(add=('bg-primary-50 tga-selected cursor-default'
                                 if now_sel else 'hover:bg-grey-2 cursor-pointer'),
                            remove=('hover:bg-grey-2 cursor-pointer'
                                    if now_sel else 'bg-primary-50 tga-selected cursor-default'))
                if on_selection_change:
                    on_selection_change()
            with ui.button('') \
                    .on('click.stop', do_select) \
                    .props('flat round dense padding=xs'):
                with ui.icon('check_box' if is_sel else 'check_box_outline_blank') \
                        .classes('text-green-600' if is_sel else 'text-grey-5 tga-sub') as icon:
                    pass
            # A row IS a sample - clicking it should show that sample,
            # exactly like a card does. The checkbox above stops
            # propagation, so selecting and opening never fire together.
            sample_label = ui.label(r['sample'] or r['name']).classes(
                'flex-1 text-sm truncate tga-title')
            def do_open(s=uid):
                if on_open_detail:
                    on_open_detail(s)
                if on_flash_card:
                    try:
                        on_flash_card(s)
                    except Exception as exc:             # noqa: BLE001
                        print(f'[list.pick] {type(exc).__name__}: {exc}', flush=True)
            sample_label.on('click', lambda s=uid: do_open(s))
            ui.label(r['procedure'] or '—').classes(
                'flex-1 text-sm truncate text-grey-6 tga-sub')
            ui.label(r['author']).classes('w-32 text-sm truncate text-grey-6 tga-sub')
            ui.badge(i18n(backend.config, status)).props(f'color={color} outline').classes('w-32 text-xs')
            ui.label(slot).classes('w-12 text-sm text-center tga-title')
            ui.icon('description', color='green' if r['has_tprc'] else 'grey-4').classes('w-10 text-sm')
            ui.icon('task_alt', color='green' if r['has_result'] else 'grey-4').classes('w-10 text-sm')
            ui.label(r['created']).classes('w-20 text-xs text-grey-6 tga-sub')
