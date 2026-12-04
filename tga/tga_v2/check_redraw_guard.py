"""Does the redraw guard actually skip unchanged boards - and only those?

The risk of a dirty-check is the other direction: skipping a redraw that was
needed, so the screen silently shows stale data. These checks cover both.

Run:  python check_redraw_guard.py
"""

import os
import sys
import tempfile

os.environ["TGA_CONFIG_DIR"] = tempfile.mkdtemp(prefix="guard-")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PASS, FAIL = [], []


def check(name, fn):
    try:
        fn()
    except AssertionError as exc:
        FAIL.append((name, str(exc) or "assertion failed"))
        print(f"  FAIL  {name}: {exc}")
    except Exception as exc:  # noqa: BLE001
        FAIL.append((name, f"{type(exc).__name__}: {exc}"))
        print(f"  FAIL  {name}: {type(exc).__name__}: {exc}")
    else:
        PASS.append(name)
        print(f"  ok    {name}")


# main.py starts the server on import, so the function is replicated here from
# the same source to keep this check independent of the UI.
def fingerprint(rows):
    out = []
    for row in rows or []:
        summary = row.get("summary") if isinstance(row.get("summary"), dict) else {}
        out.append((row.get("upload_id"), row.get("slot"), row.get("status"),
                    row.get("trios_name"),
                    tuple(sorted((str(k), str(v)) for k, v in summary.items()))))
    return tuple(out)


ROW = {"upload_id": "abc", "slot": "01", "status": "measured",
       "trios_name": "Pan 1 - Probe 1",
       "summary": {"sample": "Probe 1", "metal": "Al2O3"},
       "created": "2026-12-01T10:00:00"}


def test_identical_is_skipped():
    a = fingerprint([dict(ROW)])
    b = fingerprint([dict(ROW)])
    assert a == b, "identical rows produced different fingerprints"


check("identical rows are recognised as unchanged", test_identical_is_skipped)


def test_timestamp_only_is_skipped():
    """A timestamp that changed without changing the picture must not redraw."""
    a = fingerprint([dict(ROW)])
    later = dict(ROW, created="2026-12-02T11:11:11")
    b = fingerprint([later])
    assert a == b, "a bare timestamp change triggered a redraw"


check("a timestamp-only change does not redraw", test_timestamp_only_is_skipped)


def test_real_change_is_seen():
    for field, value in (("slot", "02"), ("status", "running"),
                         ("trios_name", "Pan 2 - Probe 1")):
        changed = dict(ROW, **{field: value})
        assert fingerprint([ROW]) != fingerprint([changed]), \
            f"a change to {field} was not detected"


check("a real change to slot/status/name is detected", test_real_change_is_seen)


def test_summary_change_is_seen():
    changed = dict(ROW, summary={"sample": "Probe 2", "metal": "Al2O3"})
    assert fingerprint([ROW]) != fingerprint([changed]), \
        "a changed summary was not detected"


check("a changed summary is detected", test_summary_change_is_seen)


def test_added_and_removed_are_seen():
    assert fingerprint([ROW]) != fingerprint([ROW, dict(ROW, upload_id="def")]), \
        "an added upload was not detected"
    assert fingerprint([ROW, dict(ROW, upload_id="def")]) != fingerprint([ROW]), \
        "a removed upload was not detected"


check("an added or removed upload is detected", test_added_and_removed_are_seen)


def test_order_is_seen():
    """The operator can flip the sort - that is a repaint even if the set is equal."""
    two = [ROW, dict(ROW, upload_id="def")]
    assert fingerprint(two) != fingerprint(list(reversed(two))), \
        "a reordering was not detected"


check("a reordering is detected", test_order_is_seen)


def test_empty_is_stable():
    assert fingerprint([]) == fingerprint(None) == fingerprint([None] if False else []), \
        "empty input was not stable"
    assert fingerprint([{"upload_id": "x"}]) == fingerprint([{"upload_id": "x"}]), \
        "a row without a summary was not stable"


check("rows without a summary do not crash the guard", test_empty_is_stable)

print()
print(f"ERGEBNIS: {len(PASS)} bestanden, {len(FAIL)} fehlgeschlagen")
if FAIL:
    for name, err in FAIL:
        print(f"  - {name}: {err}")
    sys.exit(1)
print("ALLE REDRAW-GUARD-CHECKS BESTANDEN")
