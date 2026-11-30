"""Mint and list NOMAD personal access tokens from inside the app container.

Why this exists: NOMAD 1.4.2 has no GUI page for tokens, and the HTTP route does
not help either. ``POST /auth/pats`` mints only for the CALLER (``user_id`` is
taken from the session) and needs the ``tokens:create`` scope, which only a real
Keycloak session carries. A personal access token never carries it, and
``create_pat`` refuses PAT-on-PAT explicitly ("Personal access tokens are not
allowed to operate on PATs."). So every new operator PC needs a server-side call.

What this removes: pasting a python heredoc into ``docker exec`` every time, and
the old recipe's habit of writing the token to ``/tmp/pat.txt``.

Usage, where the NOMAD code lives (nomad/plugins is mounted at /app/plugins)::

    docker exec -it nomad_oasis_app python3 /app/plugins/pat_cli.py \
        --user <uuid> --name operator-lab-pc --expires-in-days 365
    docker exec -it nomad_oasis_app python3 /app/plugins/pat_cli.py \
        --user <uuid> --list

The token is printed ONCE to stdout and written nowhere. That is the point: if
nobody is watching the terminal, mint it again.
"""
from __future__ import annotations

import argparse
import sys
from typing import Iterable, List, Optional

# Scopes the operator app needs; extended only deliberately.
DEFAULT_SCOPES = [
    'uploads:read',
    'uploads:write',
    'uploads:process',
    'entries:read',
    'entries:write',
    'schemas:read',
    'metainfo:read',
    'info:read',
]

ALLOWED_SCOPES = set(DEFAULT_SCOPES) | {
    'entries:delete',
    'materials:read',
    'materials:write',
    'datasets:read',
    'datasets:write',
    'groups:read',
}


def parse_scopes(raw: Optional[str]) -> List[str]:
    """Comma or space separated scope list, validated against the known set.

    A typo must fail HERE: a token created with a wrong scope works until the
    one endpoint that needs it is called, which is in the lab, not in the shell.
    """
    if not raw:
        return list(DEFAULT_SCOPES)
    parts = [p.strip() for p in raw.replace(',', ' ').split() if p.strip()]
    unknown = [p for p in parts if p not in ALLOWED_SCOPES]
    if unknown:
        raise ValueError(f'unknown scope(s): {", ".join(unknown)}. '
                         f'Known: {", ".join(sorted(ALLOWED_SCOPES))}')
    return parts


def _mongo_ready() -> None:
    """Connect to mongo - create_pat needs it and fails cryptically without it."""
    from nomad.infrastructure import setup_mongo
    setup_mongo()


def cmd_create(user_id: str, name: str, scopes: Iterable[str],
               expires_in_days: int) -> int:
    """Mint one PAT. Prints it once; returns a process exit code."""
    _mongo_ready()
    from nomad.auth.tokens import PATMetadata, create_pat
    from nomad.datamodel import User

    user = User.get(user_id=user_id)
    if user is None:
        print(f'ERROR: no NOMAD user with id {user_id} on this oasis.', file=sys.stderr)
        print('A token for a missing user is created but unusable - every request '
              'with it is rejected.', file=sys.stderr)
        return 2

    try:
        result = create_pat(user_id=user_id,
                            metadata=PATMetadata(name=name, scopes=list(scopes)),
                            expires_in_days=expires_in_days)
    except ValueError as e:
        # The lifetime cap and the scope rules are what actually bites here, so
        # report them as a message instead of a traceback.
        print(f'ERROR: {e}', file=sys.stderr)
        return 2

    pat, raw = result.pat, result.raw_token
    expires = str(getattr(pat, 'expired_at', '') or '')[:10]
    print(f'user   : {user_id} ({getattr(user, "name", "") or "unnamed"})')
    print(f'name   : {name}')
    print(f'days   : {expires_in_days} (expires {expires})')
    print(f'scopes : {", ".join(sorted(getattr(pat, "scopes", []) or scopes))}')
    print()
    print(raw)
    print()
    print('This value is shown once and stored nowhere. Copy it into the')
    print('operator app now (Settings -> NOMAD access token).')
    return 0


def cmd_list(user_id: Optional[str]) -> int:
    """List a user's tokens without printing any token value."""
    if not user_id:
        print('ERROR: --user is required to list tokens', file=sys.stderr)
        return 2
    _mongo_ready()
    from nomad.auth.tokens import list_pat

    result = list_pat(user_id=user_id)
    items = list(getattr(result, 'data', []) or [])
    if not items:
        print(f'no personal access tokens for {user_id}')
        return 0
    print(f'{"name":<28} {"created":<12} {"expires":<12} {"revoked":<8} scopes')
    for t in items:
        print(f'{str(getattr(t, "name", ""))[:27]:<28} '
              f'{str(getattr(t, "created_at", ""))[:10]:<12} '
              f'{str(getattr(t, "expired_at", ""))[:10]:<12} '
              f'{str(bool(getattr(t, "revoked", False))):<8} '
              f'{", ".join(getattr(t, "scopes", []) or [])}')
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog='pat_cli',
        description='Mint or list NOMAD personal access tokens (inside the app container).')
    ap.add_argument('--user', help='NOMAD user id (uuid) the token belongs to')
    ap.add_argument('--name', default='operator', help='label for the token')
    ap.add_argument('--scopes', help='comma separated, default: the operator set')
    ap.add_argument('--expires-in-days', type=int, default=365)
    ap.add_argument('--list', action='store_true', help='list tokens instead of minting')
    args = ap.parse_args(argv)

    try:
        scopes = parse_scopes(args.scopes)
    except ValueError as e:
        print(f'ERROR: {e}', file=sys.stderr)
        return 2

    if args.list:
        return cmd_list(args.user)
    if not args.user:
        print('ERROR: --user is required to mint a token', file=sys.stderr)
        return 2
    return cmd_create(args.user, args.name, scopes, args.expires_in_days)


if __name__ == '__main__':
    sys.exit(main())
