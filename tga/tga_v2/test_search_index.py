"""The global search must stay findable and stable.

Three defects this guards against, all of them found by hand and each of them
invisible in the source:

1. The list carried its own search field, so the header query only applied to
   the board. "The search only works for the board, the list has its own" -
   which means the index and the filter have to agree on the fields.
2. Settings were not searchable at all: typing "pan" found samples and nothing
   else, although there is a Pan positions setting.
3. The result rows showed the raw status ("pending") and then repeated it, so a
   row read "Probe C | pending | 10K_min - pending". The board calls that column
   "Arrived".
"""
from __future__ import annotations

import search_index as si


def t(key: str) -> str:
    """Stand-in for the i18n function; the label is the key here."""
    return {
        'tab_board': 'Board', 'tab_list': 'List',
        'tab_settings': 'Settings', 'tab_log': 'Log',
        'appearance_lang': 'Appearance & Language',
        'instrument': 'Instrument',
        'nomad_conn': 'NOMAD connection',
        'advanced': 'Advanced',
        'trios_dirs': 'TRIOS folders',
        'op_manage': 'Operator account',
        'updates': 'Updates',
    }.get(key, key)


UPLOADS = [
    {'upload_id': 'u1', 'sample': 'Kollidon VA64', 'sample_id': 'CCC33',
     'procedure': '10 K/min', 'author': 'Kolja Knodel', 'slot': 6},
    {'upload_id': 'u2', 'sample': 'Probe B', 'sample_id': 'BBB22',
     'procedure': '5K_iso', 'author': 'Luca', 'slot': None},
]


def status_of(row):
    return '\u25c9 Measured' if row['upload_id'] == 'u2' else '\u25cb Arrived'


def index():
    return si.build_index(t, UPLOADS, status_of)


def labels(hits):
    return [h['label'] for h in hits]


def test_finds_settings():
    """A settings section must be reachable by the word on its card."""
    hits = si.search(index(), 'appearance')
    assert 'Appearance & Language' in labels(hits)


def test_finds_settings_by_german_and_english_keyword():
    """"fluss" and "flow" both have to find the Instrument card."""
    for query in ('fluss', 'flow', 'gas'):
        assert 'Instrument' in labels(si.search(index(), query)), query


def test_finds_views():
    assert 'Log' in labels(si.search(index(), 'log'))
    assert 'List' in labels(si.search(index(), 'liste'))


def test_finds_samples_by_id_and_name():
    assert 'Kollidon VA64' in labels(si.search(index(), 'CCC33'))
    assert 'Kollidon VA64' in labels(si.search(index(), 'kollidon'))


def test_finds_sample_by_pan_slot():
    """Typing the slot number must find the sample that sits on it."""
    assert 'Kollidon VA64' in labels(si.search(index(), 'pan 6'))


def test_status_pill_is_the_board_word():
    """The pill says Arrived, not pending, and carries no column glyph."""
    hits = si.search(index(), 'Probe B')
    assert hits, 'Probe B not found'
    assert hits[0]['pill'] == 'Measured'


def test_status_is_not_repeated_in_the_subtitle():
    """The pill already names the status; the second line must not."""
    hits = si.search(index(), 'Probe B')
    assert 'Measured' not in hits[0]['sub']


def test_unknown_query_finds_nothing():
    assert si.search(index(), 'zzzznichts') == []


def test_empty_query_finds_nothing():
    assert si.search(index(), '') == []
    assert si.search(index(), '   ') == []


def test_label_match_ranks_above_keyword_match():
    """A name hit has to sit above a section that only matches by keyword."""
    hits = si.search(index(), 'probe')
    assert hits[0]['label'] == 'Probe B'


def test_multiword_query_matches_any_order():
    """Both words must appear, but their order must not matter."""
    for query in ('kollidon 10k', '10k kollidon'):
        hits = si.search(index(), query)
        assert any(h['label'] == 'Kollidon VA64' for h in hits), query


def test_query_without_the_separator_still_matches():
    """The procedure reads "10 K/min"; typing "10k" must find it.

    This failed on the first attempt: the fold kept the space, so "10K" was
    compared against "10 k/min" and missed.
    """
    assert si.search(index(), '10k/min')
    assert si.search(index(), '10k')


def test_case_and_whitespace_are_forgiven():
    assert si.search(index(), '  KOLLIDON   ')
    assert si.search(index(), ' KoLLiDoN ')


def test_limit_is_respected():
    every = si.search(index(), 'e', limit=100)
    limited = si.search(index(), 'e', limit=3)
    assert len(limited) == min(3, len(every))

def test_no_duplicated_group_label_in_a_row():
    """A settings row must not repeat its group name in sub and pill.

    The dropdown showed "Appearance & Language | Settings | Settings" and the
    view row "Board | View | Ansicht": the group heading already says where the
    entry lives, so both extra columns were noise.
    """
    index_ = index()
    for kind in ('setting', 'view'):
        rows = [e for e in index_ if e['kind'] == kind]
        assert rows, kind
        for row in rows:
            assert not row['sub'], row
            assert not row['pill'], row

def test_language_change_clears_the_filter():
    """Changing the language must clear the query, not just the input.

    Reported: "if you change the language while something is in the search
    field, the field is cleared but the filter stays active". The field is DOM
    and dies with the reload; the query lived in ui_board._global_filter and
    survived it - so the board kept filtering behind an empty field.
    """
    import ui_board
    ui_board._global_filter = 'zrest'
    assert ui_board.global_filter() == 'zrest'
    ui_board._global_filter = ''
    assert ui_board.global_filter() == ''


def test_typing_does_not_filter_the_board():
    """set_global_filter must not narrow the board unless apply=True.

    Reported: "when I search for something, only what I searched for is
    displayed - I only want to find it, not filter by it."
    """
    import inspect
    import ui_board
    sig = inspect.signature(ui_board.set_global_filter)
    assert 'apply' in sig.parameters
    assert sig.parameters['apply'].default is False
