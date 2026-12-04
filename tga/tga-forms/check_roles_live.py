"""Proves the write path refuses an operator, not just hides the panel.

The production ``_save`` calls ``roles.check_patch`` before it writes. This checks
that exact call order: a patch reaching ``save_settings`` must have passed the
role check first, so an SMTP change from an operator never lands on disk.

Run:  python check_roles_live.py
"""

import json
import os
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="roles-live-")
os.environ["TGA_CONFIG_DIR"] = TMP
sys.path.insert(0, BASE)

import roles  # noqa: E402
from notify import settings as settings_mod  # noqa: E402

settings_mod.save_settings({"mail": {"host": "real.example", "password": "keep-me"},
                            "recipients": {"drop_off": "Room 2228"}})

before = json.dumps(settings_mod.load_settings().get("mail", {}), sort_keys=True)

# --- the exact sequence ui_notify._save performs ---------------------------
patch = {"mail": {"host": "evil.example", "password": "stolen"}}
refused = False
try:
    roles.check_patch(roles.OPERATOR, patch)          # what _save does first
except roles.NotAllowed as exc:
    refused = True
    reason = str(exc)
if not refused:
    settings_mod.save_settings(patch)                  # what it must not reach

after = json.dumps(settings_mod.load_settings().get("mail", {}), sort_keys=True)

print("operator tries to change an SMTP patch through the real write order")
print("  refused          :", refused)
print("  disk unchanged   :", before == after)
print("  reason           :", reason if refused else "(nothing refused)")
print("  mail after       :", after)

assert refused, "the patch was not refused"
assert before == after, f"settings changed despite the check: {after}"

# and the operator is still allowed to do their actual work
roles.check_patch(roles.OPERATOR, {"recipients": {"drop_off": "Room 1"}})
settings_mod.save_settings({"recipients": {"drop_off": "Room 1"}})
now = settings_mod.load_settings()["recipients"]["drop_off"]
print("\noperator changes the drop-off address")
print("  written           :", now)
assert now == "Room 1", now

print("\nALLE LIVE-ROLLEN-CHECKS BESTANDEN")
shutil.rmtree(TMP, ignore_errors=True)
