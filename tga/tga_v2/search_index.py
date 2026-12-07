"""One search that covers the whole app, with results you can pick.

What was there before: the header field narrowed the board columns and the list,
and that was it. Typing "pan" found samples and nothing else - the settings
sections were not searchable at all, and there was no way to see what the query
matched before it silently emptied the board.

This module builds the flat list of things that can be found, and resolves a
picked entry to where it lives. The UI side (dropdown in the header) only
renders and dispatches; every rule about WHAT is findable sits here, so the
search cannot drift away from the app's actual sections.

Entry shape:
    {'kind': 'sample' | 'setting' | 'view',
     'label': text shown as the main line,
     'sub':   second line (id, section, status),
     'pill':  short right-hand tag,
     'target': payload the jump handler needs}

Nothing here touches the DOM or NiceGUI, so the matching is unit-testable.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional


# ── Settings sections ─────────────────────────────────────────────────
# (anchor class, i18n key of the card title, extra search words)
# The anchor class is put on the card in build_settings(); the jump handler
# scrolls to it. Keywords include the German and English words an operator is
# likely to type, because the UI language can be either.
SETTING_SECTIONS = [
    ('tga-set-appearance', 'appearance_lang',
     'dark mode dunkel sprache language theme theme aussehen'),
    ('tga-set-instrument', 'instrument',
     'pan positionen positions gas fluss flow flows stickstoff nitrogen '
     'measured letzte last slots reserviert reserved'),
    ('tga-set-nomad', 'nomad_conn',
     'nomad url pat token verbindung connection server'),
    ('tga-set-advanced', 'advanced',
     'experten expert erweitert debug demo fake'),
    ('tga-set-trios', 'trios_dirs',
     'trios ordner folder import export verzeichnis directory pfad path'),
    ('tga-set-operator', 'op_manage',
     'bediener operator anmelden login konto account abmelden sign out'),
    ('tga-set-updates', 'updates',
     'update aktualisierung version updater neu starten restart'),
]


def _fold(text: Any) -> str:
    """Lowercase and collapse whitespace, so matching is forgiving."""
    return ' '.join(str(text or '').lower().split())


def _squash(text: Any) -> str:
    """Lowercase, keep only letters and digits.

    A multi-word query has to survive the separators inside the data: the
    procedure reads "10 K/min", so somebody typing "10k" found nothing while
    "10 K" did. Squashing both sides turns them into the same token stream.
    """
    return ''.join(ch for ch in str(text or '').lower() if ch.isalnum())


def setting_entries(t) -> List[Dict[str, Any]]:
    """All settings sections as searchable entries.

    ``t`` is the translation function, so the label is in the operator's
    language. The keywords stay bilingual on purpose: somebody searching in
    German while the app runs in English should still find the section.
    """
    out = []
    for anchor, key, words in SETTING_SECTIONS:
        try:
            title = t(key)
        except Exception:                                    # noqa: BLE001
            title = key
        # No sub and no pill: the group heading above ("Settings") already says
        # where this lives, so repeating it in both columns produced rows that
        # read "Appearance & Language  Settings  Settings".
        out.append({
            'kind': 'setting',
            'label': str(title),
            'sub': '',
            'pill': '',
            'target': anchor,
            'haystack': _fold(f'{title} {key} {words} {anchor}'),
        })
    return out


def view_entries(t) -> List[Dict[str, Any]]:
    """The four tabs, so "log" jumps to the log."""
    out = []
    for key, words in [('tab_board', 'board kanban tafel'),
                       ('tab_list', 'list liste tabelle table'),
                       ('tab_settings', 'settings einstellungen options'),
                       ('tab_log', 'log protokoll konsole console')]:
        try:
            title = t(key)
        except Exception:                                    # noqa: BLE001
            title = key
        out.append({
            'kind': 'view',
            'label': str(title),
            'sub': '',
            'pill': '',
            'target': key,
            'haystack': _fold(f'{title} {key} {words}'),
        })
    return out


def sample_entries(uploads: Iterable[Dict[str, Any]],
                   status_of) -> List[Dict[str, Any]]:
    """Every upload as a searchable entry.

    ``status_of`` maps an upload row to its display status, so the result list
    can show where the sample currently sits ("Arrived", "Measured", ...).
    Matches on name, sample id, procedure, author, pan slot and status - the
    same fields the board filter uses, so a query that narrows the board also
    appears in the result list and vice versa.
    """
    out = []
    for r in uploads:
        uid = r.get('upload_id')
        if not uid:
            continue
        name = r.get('sample') or r.get('name') or uid
        sid = r.get('sample_id') or ''
        slot = r.get('slot')
        try:
            status = status_of(r) if status_of else ''
        except Exception:                                    # noqa: BLE001
            status = ''
        # The board label carries a glyph ("\u25cb Arrived", "\u25c9 Measured") so the
        # column runs at a glance. In a result row it is noise twice over - the
        # pill already sets the status apart - so keep the word only.
        status = ''.join(ch for ch in str(status)
                         if ch.isalnum() or ch in ' -_/()').strip()
        parts = [name, sid, r.get('procedure'), r.get('author'),
                 r.get('comments'), status,
                 f'pan {slot}' if slot else '', str(slot or '')]
        # Keep the separator-stripped form too, so a query typed without the
        # slash or space ("10k") still matches "10 K/min".
        parts.append(''.join(ch for ch in str(r.get('procedure') or '').lower()
                             if ch.isalnum()))
        out.append({
            'kind': 'sample',
            'label': str(name),
            # No status here: the pill right next to it already says Arrived or
            # Measured, and repeating it read as two different facts.
            'sub': ' · '.join(x for x in (str(sid), str(r.get('procedure') or ''))
                              if x and x != 'None'),
            'pill': str(status) if status else '',
            'target': str(uid),
            'haystack': _fold(' '.join(str(p) for p in parts if p)),
        })
    return out


def build_index(t, uploads, status_of) -> List[Dict[str, Any]]:
    """Everything findable, in the order the dropdown shows it."""
    return view_entries(t) + setting_entries(t) + sample_entries(uploads, status_of)


def search(index: List[Dict[str, Any]], query: str,
           limit: int = 8) -> List[Dict[str, Any]]:
    """Filter the index, best matches first.

    Ranking is deliberately simple and explainable: an entry whose label starts
    with the query wins over one that merely contains it, which wins over one
    that only matches in its keyword haystack. Ties keep the index order, so
    the list is stable while typing instead of jumping around.
    """
    needle = _fold(query)
    if not needle:
        return []

    scored = []
    for pos, entry in enumerate(index):
        label = _fold(entry.get('label'))
        hay = entry.get('haystack') or label
        squashed = _squash(hay)
        squashed_needle = _squash(needle)
        if label.startswith(needle):
            score = 0
        elif needle in label:
            score = 1
        elif needle in hay:
            score = 2
        elif squashed_needle and squashed_needle in squashed:
            score = 3
        else:
            # Every word of the query must appear somewhere - so "pan 6" and
            # "6 pan" both find the same sample, and a two-word query cannot
            # explode into unrelated single-word hits (the old board filter
            # compared the whole string and found nothing in that case).
            words = needle.split()
            if len(words) > 1 and all(w in hay for w in words):
                score = 4
            else:
                continue
        scored.append((score, pos, entry))

    scored.sort(key=lambda item: (item[0], item[1]))
    return [entry for _, _, entry in scored[:limit]]


GROUP_KEYS = {'view': 'search_group_views', 'setting': 'search_group_settings',
              'sample': 'search_group_samples'}


def group_label(kind: str, t=None) -> str:
    """Heading of a result group, in the operator's language.

    Hard-coded German headings in an English UI were a real defect: the
    dropdown said "PROBEN" while the header said "Sample, pan, requester".
    """
    key = GROUP_KEYS.get(kind)
    if key and t is not None:
        try:
            return str(t(key))
        except Exception:                                # noqa: BLE001
            pass
    return {'view': 'All areas', 'setting': 'Settings',
            'sample': 'Samples'}.get(kind, kind)


KIND_ORDER = ('view', 'setting', 'sample')
