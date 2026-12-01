"""Who may do what: TGA administrators and the operator group.

Two different things look similar from the outside and are deliberately kept
apart here:

* **TGA administrators** - they may open the admin page. That list lives in the
  form's settings and is matched against the NOMAD identity (see
  ``notify.settings.is_admin``). Nothing in NOMAD knows about it, so the form has
  to maintain it itself; before this module the only way in was editing
  ``/data/settings.json`` by hand.

* **Operators** - they may work the instrument. This is a NOMAD user group, and
  it is what gives an operator access to every request: the form adds the group
  as a co-author of each upload it creates, so every member can see and write it
  without anyone holding a master token. Membership is maintained through
  NOMAD's own API (``POST /groups/{id}/edit``), which is why it needs the
  ``groups:write`` scope - a browser session has all scopes, an operator's
  access token does not.

Both paths go through NOMAD for identity: a user is picked from a search, never
typed in. A typo in an admin list would silently grant nothing (or, worse, match
a stranger), and a typo in a group can never be fixed by the person affected.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import nomad_api
from notify import settings as settings_mod

# Ownership of the operator group is by id, and an id also survives a rename of
# the group. Resolved by name at runtime so a re-created group still works.
OPERATOR_GROUP_NAME = 'tga-operators'
OPERATOR_GROUP_ID = 'tga-operators-6a7ae5e4cec5e87bf39df8a3'

ADMIN_KEY = 'admins'


def _fail(reason: str) -> Dict[str, Any]:
    return {'ok': False, 'reason': reason}


# ── Administrators (form settings) ──────────────────────────────────────────

def admins() -> List[str]:
    """The configured admin identities, as stored."""
    return list(settings_mod.load_settings().get(ADMIN_KEY) or [])


def is_admin_identity(identity: str) -> bool:
    target = settings_mod._norm_identity(identity)
    return any(settings_mod._norm_identity(a) == target for a in admins())


def add_admin(identity: str) -> Dict[str, Any]:
    """Add one identity to the admin list.

    Idempotent: adding the same person twice must not create a second entry with
    a different spelling, or the list becomes unreadable and removing them
    becomes guesswork.
    """
    identity = (identity or '').strip()
    if not identity:
        return _fail('an identity is required')
    if is_admin_identity(identity):
        return {'ok': True, 'reason': 'already an administrator', 'changed': False}
    updated = admins() + [identity]
    settings_mod.save_settings({ADMIN_KEY: updated})
    return {'ok': True, 'changed': True, 'admins': updated}


def remove_admin(identity: str) -> Dict[str, Any]:
    target = settings_mod._norm_identity(identity)
    before = admins()
    updated = [a for a in before if settings_mod._norm_identity(a) != target]
    if len(updated) == len(before):
        return _fail('not in the list')
    if not updated:
        # An empty list locks everybody out of the admin page - and the way back
        # in is editing the file on the server. Refuse instead.
        return _fail('the last administrator cannot be removed')
    settings_mod.save_settings({ADMIN_KEY: updated})
    return {'ok': True, 'changed': True, 'admins': updated}


# ── Users (NOMAD) ───────────────────────────────────────────────────────────

def search_users(token: str, prefix: str) -> List[Dict[str, str]]:
    """Find NOMAD users by name/username prefix.

    Also returns an exact hit when the input is a full user id or a username -
    which is what an administrator usually has at hand from a mail or an entry.
    """
    prefix = (prefix or '').strip()
    if not prefix:
        return []
    rows: List[Dict[str, str]] = []
    seen = set()

    def _add(user: Dict[str, Any]) -> None:
        uid = str(user.get('user_id') or '')
        if not uid or uid in seen:
            return
        seen.add(uid)
        rows.append({
            'user_id': uid,
            'name': str(user.get('name') or user.get('username') or uid),
            'username': str(user.get('username') or ''),
            'email': str(user.get('email') or ''),
        })

    status, data = nomad_api.api_json('GET', '/users?prefix=' +
                                      nomad_api_quote(prefix), token)
    if status == 200:
        for user in _extract(data):
            _add(user)
    # Exact lookups in case the prefix search found nothing (a bare uuid, or a
    # username the search index does not cover).
    if not rows:
        for query in (f'/users?user_id={nomad_api_quote(prefix)}',
                      f'/users?username={nomad_api_quote(prefix)}'):
            status, data = nomad_api.api_json('GET', query, token)
            if status == 200:
                for user in _extract(data):
                    _add(user)
    return rows


def nomad_api_quote(value: str) -> str:
    import urllib.parse
    return urllib.parse.quote(str(value or ''), safe='')


def _extract(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, dict):
        rows = data.get('data')
        if isinstance(rows, list):
            return [r for r in rows if isinstance(r, dict)]
    return []


# ── Operator group (NOMAD) ──────────────────────────────────────────────────

def operator_group(token: str) -> Optional[Dict[str, Any]]:
    """The operator group with its members, or None when NOMAD cannot answer."""
    status, data = nomad_api.api_json('GET', '/groups', token)
    if status != 200:
        return None
    groups = _extract(data)
    for group in groups:
        if group.get('group_name') == OPERATOR_GROUP_NAME \
                or group.get('group_id') == OPERATOR_GROUP_ID:
            return group
    return None


def group_members(token: str) -> List[Dict[str, str]]:
    """Members of the operator group. Only ids are stored, so names are resolved."""
    group = operator_group(token)
    if not group:
        return []
    rows = []
    for info in (group.get('members_info') or []):
        uid = str(info.get('user_id') or '')
        if not uid:
            continue
        name = username = ''
        status, data = nomad_api.api_json('GET', f'/users/{nomad_api_quote(uid)}', token)
        if status == 200 and isinstance(data, dict):
            name = str(data.get('name') or '')
            username = str(data.get('username') or '')
        rows.append({'user_id': uid, 'name': name or uid[:8],
                     'username': username, 'role': str(info.get('role') or '')})
    rows.sort(key=lambda r: r['name'].lower())
    return rows


def _write_members(token: str, user_ids: List[str]) -> Dict[str, Any]:
    """Replace the member list of the operator group.

    NOMAD's API wants ``members`` and derives ``members_info`` (owner/maintainer/
    member) itself - see POST /groups/{group_id}/edit. Sending members_info
    directly is rejected, so the owner role is preserved by keeping the old list
    order: the API keeps existing roles for ids it already knows.
    """
    group = operator_group(token)
    group_id = (group or {}).get('group_id') or OPERATOR_GROUP_ID
    status, data = nomad_api.api_json(
        'POST', f'/groups/{group_id}/edit', token, {'members': list(user_ids)})
    if status in (200, 201):
        return {'ok': True}
    detail = ''
    if isinstance(data, dict):
        detail = str(data.get('detail') or data.get('message') or '')
    elif data is not None:
        detail = str(data)[:200]
    if status == 403:
        return _fail('NOMAD refused: this account may not edit groups '
                     '(needs groups:write, or ownership of the group)')
    return _fail(f'NOMAD answered {status}{": " + detail if detail else ""}')


def add_operator(token: str, user_id: str) -> Dict[str, Any]:
    user_id = (user_id or '').strip()
    if not user_id:
        return _fail('a user id is required')
    group = operator_group(token)
    if group is None:
        return _fail('the operator group could not be read (needs groups:read)')
    current = [str(i.get('user_id')) for i in (group.get('members_info') or [])]
    if user_id in current:
        return {'ok': True, 'changed': False, 'reason': 'already an operator'}
    return _write_members(token, current + [user_id])


def remove_operator(token: str, user_id: str) -> Dict[str, Any]:
    user_id = (user_id or '').strip()
    group = operator_group(token)
    if group is None:
        return _fail('the operator group could not be read (needs groups:read)')
    current = [str(i.get('user_id')) for i in (group.get('members_info') or [])]
    if user_id not in current:
        return _fail('not a member')
    if len(current) <= 1:
        # The group must keep at least one member: an empty group would make the
        # form's co-author step fail for every new request, and requests would
        # silently become invisible to the instrument.
        return _fail('the last operator cannot be removed')
    return _write_members(token, [u for u in current if u != user_id])
