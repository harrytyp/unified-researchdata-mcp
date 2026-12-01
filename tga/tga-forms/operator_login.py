"""Give the operator EXE a NOMAD identity, signed in through the browser.

The EXE runs on localhost:8080 and cannot share a cookie with NOMAD, so it can
never learn who is sitting at the instrument by itself. This page is on the same
origin as the NOMAD GUI, so it CAN read the ``Authorization`` cookie, ask NOMAD
who that is, mint a personal access token for exactly that user, and hand it back
to the app on 127.0.0.1.

Why the app cannot simply reuse the browser's token: it belongs to the browser,
it expires, and it grants the full Keycloak scope set - handing it to a desktop
app is more dangerous than a scoped PAT. The minted token carries only the
operator scopes and NOMAD's own name resolution later identifies the person.

The token travels in the URL FRAGMENT (``#token=...``), not the query string: a
fragment is never sent to any server, not even to this one, and not into a proxy
log. Only the operator's own machine ever sees it.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Optional

import nomad_api
import tokens


def _base_url() -> str:
    """Where NOMAD lives for this deployment (no trailing slash)."""
    return os.environ.get('NOMAD_PUBLIC_BASE', 'https://researchdata.e-conversion.de/nomad-oasis')


def _is_loopback(host: str) -> bool:
    """Only hand a token to the machine it will be used on.

    A redirect to 127.0.0.1 looks odd at first glance - an attacker could point
    the app at his own host. That is why this is an allowlist and not a free
    parameter: anything that is not loopback is ignored.
    """
    h = (host or '').strip().lower()
    return h in ('127.0.0.1', 'localhost', '[::1]', '::1')


def callback_url(port: str = '8080') -> str:
    """Where the app waits for the token."""
    return f'http://127.0.0.1:{port or "8080"}/operator-login'


def start_page(session_token: str, port: str = '8080',
               display_name: str = '', verified: Optional[Dict[str, Any]] = None) -> str:
    """The HTML that mints a token and forwards it to the app.

    ``session_token`` is the browser's NOMAD token. Whoever this really is gets
    asked from NOMAD (``whoami``) - the user id is never taken from a decoded
    cookie, because that payload is unsigned and anybody could name a colleague
    in it and receive a token for that person.

    Returns a complete page; the caller does not render anything else, so a
    failed mint never leaves the page half-built.
    """
    target = callback_url(port)
    # ``verified`` saves the second call when the caller already asked NOMAD
    # (the page handler has to, to decide between sign-in card and token).
    user = verified if verified else (
        nomad_api.whoami(session_token) if session_token else None)
    if not user:
        return _message(
            'NOMAD could not confirm who you are',
            'The sign-in could not be checked against NOMAD. Sign in again; if '
            'it keeps failing, the token may lack the users:read scope - ask the '
            'administrator to check the operator token scopes.')

    user_id = str(user.get('user_id') or '')
    name = (user.get('name') or display_name or 'operator').strip()

    # rotate=True: the app keeps the raw token, so an older one for the same
    # person is worthless after a new sign-in and is revoked instead of blocking
    # the sign-in forever (the raw value cannot be shown twice).
    result = tokens.create_token(
        user_id, f'operator-{_slug(name)}', expires_in_days=365,
        description='Created by the operator app sign-in', rotate=True)
    if not result.get('ok'):
        reason = result.get('reason') or 'unknown error'
        # A duplicate name is the normal case on the second sign-in of the same
        # day; the app only needs SOME working token, so say what to do.
        return _message(
            'Could not issue a token',
            f'{reason}<br><br>If a token with this name already exists, ask the '
            f'administrator to revoke it on the admin page (Operator access '
            f'tokens), then try again.')

    raw = result['raw']
    # The token goes to the app, the NAME comes from NOMAD (user['name']), not
    # from anything the browser sent.
    # Fragment, so it never reaches a server or a proxy log. The app reads
    # location.hash, stores the token and clears the URL.
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>TGA Operator sign-in</title>
<style>
 body {{ font-family: system-ui, sans-serif; background:#0d2a3a; color:#e8eef1;
        display:flex; align-items:center; justify-content:center; height:100vh;
        margin:0; }}
 .box {{ background:#12384d; padding:2rem 2.5rem; border-radius:14px;
         max-width:32rem; line-height:1.5; }}
 .go {{ display:inline-block; margin-top:1.25rem; background:#f7953f; color:#081a26;
        padding:.7rem 1.4rem; border-radius:9px; font-weight:600;
        text-decoration:none; }}
 code {{ background:#0a2233; padding:.15rem .35rem; border-radius:4px; }}
</style></head>
<body><div class="box">
  <h2>Signed in as {_esc(name)}</h2>
  <p>A token for the operator app has been created. It is handed to the app on
     this computer (<code>127.0.0.1</code>) and stored nowhere else.</p>
  <p>If the app does not continue by itself, use the button.</p>
  <a class="go" href="{target}#token={raw}&amp;name={_esc(name)}">
     Continue to the operator app</a>
  <p style="opacity:.7;font-size:.85rem;margin-top:1.5rem">
     The token is valid for 365 days and can be revoked on the admin page.</p>
</div>
<script>
  // Go straight there; the button is the fallback if the automatic navigation
  // is blocked (some browsers refuse a cross-port redirect after a POST-ish flow).
  location.replace("{target}#token={raw}&name={_esc(name)}");
</script>
</body></html>"""


def _message(title: str, body: str) -> str:
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>TGA Operator sign-in</title>
<style>
 body {{ font-family: system-ui, sans-serif; background:#0d2a3a; color:#e8eef1;
        display:flex; align-items:center; justify-content:center; height:100vh;
        margin:0; }}
 .box {{ background:#12384d; padding:2rem 2.5rem; border-radius:14px;
         max-width:34rem; line-height:1.55; border-left:4px solid #f7953f; }}
</style></head>
<body><div class="box"><h2>{_esc(title)}</h2><p>{body}</p></div></body></html>"""


def _slug(text: str) -> str:
    keep = ''.join(c.lower() if c.isalnum() else '-' for c in (text or 'operator'))
    return '-'.join(p for p in keep.split('-') if p) or 'operator'


def _esc(text: str) -> str:
    return (str(text or '')
            .replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            .replace('"', '&quot;'))
