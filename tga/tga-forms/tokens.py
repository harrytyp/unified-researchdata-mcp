"""Create personal access tokens for the operator PCs from the admin page.

Why direct mongo writes and not ``POST /auth/pats``: that route mints only for
the caller and needs ``tokens:create`` from a real Keycloak session, which a
browser cookie on this form can never provide (established 2026-11-30 against
the live oasis). The tokens themselves, however, are just documents in
``nomad_oasis_v1.personal_access_tokens``:

    _id            ObjectId
    user_id        string (uuid, must exist - a token for a missing user is dead)
    name           label, shown in the admin list and in the app
    token_digest   sha256 hex of the raw value
    scopes         list of scope strings
    revoked        bool
    expired_at     Date (ISO in, datetime out)
    created_at, updated_at, last_used_at   Date
    description    optional

The raw value is ``nomad_pat_`` + ``secrets.token_urlsafe(32)`` and exists only
in the return value of :func:`create_token` - it is never stored, so it can only
be shown once, right after creation.

Access is read/write ONLY from this admin page; the form itself never touches
tokens. The functions here do no permission checks of their own - the caller
must have called ``notify.settings.is_admin`` first.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import secrets
from typing import Any, Dict, List, Optional

import os

# The same set the operator app needs; anything else only on explicit request.
OPERATOR_SCOPES = [
    # users:read is what /users/me needs - without it the operator sign-in cannot
    # confirm who the browser cookie belongs to and would have to trust a
    # client-side JWT payload that anybody can forge.
    'users:read',
    'uploads:read',
    'uploads:write',
    'uploads:process',
    'entries:read',
    'entries:write',
    'schemas:read',
    'metainfo:read',
    'info:read',
]

ALLOWED_SCOPES = set(OPERATOR_SCOPES) | {
    'entries:delete',
    'materials:read',
    'materials:write',
    'datasets:read',
    'datasets:write',
    'groups:read',
    # groups:write is what the admin page needs to add an operator to the
    # tga-operators group. It is NOT in OPERATOR_SCOPES on purpose: an operator
    # token must not be able to change its own group.
    'groups:write',
    'users:read',
}

PAT_PREFIX = 'nomad_pat_'


def _client():
    """A pymongo collection, or None when pymongo/mongo is not reachable.

    Imported lazily: the form runs without pymongo today, and a missing driver
    must not break the whole admin page - the token panel just reports that it
    is unavailable.
    """
    try:
        from pymongo import MongoClient
    except Exception:
        return None
    url = os.environ.get('TGA_MONGO_URL', 'mongodb://mongo:27017')
    db = os.environ.get('TGA_MONGO_DB', 'nomad_oasis_v1')
    try:
        client = MongoClient(url, serverSelectionTimeoutMS=4000)
        client.admin.command('ping')
    except Exception:
        return None
    return client[db]['personal_access_tokens']


def available() -> bool:
    """Is the token panel usable here (driver present, database reachable)?"""
    return _client() is not None


def hash_token(raw: str) -> str:
    """Identical to nomad.auth.tokens._hash_token - sha256 hex of the raw value."""
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def normalise_scopes(raw: Optional[str]) -> List[str]:
    """Comma or space separated scope list, validated against the known set.

    A typo has to fail here: a token minted with a wrong scope works until the
    one request that needs it fails - in the lab, not in the browser.
    """
    if not raw:
        return list(OPERATOR_SCOPES)
    parts = [p.strip() for p in str(raw).replace(',', ' ').split() if p.strip()]
    unknown = [p for p in parts if p not in ALLOWED_SCOPES]
    if unknown:
        raise ValueError(f"unknown scope(s): {', '.join(unknown)}")
    return parts


def create_token(user_id: str, name: str, scopes: Optional[List[str]] = None,
                 expires_in_days: int = 365,
                 description: str = '', rotate: bool = False) -> Dict[str, Any]:
    """Create one token and return it with its raw value (shown once).

    Returns ``{'ok': True, 'raw': ..., 'id': ..., 'name': ...}`` or
    ``{'ok': False, 'reason': ...}``. Never raises for the ordinary failures -
    the admin page shows the reason instead of a traceback.
    """
    col = _client()
    if col is None:
        return {'ok': False, 'reason': 'database not reachable from this container'}
    user_id = (user_id or '').strip()
    name = (name or '').strip()
    if not user_id:
        return {'ok': False, 'reason': 'a NOMAD user id is required'}
    if not name:
        return {'ok': False, 'reason': 'a name for the token is required'}
    if not 0 < int(expires_in_days or 0) <= 3650:
        return {'ok': False, 'reason': 'lifetime must be between 1 and 3650 days'}
    try:
        scopes = scopes or list(OPERATOR_SCOPES)
        unknown = [s for s in scopes if s not in ALLOWED_SCOPES]
        if unknown:
            return {'ok': False, 'reason': f"unknown scope(s): {', '.join(unknown)}"}
        # Two tokens with the same name are almost always a mistake (a double
        # click or a forgotten token) and make the list unreadable.
        #
        # rotate=True is the operator sign-in: the app stores the raw token and
        # cannot remember an older one, so signing in again MUST replace it - the
        # raw value of the old token is unrecoverable and revoking it costs
        # nothing, while refusing would lock the operator out of their own app.
        existing = col.find_one({'user_id': user_id, 'name': name, 'revoked': False})
        if existing is not None:
            if not rotate:
                return {'ok': False,
                        'reason': f'an active token named "{name}" already '
                                  f'exists for this user'}
            col.update_one({'_id': existing['_id']},
                           {'$set': {'revoked': True,
                                     'updated_at': _dt.datetime.now(_dt.timezone.utc)}})
        raw = PAT_PREFIX + secrets.token_urlsafe(32)
        now = _dt.datetime.now(_dt.timezone.utc)
        doc = {
            'user_id': user_id,
            'name': name,
            'token_digest': hash_token(raw),
            'scopes': list(scopes),
            'revoked': False,
            'created_at': now,
            'updated_at': now,
            'expired_at': now + _dt.timedelta(days=int(expires_in_days)),
        }
        if description:
            doc['description'] = description
        res = col.insert_one(doc)
        return {'ok': True, 'raw': raw, 'id': str(res.inserted_id),
                'name': name, 'scopes': list(scopes),
                'expires_at': doc['expired_at'].isoformat()}
    except Exception as e:                     # noqa: BLE001 - report, never crash
        return {'ok': False, 'reason': f'{type(e).__name__}: {e}'}


def list_tokens(user_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    """Tokens without any secret: name, scopes, dates, revoked, last used."""
    col = _client()
    if col is None:
        return []
    query: Dict[str, Any] = {}
    if user_id:
        query['user_id'] = user_id.strip()
    out = []
    for d in col.find(query).sort('created_at', -1).limit(limit):
        out.append({
            'id': str(d.get('_id')),
            'user_id': d.get('user_id', ''),
            'name': d.get('name', ''),
            'scopes': d.get('scopes') or [],
            'revoked': bool(d.get('revoked')),
            'created_at': _iso(d.get('created_at')),
            'expired_at': _iso(d.get('expired_at')),
            'last_used_at': _iso(d.get('last_used_at')),
        })
    return out


def revoke_token(token_id: str) -> Dict[str, Any]:
    """Mark a token revoked. Irreversible on purpose - mint a new one instead."""
    col = _client()
    if col is None:
        return {'ok': False, 'reason': 'database not reachable'}
    try:
        now = _dt.datetime.now(_dt.timezone.utc)
        query = _id_query(token_id)
        res = col.update_one(query,
                             {'$set': {'revoked': True, 'revoked_at': now,
                                       'updated_at': now}})
        if res.matched_count == 0:
            return {'ok': False, 'reason': 'token not found'}
        return {'ok': True}
    except Exception as e:                     # noqa: BLE001
        return {'ok': False, 'reason': f'{type(e).__name__}: {e}'}


def _id_query(token_id: str) -> Dict[str, Any]:
    """Match the document id whether mongo gave us an ObjectId string or not.

    The admin page passes the id it got from :func:`list_tokens`, which is
    ``str(ObjectId)``. Converting back is what makes the write hit; the plain
    string fallback keeps it working with ids that were never ObjectIds.
    """
    try:
        from bson.objectid import ObjectId
        return {'_id': ObjectId(str(token_id))}
    except Exception:
        return {'_id': str(token_id)}


def _iso(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, _dt.datetime):
        return value.isoformat()[:16].replace('T', ' ')
    return str(value)[:16].replace('T', ' ')
