"""The segment rules, shared with the .tprc builder.

The form and the server must agree on what a valid program is. They used to have
two copies: the form checked `end_temp`/`rate`/`duration_min` its own way, the
builder checked them again (and more strictly - negative values, mass-flow
segments). A request could pass the form and fail on the server, which surfaces
as a broken measurement request after submitting.

This module loads the builder's own validator instead of restating the rules.
If the plugin folder is not importable (the form container does not ship it), it
falls back to a small copy and says so, so the page still works - but the tests
compare both paths to keep them equal.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List

def _candidate_dirs() -> List[Path]:
    """Where the builder could live, most specific first.

    In the form image the file sits at /app/segments_check.py, so walking up
    three levels raises IndexError - hence the guarded lookup. A local checkout
    has it at <repo>/tga/tga-forms/segments_check.py with the builder next door
    in <repo>/nomad/plugins.
    """
    here = Path(__file__).resolve().parent
    dirs = [Path('/app/plugins')]
    for up in (2, 1, 3):
        try:
            dirs.append(here.parents[up - 1] / 'nomad' / 'plugins')
        except IndexError:
            continue
    return dirs


_BUILDER_DIR = next((d for d in _candidate_dirs() if d.is_dir()), Path('/app/plugins'))


def _load_builder_validator():
    """The real `_validate_segments`, or None when the builder is not present."""
    if not (_BUILDER_DIR / 'tprc_builder.py').exists():
        return None
    added = str(_BUILDER_DIR) not in sys.path
    if added:
        sys.path.insert(0, str(_BUILDER_DIR))
    try:
        from tprc_builder import _validate_segments
        return _validate_segments
    except Exception:
        return None


_VALIDATE = _load_builder_validator()

BUILDER_PRESENT = _VALIDATE is not None


def _fallback(segments: List[Dict]) -> List[str]:
    """Same rules as the builder, for when it cannot be imported.

    Kept deliberately small and identical in wording to the builder's messages,
    so a user never sees two different explanations for one problem.
    """
    problems: List[str] = []
    for i, seg in enumerate(segments):
        label = f"Segment {i + 1} ({seg.get('type') or 'Ramp'})"
        seg_type = (seg.get('type') or 'Ramp').lower()
        if seg_type == 'ramp':
            if seg.get('end_temp') is None:
                problems.append(f'{label} is missing end_temp')
            if seg.get('rate') is None:
                problems.append(f'{label} is missing rate')
        elif seg_type == 'isothermal':
            if seg.get('duration_min') is None:
                problems.append(f'{label} is missing duration_min')
        elif seg_type in ('mass_flow', 'balance_flow'):
            if seg.get('flow_rate') is None:
                problems.append(f'{label} is missing flow_rate')
        if seg_type == 'ramp':
            # end_temp may legitimately be below zero, but not below absolute zero
            end = seg.get('end_temp')
            if end is not None and end < -273.15:
                problems.append(f'{label} has an end_temp below absolute zero ({end})')
        for field in ('rate', 'duration_min', 'flow_rate'):
            value = seg.get(field)
            if value is not None and value < 0:
                if field == 'rate':
                    # same sentence as the builder's, so a user never sees two
                    # different explanations for one problem
                    problems.append(f'{label} has a negative rate ({value}) - enter '
                                    'it as a positive magnitude')
                else:
                    problems.append(f'{label} has a negative {field} ({value})')
    return problems


def preflight_segments(segments: List[Dict]) -> List[str]:
    """Everything that would stop the .tprc from being built (empty = fine)."""
    if _VALIDATE is not None:
        try:
            return list(_VALIDATE(segments))
        except Exception as e:                  # noqa: BLE001
            return [f'Could not check the segments: {e}']
    return _fallback(segments)
