"""Checks for the admin/operator split (roles.py).

The question these answer: can an operator reach anything that grants access,
and does a hand-made request get refused even though no button was shown.

Run:  python check_roles.py
"""

import os
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="roles-check-")
os.environ["TGA_CONFIG_DIR"] = TMP
sys.path.insert(0, BASE)

PASS, FAIL = [], []


def _eq(value, expected, msg=""):
    assert value == expected, f"{value!r} != {expected!r} {msg}"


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


import roles  # noqa: E402

ADMIN_USER = {"user_id": "41875c3d-785d-4c2f-a7f5-1c81e6290276",
              "username": "kolja", "name": "Kolja Knodel",
              "email": "kolja.knodel@tum.de"}
LUCA = {"user_id": "5cae2963-413d-41f3-a73b-41abf2709f12",
        "username": "luca.reichert", "name": "Luca Reichert"}
STRANGER = {"user_id": "00000000-0000-0000-0000-000000000000",
            "username": "stranger", "name": "Stranger"}

from notify import settings as settings_mod  # noqa: E402

settings_mod.save_settings({"admins": ["kolja.knodel@tum.de",
                                       "41875c3d-785d-4c2f-a7f5-1c81e6290276"]})

print("1. who gets which role")
check("an admin is recognised", lambda: _eq(roles.role_for(ADMIN_USER), roles.ADMIN))
check("no user -> no role", lambda: _eq(roles.role_for(None), None))
check("a stranger without group membership gets nothing",
      lambda: _eq(roles.role_for(STRANGER, token=None), None))


def test_admin_wins_over_operator():
    """An admin in the operator group must keep the wider role.

    Faked at the group lookup: the real one needs NOMAD. The point is the
    precedence, not the fetch.
    """
    original = roles._operator_ids
    roles._operator_ids = lambda token: frozenset({ADMIN_USER["user_id"].lower()})
    try:
        assert roles.role_for(ADMIN_USER, "any-token") == roles.ADMIN, \
            "admin was demoted to operator"
    finally:
        roles._operator_ids = original


check("admin is not demoted by group membership", test_admin_wins_over_operator)


def test_unreachable_nomad_grants_nothing():
    """A failing identity lookup must never hand out a role."""
    original = roles._operator_ids
    roles._operator_ids = lambda token: frozenset()
    try:
        assert roles.role_for(LUCA, "token") is None, "role granted without lookup"
    finally:
        roles._operator_ids = original


check("an unreachable group lookup grants nothing", test_unreachable_nomad_grants_nothing)

print("\n2. what each role may do")


def test_capabilities():
    assert roles.can(roles.ADMIN, "settings.mail"), "admin cannot change mail"
    assert roles.can(roles.ADMIN, "access.tokens"), "admin cannot issue tokens"
    assert roles.can(roles.ADMIN, "access.admins"), "admin cannot edit admins"
    assert not roles.can(roles.OPERATOR, "settings.mail"), "operator can change mail!"
    assert not roles.can(roles.OPERATOR, "access.tokens"), "operator can issue tokens!"
    assert not roles.can(roles.OPERATOR, "access.admins"), "operator can edit admins!"
    assert not roles.can(roles.OPERATOR, "access.sso"), "operator can release SSO!"
    assert roles.can(roles.OPERATOR, "dropoff.manage"), "operator cannot do the photos"
    assert roles.can(roles.OPERATOR, "settings.recipients"), "operator cannot edit recipients"
    assert roles.can(roles.OPERATOR, "queue.manage"), "operator cannot work the queue"


check("the line sits at 'grants access'", test_capabilities)


def test_unknown_capability_is_closed():
    assert not roles.can(roles.OPERATOR, "settings.something_new"), \
        "an unknown capability defaulted to open"
    assert roles.can(roles.ADMIN, "settings.something_new"), \
        "admin was locked out of an unknown capability"


check("an unknown capability is closed by default", test_unknown_capability_is_closed)

print("\n3. the write paths refuse, even when the button was never shown")


def test_operator_patch_refused():
    for patch, what in (
        ({"mail": {"host": "evil.example"}}, "SMTP"),
        ({"elabftw": {"api_key": "x"}}, "API key"),
        ({"admins": ["me"]}, "admin list"),
        ({"operators": ["me"]}, "operator list"),
        ({"tokens": {"t": 1}}, "tokens"),
    ):
        try:
            roles.check_patch(roles.OPERATOR, patch)
        except roles.NotAllowed:
            continue
        raise AssertionError(f"operator could change {what}")


check("an operator patch for access settings is refused", test_operator_patch_refused)


def test_operator_patch_allowed():
    roles.check_patch(roles.OPERATOR, {"recipients": {"drop_off": "Room 1"}})
    roles.check_patch(roles.OPERATOR, {"notifications": {"results_ready_user": False}})


check("an operator may change operating settings", test_operator_patch_allowed)


def test_mixed_patch_refused():
    """One allowed key must not smuggle an admin key through."""
    try:
        roles.check_patch(roles.OPERATOR, {"recipients": {"drop_off": "X"},
                                           "mail": {"password": "stolen"}})
    except roles.NotAllowed:
        return
    raise AssertionError("a mixed patch was accepted")


check("a mixed patch is refused as a whole", test_mixed_patch_refused)


def test_admin_patch_allowed():
    roles.check_patch(roles.ADMIN, {"mail": {"host": "smtp.example"}, "admins": ["a"],
                                    "recipients": {"drop_off": "x"}})


check("an admin may change everything", test_admin_patch_allowed)


def test_no_role_nothing():
    for role in (None, ""):
        try:
            roles.check_patch(role, {"recipients": {"drop_off": "x"}})
        except roles.NotAllowed:
            continue
        raise AssertionError(f"role {role!r} could write settings")


check("no role can write nothing at all", test_no_role_nothing)


def test_unknown_section_falls_to_admin():
    try:
        roles.check_patch(roles.OPERATOR, {"brand_new_block": {"x": 1}})
    except roles.NotAllowed:
        return
    raise AssertionError("an unknown settings block was writable by an operator")


check("an unknown settings block stays admin-only", test_unknown_section_falls_to_admin)

print()
print(f"ERGEBNIS: {len(PASS)} bestanden, {len(FAIL)} fehlgeschlagen")
if FAIL:
    for name, err in FAIL:
        print(f"  - {name}: {err}")
    sys.exit(1)
shutil.rmtree(TMP, ignore_errors=True)
print("ALLE ROLLEN-CHECKS BESTANDEN")
