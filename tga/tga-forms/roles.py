"""Who may do what, in one place.

Two roles exist and they are deliberately not the same kind of thing:

* **admin** - listed in the form's ``admins`` setting. May change everything,
  including the things that grant access: the mail account, the API keys, the
  operator tokens, the admin list itself and who is released for SSO.
* **operator** - a member of the NOMAD group ``tga-operators``. May run the
  instrument and prepare the hand-in material, but must not be able to hand
  itself more access.

The line between them is not "important vs unimportant", it is *can this action
give somebody access?* Reconfiguring the drop-off photos cannot. Issuing a token,
editing the SMTP account or adding an admin can - so those stay with admin.

Membership is read from NOMAD on every request rather than cached: removing
somebody from the group then takes effect immediately, without anyone touching
these settings. A normal operator's own token can read ``/groups`` (verified on
the live instance), so no admin token is needed for the check.

Enforcement happens in ``require``, called from every write path. Hiding a panel
in the UI is not a permission - a hand-made request would still pass.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

ADMIN = "admin"
OPERATOR = "operator"

# Capability -> the roles that may exercise it. Everything not listed here is
# admin-only, so a new feature is closed until somebody decides otherwise.
CAPABILITIES: Dict[str, frozenset] = {
    # day-to-day work on the instrument and its material
    "dropoff.manage": frozenset({OPERATOR, ADMIN}),
    "settings.recipients": frozenset({OPERATOR, ADMIN}),
    "settings.notifications": frozenset({OPERATOR, ADMIN}),
    "queue.manage": frozenset({OPERATOR, ADMIN}),
    "requests.read": frozenset({OPERATOR, ADMIN}),
    "audit.read": frozenset({OPERATOR, ADMIN}),
    # anything that grants or configures access
    "settings.mail": frozenset({ADMIN}),
    "settings.secrets": frozenset({ADMIN}),
    "settings.general": frozenset({ADMIN}),
    "access.tokens": frozenset({ADMIN}),
    "access.admins": frozenset({ADMIN}),
    "access.operators": frozenset({ADMIN}),
    "access.sso": frozenset({ADMIN}),
}

# Which settings section may be written under which capability. A patch that
# touches a key not listed here is refused, so a new settings block cannot be
# written by an operator just because nobody remembered to hide its panel.
SECTION_CAPABILITY: Dict[str, str] = {
    "recipients": "settings.recipients",
    "notifications": "settings.notifications",
    "mail": "settings.mail",
    "elabftw": "settings.secrets",
    "links": "settings.general",
    "admins": "access.admins",
    "operators": "access.operators",
    "tokens": "access.tokens",
}


class NotAllowed(PermissionError):
    """Raised when a role tries something outside its capabilities."""


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _operator_ids(token: Optional[str]) -> frozenset:
    """Members of the operator group, as user ids.

    Returns an empty set when NOMAD cannot answer: an unreachable identity
    provider must never *grant* a role, only fail to grant it.
    """
    if not token:
        return frozenset()
    try:
        import access
        group = access.operator_group(token)
    except Exception:  # noqa: BLE001 - a broken lookup is not an authorisation
        return frozenset()
    if not group:
        return frozenset()
    members = group.get("members") or []
    ids = set()
    for entry in members:
        if isinstance(entry, dict):
            uid = entry.get("user_id")
        else:
            uid = entry
        if uid:
            ids.add(_norm(uid))
    return frozenset(ids)


def role_for(user: Optional[Dict[str, Any]], token: Optional[str] = None) -> Optional[str]:
    """The role of this user, or None when they have neither.

    Admin is checked first: an admin who is also in the operator group keeps the
    wider role, otherwise adding somebody to the group would silently demote
    them.
    """
    if not user:
        return None
    try:
        from notify import settings as settings_mod
        if settings_mod.is_admin(user):
            return ADMIN
    except Exception:  # noqa: BLE001
        pass
    uid = _norm(user.get("user_id") or user.get("sub") or user.get("user"))
    if uid and uid in _operator_ids(token):
        return OPERATOR
    return None


def can(role: Optional[str], capability: str) -> bool:
    if not role:
        return False
    allowed = CAPABILITIES.get(capability)
    if allowed is None:
        return role == ADMIN          # unknown capability: closed, admin only
    return role in allowed


def require(role: Optional[str], capability: str) -> None:
    """Raise NotAllowed unless the role holds this capability.

    Called from the write paths themselves, not from the page that renders the
    form: a request can be sent by hand, and the answer must not depend on which
    buttons the sender was shown.
    """
    if not can(role, capability):
        raise NotAllowed(
            f"This action needs the '{capability}' permission, which the "
            f"{role or 'unknown'} role does not have.")


def sections_for(patch: Dict[str, Any]) -> Dict[str, str]:
    """The capability each top-level key of a settings patch requires."""
    out = {}
    for key in (patch or {}):
        out[key] = SECTION_CAPABILITY.get(key, "access.admins")
    return out


def check_patch(role: Optional[str], patch: Dict[str, Any]) -> None:
    """Refuse a settings patch that touches anything outside the role.

    Checks every key in the patch, so a caller cannot slip an admin field in
    alongside an allowed one.
    """
    for key, capability in sections_for(patch).items():
        if not can(role, capability):
            raise NotAllowed(
                f"Changing '{key}' needs the '{capability}' permission, which the "
                f"{role or 'unknown'} role does not have.")
