"""Operator identity comes from NOMAD, not from a PIN.

What was there before: a local roster with a name and a hashed 4-digit PIN. It
was built as a stopgap because this oasis could not resolve a user name at all
(DIT-277: its Keycloak points at the nomad-lab.eu realm). But a PIN that anyone
can pick from a list proves nothing - it labelled a comment without identifying
anybody.

Now the operator signs in to NOMAD in a browser window. The TGA form (same
origin as the NOMAD GUI) reads the resulting cookie, mints a personal access
token for exactly that user and hands it to the app. The app verifies the token
against NOMAD and works as that user, so every comment, every upload and every
NOMAD entry carries the real account.

This module keeps the reading/writing in one place so the gate, the header and
the comment writer cannot disagree about who is signed in.
"""
from __future__ import annotations

from typing import Any, Dict, Optional


def account(cfg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The verified NOMAD account of this installation, or None."""
    data = cfg.get('operator_account') or {}
    name = str(data.get('name') or '').strip()
    if not name:
        return None
    return {'name': name, 'since': str(data.get('since') or '')}


def name(cfg: Dict[str, Any]) -> Optional[str]:
    """Just the display name, or None when nobody is signed in."""
    acc = account(cfg)
    return acc['name'] if acc else None


def pat(cfg: Dict[str, Any]) -> str:
    """The token the app talks to NOMAD with (set by the sign-in)."""
    return str(cfg.get('nomad_pat') or '').strip()


def signed_in(cfg: Dict[str, Any]) -> bool:
    """Signed in means: a NOMAD account AND the token that proves it."""
    return bool(name(cfg)) and pat(cfg).startswith('nomad_pat_')


def sign_in(cfg: Dict[str, Any], display_name: str, token: str) -> None:
    """Remember the account. Called only after NOMAD accepted the token."""
    from datetime import datetime
    cfg['nomad_pat'] = token
    cfg['operator_account'] = {
        'name': str(display_name or '').strip() or 'operator',
        'since': datetime.now().isoformat(timespec='seconds'),
    }


def sign_out(cfg: Dict[str, Any]) -> None:
    """Forget the account but KEEP the token: re-signing in is one click.

    Removing the token as well would mean the next operator has to mint a new
    one - and the form's minting depends on the browser session, which may be
    gone by then. The token is still scoped and revocable from the admin page.
    """
    cfg.pop('operator_account', None)
