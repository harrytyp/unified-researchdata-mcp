"""The pages around the notifications: my requests, my ELN, the admin backend.

Three pages and two internal endpoints, all served by the form app itself, so
they inherit the NOMAD login through the same cookie path as the form and need
no extra route in the reverse proxy:

* ``/requests`` - what the requester submitted and where it stands. From here the
  data is pushed to eLabFTW or downloaded as a package for a manual upload.
* ``/eln`` - each user's own eLabFTW target: instance, API key, team. The export
  is deliberately not tied to one installation.
* ``/admin`` - the configuration behind it: mail account, recipients, which
  events notify whom, eLabFTW defaults, the queue of not-yet-sent mails and the
  audit trail. Only the accounts listed in the settings may open it.

The app hands over its own helpers (user, token, styling) through ``register``,
so this module stays independent of app.py and can be tested on its own.
"""
from __future__ import annotations

import asyncio
import base64
import json
import urllib.parse
import logging
import os
import time
from typing import Any, Callable, Dict, List, Optional

import tokens

from fastapi import Request
from fastapi.responses import Response
from nicegui import app as nicegui_app
from nicegui import ui

from notify import dropoff as dropoff_mod
from notify import elabftw as elabftw_mod
from notify import eln_export, entry_data, events, mailer
from notify import settings as settings_mod

import roles

log = logging.getLogger("tga.pages")

# Filled by register(); the pages call through these into the form app.
_api: Dict[str, Any] = {}

INTERNAL_SECRET = os.environ.get("STORAGE_SECRET", "")


def register(*, get_user: Callable[[], Optional[dict]], get_token: Callable[[], str],
             accent: str, css: str, title: str, open_login_js: str,
             nomad_api, state: Callable[[], dict], navigate,
             fresh_token=None, show_session_expired=None,
             auth_poll_js: str = "", identified=None) -> None:
    """Take over what the pages need from the form app (called once at startup).

    fresh_token and show_session_expired come from the form: it solved the stale
    session already (a page keeps the token it was built with, while NOMAD's GUI
    keeps refreshing the cookie). The pages must not grow a second answer to the
    same problem, so both use the form's.
    """
    _api.update(get_user=get_user, get_token=get_token, accent=accent, css=css,
                title=title, open_login_js=open_login_js, api=nomad_api,
                state=state, navigate=navigate, fresh_token=fresh_token,
                show_session_expired=show_session_expired,
                auth_poll_js=auth_poll_js,
                identified=identified or _identified)
    _register_endpoints()


def _accent() -> str:
    return _api.get("accent", "#ff6d00")


# Der Theme-Schalter liegt in einem eigenen Cookie: app.storage.browser laesst
# sich nur waehrend eines Seitenaufbaus schreiben, nicht aus einem Klick heraus,
# und state ist pro Tab - die Wahl war in einem neuen Tab wieder weg.
DARK_COOKIE = "tga_dark"


# ── shared pieces ───────────────────────────────────────────────────────────

def _head() -> None:
    """Same stylesheet as the form, so the pages look like one application."""
    if _api.get("css"):
        ui.add_head_html(_api["css"])


# The header every page shows, in the same order and with the same controls: the
# form itself, the request list, NOMAD, and - only for the accounts that may -
# the settings. NOMAD is labelled NOMAD (it used to say "TGA" and jump to the
# NOMAD GUI), the dark toggle and the user sit at the right end on every page,
# and the current page is marked with the accent colour: white on the light
# header was invisible.
HEADER_ITEMS = (
    ("New request", "/nomad-oasis/api/tga-forms/"),
    ("My requests", "/nomad-oasis/api/tga-forms/requests"),
    ("NOMAD", "/nomad-oasis/gui"),
)


def header(active: str = "", user: Optional[dict] = None,
           token: str = "") -> None:
    """The one header for the form and all sub-pages (app.py calls this too)."""
    state = _api["state"]()
    with ui.header().classes("tga-header items-center px-4 gap-3 no-shadow"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("whatshot", color=_accent()).classes("text-2xl")
            ui.label(_api.get("title", "TGA")).classes("tga-brand")
        ui.space()
        for label, target in HEADER_ITEMS:
            ui.button(label, on_click=lambda t=target: _api["navigate"](t)) \
                .props("flat dense no-caps") \
                .classes("tga-header-btn"
                         + (" tga-header-btn-active" if label == active else ""))
        # Settings are for the accounts listed in the settings file only, so the
        # entry is not shown to everyone.
        if settings_mod.is_admin(user) or roles.role_for(user, token):
            ui.button("Admin", on_click=lambda: _api["navigate"](
                "/nomad-oasis/api/tga-forms/admin")) \
                .props("flat dense no-caps") \
                .classes("tga-header-btn"
                         + (" tga-header-btn-active" if active == "Admin" else ""))
        # Der Schalter gehoert zum Browser, nicht zur Seite: state ist pro Tab,
        # und die Wahl war in einem neuen Tab wieder weg. Das Cookie steht beim
        # naechsten Seitenaufbau schon bereit, auch in einem neuen Tab.
        preference = ""
        try:
            preference = str(ui.context.client.request.cookies.get(DARK_COOKIE, "") or "")
        except Exception as error:                      # noqa: BLE001
            log.warning("could not read the theme preference: %s", error)
        dark = ui.dark_mode(value=preference != "0")

        def toggle_dark() -> None:
            dark.value = not dark.value
            state["dark"] = bool(dark.value)
            ui.run_javascript(
                f'document.cookie = "{DARK_COOKIE}=" + ({int(dark.value)}) + '
                f'"; path=/nomad-oasis; max-age=31536000; SameSite=Lax"')

        ui.button(icon="dark_mode", on_click=toggle_dark).props("flat round dense") \
            .tooltip("Toggle dark / light mode").classes("tga-darkbtn")
        if user and (user.get("name") or user.get("username") or user.get("email")
                     or user.get("sub") or user.get("user")):
            ui.icon("account_circle").classes("text-grey-4")
            ui.label(_display_name(user)).classes("tga-user")
        else:
            ui.button("Sign in").on("click", js_handler=_api.get("open_login_js", "")) \
                .props("outline dense").classes("tga-header-btn")


# Die Seiten rufen _header(...); der gemeinsame Kopf bleibt eine Funktion.
_header = header


def _display_name(user: Optional[dict]) -> str:
    """What to show for the signed-in user.

    The claims differ by login route: a Keycloak session carries name and email,
    a NOMAD token only the user id. Showing the id is honest, an empty field is
    not.
    """
    user = user or {}
    return str(user.get("name") or user.get("username") or user.get("email")
               or user.get("sub") or user.get("user") or "not signed in")


def _identified(user: Optional[dict]) -> bool:
    """Is there enough of a user to work with?"""
    user = user or {}
    # "user" traegt die Kennung in einem NOMAD-Simple-Token, "sub" die im
    # Keycloak-Token - beides heisst: es ist jemand angemeldet.
    return bool(user.get("username") or user.get("name")
                or user.get("email") or user.get("sub") or user.get("user"))


def _needs_login(user: Optional[dict], what: str = "This page") -> bool:
    """Show the same sign-in card as the form and tell whether to stop.

    The sign-in dance is the form's (separate window, returns automatically), so
    it is reused verbatim instead of inventing a second one.
    """
    if _identified(user):
        return False
    with ui.column().classes("tga-login-wrap items-center"):
        with ui.element("div").classes("tga-login-card"):
            ui.icon("lock", color=_accent()).classes("text-5xl")
            ui.label("Signed in to NOMAD required").classes("tga-login-title")
            ui.label(f"{what} uses your NOMAD account.").classes("tga-login-sub")
            ui.button("Sign in to NOMAD", icon="login") \
                .on("click", js_handler=_api.get("open_login_js", "")) \
                .props("unelevated size=lg").classes("tga-cta")
    # Poll for the cookie and reload once it changes. Without this the page stays
    # on the sign-in card forever after a successful login: the form's own pages
    # set the poller up themselves, but a page built through this helper did not,
    # so the browser was signed in and the page still asked.
    _start_auth_poll()
    return True


def _start_auth_poll() -> None:
    """Reload this page once the browser holds a NOMAD token.

    `ui.run_javascript`, not a <script> in the body: HTML added to an
    already-loaded page does not execute, so a poller added that way never runs
    and nothing reports it.
    """
    poll = _api.get("auth_poll_js") or ""
    if poll:
        ui.run_javascript(poll)


def _gui_url(upload_id: str, entry_id: str = "") -> str:
    base = settings_mod.load_settings().get("links", {}).get("nomad_base", "").rstrip("/")
    if entry_id:
        return f"{base}/gui/user/uploads/upload/id/{upload_id}/entry/id/{entry_id}"
    return f"{base}/gui/user/uploads/upload/id/{upload_id}"


def _token_claims(token: str) -> Dict[str, Any]:
    """The claims of a rejected token - no signature, no secret, read only.

    A bare "401" is not actionable; "exp=1789628483" tells whether the session is
    simply old or whether the API refuses a token that still looks valid.
    """
    jwt = str(token or "")
    if jwt.lower().startswith("bearer "):
        jwt = jwt[7:]
    try:
        payload = jwt.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
    except Exception:                                   # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _token_hint(token: str) -> str:
    """The claims as one log line (never put values like these on a page)."""
    claims = _token_claims(token)
    if not claims:
        return f"<not a JWT, {len(str(token or ''))} chars>"
    keys = ("iss", "azp", "typ", "sub", "email", "exp", "iat")
    return "{" + ", ".join(f"{key}={claims[key]}" for key in keys if key in claims) + "}"


def _session_problem(token: str) -> str:
    """One sentence for the person on the page: why did the API say no?"""
    claims = _token_claims(token)
    if not claims:
        return "Your browser does not carry a NOMAD session."
    expires = claims.get("exp")
    if isinstance(expires, (int, float)) and expires < time.time():
        return "Your NOMAD session has expired."
    return "The NOMAD API did not accept your session."


async def _fresh_token(fallback: str) -> str:
    """The token the browser holds right now - see app.fresh_token for why.

    The pages are built with the token from the request that opened them; a page
    open for a while then sends a token that has aged out and the API answers
    401 "Expired token." even though the browser cookie is fine by now.
    """
    getter = _api.get("fresh_token")
    if getter is None:
        return fallback
    try:
        return await getter() or fallback
    except Exception as error:                          # noqa: BLE001
        log.warning("could not read the current token: %s", error)
        return fallback


def _session_panel(status: int, token: str, box, cookies: str = "") -> None:
    """Show the form's session panel here, with the reason in the log.

    The form's panel also injects the script that reloads the page once the
    cookie changes, so signing in in the other tab brings this page back by
    itself.
    """
    log.warning("uploads list: HTTP %s, token %s, cookies %s",
                status, _token_hint(token), cookies or "-")
    show = _api.get("show_session_expired")
    if show is None:                                    # pragma: no cover
        ui.label(f"{_session_problem(token)} The API answered {status}."
                 ).classes("text-amber-400")
        return
    detail = f"{_session_problem(token)} The API answered {status}."
    message = ("Sign in again - this page reloads by itself once your browser "
               "has a fresh session. Nothing about your requests was changed.")
    try:
        show(detail, box=box, message=message)
    except TypeError:                                   # aeltere Signatur
        try:
            show(detail, box=box)
        except TypeError:
            show(detail)


def _my_uploads(token: str, limit: int = 50) -> tuple:
    """(uploads, http status) this token may see - the API decides, not this code.

    Everything the pages read afterwards (the archive included) is limited to
    what comes back here, which is what keeps the file read permission-correct.

    The status is returned rather than swallowed: a failed call used to look
    exactly like "you have no requests", which the reader cannot tell apart.
    """
    status, response = _api["api"].api_json(
        "GET", f"/uploads?page_size={limit}&order=desc", token)
    if status != 200:
        return [], status
    data = response.get("data") if isinstance(response, dict) else None
    uploads = data.get("uploads") if isinstance(data, dict) else data
    return [u for u in (uploads or []) if isinstance(u, dict)], status


def _request_row(upload: Dict[str, Any], token: str) -> Dict[str, Any]:
    upload_id = str(upload.get("upload_id") or "")
    name = str(upload.get("upload_name") or "")
    code = upload_id[:5]
    fields = entry_data.read_fields(upload_id)
    res = entry_data.results(fields)
    return {
        # Eine Anfrage kann auch ohne den Namen "TGA Request..." ankommen; der
        # Eintragstyp ist das verlaesslichere Merkmal.
        "tga": any(str(value).endswith("TgaMeasurement")
                   for key, value in fields.items()
                   if key == "m_def" or key.endswith(".m_def")),
        "upload_id": upload_id,
        "upload_name": name,
        "code": code,
        "sample": res.get("sample_name") or name,
        # "ready" heisst gemessen, nicht "hat Ergebnis-Schluessel": ein Antrag
        # liefert schon den Probennamen, galt damit aber faelschlich als fertig.
        "ready": entry_data.is_measured(fields),
        "results": res,
        "created": str(upload.get("upload_create_time") or "")[:10],
        "created_raw": str(upload.get("upload_create_time") or ""),
        "gui_url": _gui_url(upload_id),
        # Was schon exportiert wurde, steht in unseren Einstellungen: NOMAD nimmt
        # keine eigenen Metadaten-Schluessel an (422 "Unknown quantity").
        "exports": settings_mod.exports_for(upload_id),
    }


# ── my requests ─────────────────────────────────────────────────────────────

@ui.page("/requests")
def page_requests(request: Request) -> None:
    _head()
    token = _cookie_token(request)
    if token:
        _api["state"]()["auth"] = token
    user = _api["get_user"]()
    _header("My requests", user)
    if _needs_login(user, "The request list"):
        return

    with ui.column().classes("w-full tga-page"):
        with ui.column().classes("w-full tga-hero"):
            ui.label("My measurement requests").classes("tga-hero-title")
            ui.label("Everything you submitted, with the results when the measurement "
                     "is done. From here you can push a finished measurement to your "
                     "ELN or download it.").classes("tga-hero-sub")
            # Die ELN-Einstellungen haengen hier, nicht mehr im Kopf.
            ui.button("My ELN settings", icon="science",
                      on_click=lambda: _api["navigate"](
                          "/nomad-oasis/api/tga-forms/eln")) \
                .props("flat dense no-caps").classes("tga-header-btn")

        container = ui.column().classes("w-full gap-3")
        # Dialoge haengen hier, nicht in der Liste: refresh() leert den Container,
        # und ein Dialog darin verschwand mitten im Export ("Exported" blitzte auf
        # und war sofort weg).
        dialog_host = ui.column().classes("w-full")

        async def refresh() -> None:
            # Das Token aus dem Seitenaufbau ist hier oft abgelaufen; das Formular
            # liest es deshalb bei jeder Aktion neu aus dem Browser.
            token_now = await _fresh_token(token)
            container.clear()
            with container:
                uploads, status = _my_uploads(token_now)
                if status in (401, 403):
                    # Kein "No requests yet." - das waere schlicht falsch. Das Panel
                    # des Formulars erklaert die Sitzung und holt sie zurueck.
                    _session_panel(status, token_now, container,
                                   ", ".join(sorted(request.cookies.keys())))
                    return
                if status != 200:
                    ui.label(f"The NOMAD API answered {status} for this page."
                             ).classes("text-amber-400")
                    return
                rows = [_request_row(u, token_now) for u in uploads]
                # Nur echte TGA-Antraege bzw. Messungen: im Oasis liegen auch
                # Test- und Staging-Uploads des Betriebs, die hier nichts zu
                # suchen haben und die Liste unlesbar machen.
                # Namenslose Alt-Uploads mit TGA-Eintrag bleiben draussen: eine
                # Karte ohne Beschriftung hilft niemandem.
                rows = [r for r in rows
                        if (r["tga"] and r["sample"])
                        or r["upload_name"].startswith("TGA Request")
                        or r["ready"]]
                if not rows:
                    ui.label("No requests yet.").classes("text-grey-5")
                    return
                for row in rows:
                    _request_card(row, token_now, refresh, dialog_host)

        # Der erste Aufbau laeuft als Timer: das Token muss dabei aus dem Browser
        # gelesen werden, und das geht nur in einem Coroutine-Kontext.
        ui.timer(0.01, refresh, once=True)

        with ui.row().classes("items-center gap-2"):
            # Die ELN-Einstellungen stehen oben im Kopfbereich, hier nur Aktualisieren.
            ui.button("Refresh", icon="refresh", on_click=refresh).props("flat dense")


def _request_card(row: Dict[str, Any], token: str, refresh, host=None) -> None:
    """One request: what it is, where it stands and what can be done with it."""
    with ui.element("div").classes("tga-panel w-full"):
        with ui.row().classes("items-center gap-3 w-full"):
            ui.icon("check_circle" if row["ready"] else "hourglass_top",
                    color="#16a34a" if row["ready"] else "#f59e0b").classes("text-2xl")
            with ui.column().classes("gap-0 grow"):
                ui.label(f"{row['sample']}").classes("text-lg font-medium")
                ui.label(f"Code {row['code']}  |  {row['created']}  |  "
                         f"{'results ready' if row['ready'] else 'waiting for the measurement'}"
                         ).classes("text-sm text-grey-5")
            if row["ready"]:
                for label, value in row["results"].items():
                    if label in ("sample_name", "procedure"):
                        continue
                    ui.label(f"{label.replace('_', ' ')}: {value}").classes("text-sm")
            ui.button("Open in NOMAD", icon="open_in_new",
                      on_click=lambda url=row["gui_url"]: _api["navigate"](url)) \
                .props("flat dense")

        if row["ready"]:
            with ui.row().classes("items-center gap-2 mt-2"):
                ui.button("Download for ELN", icon="download",
                          on_click=lambda u=row: ui.navigate.to(
                              download_url(u["upload_id"]), new_tab=True)) \
                    .props("outline dense")
                ui.button("Send to eLabFTW" if not row.get("exports") else "Send again",
                          icon="science",
                          on_click=lambda u=row: _export_dialog(u, token, refresh, host)) \
                    .props("unelevated dense")
        # Wohin schon exportiert wurde - bleibt sichtbar, statt mit dem Dialog
        # zu verschwinden.
        stored = row.get("exports") or []
        if stored:
            with ui.element("div").classes("tga-export-list w-full"):
                ui.label("In eLabFTW").classes("text-xs uppercase text-grey-6")
                for item in stored:
                    with ui.row().classes("items-center gap-3 w-full"):
                        ui.icon("science", color="#16a34a").classes("text-lg")
                        label = f"Team {item.get('team') or '?'}"
                        if item.get("id"):
                            label += f"  |  experiment {item.get('id')}"
                        if item.get("url"):
                            ui.link(label, item["url"]).classes("text-sm") \
                                .props("target=_blank")
                        else:
                            ui.label(label).classes("text-sm")
                        ui.label(str(item.get("exported_at") or "")[:16].replace("T", " ")) \
                            .classes("text-xs text-grey-6")
                        if item.get("team_error"):
                            ui.label("team not changed").classes("text-xs text-amber-400")


def _export_dialog(row: Dict[str, Any], token: str, refresh, host=None) -> None:
    """Confirm the target, then export - the instance and key are the user's.

    host keeps the dialog out of the list container, which the refresh after the
    export clears.
    """
    user = _api["get_user"]()
    target = settings_mod.user_elabftw(user)
    if host is not None:
        dialog_scope = host
    else:                                            # pragma: no cover
        dialog_scope = ui.column()
    with dialog_scope, ui.dialog() as dialog, ui.card().classes("gap-3"):
        ui.label(f"Send {row['sample']} to eLabFTW").classes("text-lg font-medium")
        if not target.get("instance_url") or not target.get("api_key"):
            ui.label("No eLabFTW target is set for your account yet. Add your instance, "
                     "team and API key under 'My ELN' first.").classes("text-sm")
            ui.button("Open ELN settings", on_click=lambda: _api["navigate"]("/eln")) \
                .props("flat dense")
        else:
            ui.label(f"Instance: {target.get('instance_url')}").classes("text-sm")
            ui.label("This creates an experiment in your ELN with the parameters, the "
                     "results and the DTG figure.").classes("text-sm text-grey-5")
            # Team live laden statt erst nach "Test connection": die Liste kommt
            # aus dem Key, und der Key darf genau diese Teams beschreiben.
            options: Dict[str, str] = {}
            try:
                probe = elabftw_mod.ElabFTWClient(
                    target.get("instance_url", ""), target.get("api_key", ""), team="",
                    verify_tls=bool(target.get("verify_tls", True)))
                options = {str(t.get("id")): f"{t.get('id')} - {t.get('name')}"
                           for t in probe.teams()}
            except Exception as error:                      # noqa: BLE001
                ui.label(f"The teams could not be loaded from the key: {error}") \
                    .classes("text-sm text-amber-400")
            configured = str(target.get("team") or "")
            if options:
                team_box = ui.select(options, value=configured if configured in options else None,
                                     label="Team").classes("w-full")
            else:
                team_box = ui.input("Team", value=configured).classes("w-full")
            report_box = ui.column().classes("w-full")

            async def do_export() -> None:
                token_now = await _fresh_token(token)
                report_box.clear()
                with report_box:
                    ui.spinner()
                try:
                    summary = entry_data.request_summary(row["upload_id"])
                    ctx = _export_context(row, summary)
                    figure = eln_export.dtg_figure(summary["signals"],
                                                   f"TGA {row['code']} - {row['sample']}")
                    report = elabftw_mod.export_entry(
                        ctx, target, figure=figure,
                        filename=f"TGA_{row['code']}_dtg.png",
                        team=str(team_box.value or ""))
                    _remember_export(row["upload_id"], report, user)
                    events.notify("moved_to_elabftw",
                                  {**ctx, "elabftw_url": report.get("url", ""),
                                   "elabftw_instance": report.get("instance", ""),
                                   "elabftw_team": target.get("team", ""),
                                   "exported_by": str((user or {}).get("name") or "")})
                except Exception as error:                      # noqa: BLE001
                    report = {"ok": False, "error": f"{type(error).__name__}: {error}"}
                report_box.clear()
                with report_box:
                    if report.get("ok"):
                        with ui.element("div").classes("tga-success-title"):
                            ui.icon("check_circle", color="#16a34a")
                            ui.label(f"Exported to team {report.get('team') or '?'}")
                        if report.get("url"):
                            ui.link(report["url"], report["url"]).props("target=_blank")
                        ui.label("The link stays on the request, under the buttons.") \
                            .classes("text-sm text-grey-5")
                        if report.get("team_error"):
                            ui.label("The experiment was created, but could not be moved "
                                     f"into team {report.get('team')}: {report['team_error']}") \
                                .classes("text-sm text-amber-400")
                        if not report.get("attached"):
                            ui.label("The figure could not be attached, the experiment "
                                     "was still created.").classes("text-sm text-grey-5")
                    else:
                        ui.label(f"Export failed: {report.get('error', '')}") \
                            .classes("text-sm text-red-400")
                await refresh()

            with ui.row().classes("gap-2"):
                ui.button("Send now", icon="send", on_click=do_export).props("unelevated")
                ui.button("Cancel", on_click=dialog.close).props("flat")
        ui.button("Close", on_click=dialog.close).props("flat")
    dialog.open()


def _results_fingerprint(results: Dict[str, Any]) -> str:
    """Short, stable fingerprint of a result set (same values -> same string)."""
    import hashlib
    payload = json.dumps({k: v for k, v in sorted((results or {}).items())},
                         ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def _current_name() -> str:
    """Name of the signed-in user, or empty when there is no page context.

    The export and the notifications also run without a browser (from the
    processing callback), so this must not assume a session exists.
    """
    getter = _api.get("get_user")
    if not getter:
        return ""
    try:
        return str((getter() or {}).get("name") or "")
    except Exception:                              # noqa: BLE001
        return ""


def _export_context(row: Dict[str, Any], summary: Dict[str, Any]) -> Dict[str, Any]:
    """Context for eLabFTW and the mails: parameters, results, links, contacts."""
    settings = settings_mod.load_settings()
    window, delta = entry_data.dtg_settings(summary["fields"])
    return {
        "code": row["code"],
        "sample_name": row["sample"],
        "requester": _current_name() or summary.get("requester", ""),
        "requester_email": summary.get("requester", ""),
        "notify_requester": bool(summary.get("notify_requester")),
        "entry_url": row["gui_url"],
        "upload_url": row["gui_url"],
        "measured_on": row["created"],
        "operator": summary.get("operator", ""),
        "parameters": summary["parameters"],
        "results": summary["results"],
        "contacts": settings.get("recipients", {}).get("lab_contacts", {}),
        "drop_off": settings.get("recipients", {}).get("drop_off", ""),
        "dropoff_photos": [p["name"] for p in dropoff_mod.list_photos()],
        "dtg_window": window,
        "dtg_delta": delta,
        "exported_at": time.strftime("%Y-%m-%d %H:%M"),
        "requests_url": requests_url(),
        "download_url": (settings.get("links", {}).get("form_app", "").rstrip("/")
                         + f"/eln/{row['upload_id']}"),
    }


def requests_url() -> str:
    """Short address of the request page (for the mails)."""
    base = settings_mod.load_settings().get("links", {}).get("form_app", "").rstrip("/")
    return f"{base}/requests"


def download_url(upload_id: str) -> str:
    """Absolute link to the ELN package of one upload."""
    base = settings_mod.load_settings().get("links", {}).get("form_app", "").rstrip("/")
    return f"{base}/eln/{upload_id}"


def request_context(upload_id: str, archive: Dict[str, Any], requester: Optional[dict],
                    consultation: Optional[List[str]] = None) -> Dict[str, Any]:
    """The context for the mails about a freshly submitted request.

    Built from the archive the form just sent, so the mail says exactly what was
    submitted (same parameters, same units) - not a second rendering of the form
    that could drift from it.
    """
    data = (archive or {}).get("data") or archive or {}
    fields: Dict[str, Any] = {}
    entry_data._flatten(data, "", fields)
    settings = settings_mod.load_settings()
    requester = requester or {}
    return {
        "code": str(upload_id or "")[:5],
        "sample_name": str(fields.get("sample.sample_name") or ""),
        "requester": str(requester.get("name") or requester.get("username") or ""),
        "requester_email": str(fields.get("requester_email")
                               or requester.get("email") or ""),
        "notify_requester": entry_data.requester_consent(fields),
        "entry_url": _gui_url(upload_id),
        "upload_url": _gui_url(upload_id),
        "requests_url": requests_url(),
        "drop_off": settings.get("recipients", {}).get("drop_off", ""),
        "dropoff_photos": [p["name"] for p in dropoff_mod.list_photos()],
        "contacts": settings.get("recipients", {}).get("lab_contacts", {}),
        "consultation": list(consultation or []),
        "parameters": entry_data.parameters(fields),
        "results": {},
    }


def _dropoff_attachments() -> List:
    """The lab's hand-in photos as (filename, bytes) for the mail.

    Read at send time so a photo deleted in the meantime is simply missing
    instead of breaking the notification company-wide.
    """
    out = []
    for name in dropoff_mod.list_photos():
        data = dropoff_mod.read(name["name"])
        if data:
            out.append((name["name"], data))
    return out


def notify_new_request(upload_id: str, archive: Dict[str, Any],
                       requester: Optional[dict],
                       consultation: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Tell the operators and the requester that a request arrived.

    Called after the upload exists, so the links in the mail work. Any failure is
    returned, never raised: a missing notification must not fail the request.
    """
    try:
        ctx = request_context(upload_id, archive, requester, consultation)
    except Exception as error:                     # noqa: BLE001
        log.exception("could not build the request notification")
        return [{"event": "request", "status": "context-error", "detail": str(error),
                 "recipients": []}]
    reports = []
    # The hand-in photos go to the requester with the confirmation: that is the
    # moment they need to know how the sample must look. The operator mail
    # carries the request details, not the lab's own instructions.
    attachments = _dropoff_attachments()
    for event in ("request_created_operator", "request_created_user"):
        try:
            reports.append(events.notify(
                event, ctx,
                attachments=attachments if event == "request_created_user" else None))
        except Exception as error:                 # noqa: BLE001
            log.exception("notification %s failed", event)
            reports.append({"event": event, "status": "error", "detail": str(error),
                            "recipients": []})
    return reports


def _remember_export(upload_id: str, report: Dict[str, Any],
                     user: Optional[dict]) -> None:
    """Store the export so the card can show it after a reload.

    Written to our own store, not to NOMAD: the upload's metadata only accepts
    quantities with a schema definition and answers an own key with 422
    "Unknown quantity" (reproduced on the live instance), which is why the link
    was gone as soon as the dialog closed. The API key is never part of it.
    """
    if not report.get("ok"):
        return
    payload = {
        "url": report.get("url", ""),
        "id": report.get("id", ""),
        "instance": report.get("instance", ""),
        "team": str(report.get("team") or ""),
        "team_moved": bool(report.get("team_moved")),
        "team_error": str(report.get("team_error") or ""),
        "exported_by": str((user or {}).get("name") or ""),
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    try:
        settings_mod.save_export(upload_id, payload)
    except Exception as error:                     # noqa: BLE001
        log.warning("could not store the export: %s", error)


# ── my ELN ──────────────────────────────────────────────────────────────────

@ui.page("/eln")
def page_eln(request: Request) -> None:
    _head()
    token = _cookie_token(request)
    if token:
        _api["state"]()["auth"] = token
    user = _api["get_user"]()
    # ELN haengt unter den Antraegen, deshalb kein eigener Eintrag
    _header("", user)
    if _needs_login(user, "The ELN settings"):
        return

    target = settings_mod.user_elabftw(user)
    defaults = settings_mod.load_settings().get("elabftw", {})
    with ui.column().classes("w-full tga-page"):
        with ui.column().classes("w-full tga-hero"):
            ui.label("My eLabFTW").classes("tga-hero-title")
            ui.label("Where your finished measurements are exported. Any eLabFTW "
                     "installation works: the lab's own, a university instance or a "
                     "private one. The API key is stored on the server and never "
                     "shown again.").classes("tga-hero-sub")

        with ui.element("div").classes("tga-panel w-full"):
            instance = ui.input("eLabFTW instance (URL)",
                                value=target.get("instance_url", "")).classes("w-full")
            api_key = ui.input("API key",
                               value="",
                               password=True, password_toggle_button=True).classes("w-full")
            if target.get("api_key"):
                api_key.props("hint='a key is stored - leave empty to keep it'")
            # Die Teams kommen aus dem API-Key selbst - als Auswahl statt Freitext,
            # und ohne den Umweg ueber "Test connection".
            team = ui.select({}, label="Team", with_input=False).classes("w-full")
            team_hint = ui.label("Enter the instance and the API key; the teams this "
                                 "key can use load here by themselves.") \
                .classes("text-xs text-grey-6")
            verify = ui.checkbox("Verify TLS certificate",
                                 value=bool(target.get("verify_tls", True)))
            result_box = ui.column().classes("w-full gap-1")
            def collect() -> Dict[str, Any]:
                return {"instance_url": instance.value or "",
                        "api_key": api_key.value or "",
                        "team": str(team.value or ""),
                        "verify_tls": bool(verify.value)}

            def load_teams() -> None:
                """Fill the team list from the key - no test connection needed."""
                values = collect()
                values["api_key"] = values["api_key"] or target.get("api_key", "")
                if not values["api_key"] or not values["instance_url"]:
                    team_hint.set_text("Enter the instance and the API key; the teams "
                                       "this key can use load here by themselves.")
                    return
                try:
                    client = elabftw_mod.ElabFTWClient(
                        values["instance_url"], values["api_key"], team="",
                        verify_tls=values["verify_tls"])
                    teams = client.teams()
                except Exception as error:              # noqa: BLE001
                    team_hint.set_text(f"Teams could not be loaded: {error}")
                    return
                options = {str(item.get("id")): f"{item.get('id')} - {item.get('name')}"
                           for item in teams}
                # Beim ersten Laden ist die Auswahl noch leer - dann zaehlt das
                # gespeicherte Team, nicht einfach das erste aus der Liste.
                current = str(values.get("team") or target.get("team") or "")
                team.options = options
                team.value = current if current in options else (next(iter(options), None))
                team.update()
                team_hint.set_text(f"{len(options)} team(s) available to this API key.")

            def save() -> None:
                settings_mod.save_user_elabftw(user, collect())
                result_box.clear()
                with result_box:
                    ui.label("Saved.").classes("text-sm").style("color:#16a34a")
                api_key.value = ""
                load_teams()

            # Beim Oeffnen und sobald eine der beiden Angaben fertig getippt ist.
            ui.timer(0.3, load_teams, once=True)
            instance.on("blur", lambda _: load_teams())
            api_key.on("blur", lambda _: load_teams())

            def test() -> None:
                values = collect()
                values["api_key"] = values["api_key"] or target.get("api_key", "")
                result_box.clear()
                with result_box:
                    if not values["api_key"] or not values["instance_url"]:
                        ui.label("Instance and API key are needed for the test.") \
                            .classes("text-sm text-amber-400")
                        return
                    ui.spinner()
                client = elabftw_mod.ElabFTWClient(
                    values["instance_url"], values["api_key"],
                    team=values["team"], verify_tls=values["verify_tls"])
                report = client.test_connection()
                result_box.clear()
                with result_box:
                    if report["ok"]:
                        ui.label(f"Connected to {report['instance']} "
                                 f"(version {report['version'] or 'unknown'})") \
                            .classes("text-sm").style("color:#16a34a")
                        if report["teams"]:
                            ui.label("Teams this key may write to: "
                                     + ", ".join(report["teams"])).classes("text-sm text-grey-5")
                            team.value = team.value or report["teams"][0].split(":")[0]
                        if report["error"]:
                            ui.label(report["error"]).classes("text-sm text-amber-400")
                    else:
                        ui.label(f"Not connected: {report['error']}") \
                            .classes("text-sm text-red-400")

            with ui.row().classes("gap-2"):
                ui.button("Save", icon="save", on_click=save).props("unelevated")
                ui.button("Test connection", icon="wifi_tethering", on_click=test) \
                    .props("outline")
                ui.button("Back to my requests",
                          on_click=lambda: _api["navigate"]("/requests")).props("flat")

        with ui.element("div").classes("tga-panel w-full"):
            ui.label("Lab default").classes("font-medium")
            ui.label(f"Instance: {defaults.get('instance_url') or '(not set yet)'}")\
                .classes("text-sm text-grey-5")
            ui.label(f"Team: {defaults.get('team') or '(default of the key)'}")\
                .classes("text-sm text-grey-5")


# ── admin backend ───────────────────────────────────────────────────────────

@ui.page("/admin")
def page_admin(request: Request) -> None:
    _head()
    token = _cookie_token(request)
    if token:
        _api["state"]()["auth"] = token
    user = _api["get_user"]()
    _header("Admin", user, token)

    if _needs_login(user, "The admin page"):
        return
    # Two roles reach this page: admins everything, operators the operating
    # material. The role comes from NOMAD group membership, so removing somebody
    # from the group takes effect on their next request.
    role = roles.role_for(user, token)
    if not role:
        with ui.column().classes("w-full tga-page"):
            with ui.element("div").classes("tga-panel w-full"):
                ui.icon("block", color="#f59e0b").classes("text-3xl")
                ui.label("Not enabled for this account").classes("text-lg font-medium")
                ui.label("This page is for the laboratory: the accounts listed as "
                         "administrators and the members of the operator group. Ask "
                         "an administrator to add you if you need access.").classes("text-sm")
        return

    settings = settings_mod.load_settings()
    state: Dict[str, Any] = {"settings": settings, "role": role}

    with ui.column().classes("w-full tga-page"):
        with ui.column().classes("w-full tga-hero"):
            ui.label("TGA request system - settings").classes("tga-hero-title")
            ui.label("Drop-off material, recipients, notifications and the queue. "
                     "Accounts, credentials and access are handled by the "
                     "administrators.").classes("tga-hero-sub")

        # An operator sees the operating material; the panels that configure
        # access or credentials are not rendered for them at all. The write
        # paths check the role again - this is what makes the page readable,
        # not what makes it safe.
        if roles.can(role, "settings.mail"):
            _mail_panel(state)
        _recipient_panel(state)
        _notification_panel(state)
        if roles.can(role, "access.tokens"):
            _access_panel(state)
            _token_panel(state)
        _queue_panel(state)
        _audit_panel(state)


def _access_panel(state: Dict[str, Any]) -> None:
    """Admins and operators, both editable here.

    Until now neither was reachable from any GUI: the admin list was a JSON file
    on the server and the operator group only existed through the API. That made
    "add a colleague" a job for whoever has SSH, which is not a workflow.
    """
    import access

    with ui.element("div").classes("tga-panel w-full"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("manage_accounts", color=_accent()).classes("text-2xl")
            ui.label("Access").classes("text-lg font-medium")
        ui.label("Administrators may open this page. Operators may work the "
                 "instrument: they see every request and can write results. "
                 "Pick people from the NOMAD directory - do not type names.") \
            .classes("text-sm text-grey-5")

        _admin_list_panel(state)
        _operator_list_panel(state)
        _access_search_panel(state)


def _admin_list_panel(state: Dict[str, Any]) -> None:
    import access
    entries = access.admins()
    with ui.column().classes("w-full gap-2 pt-3"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("admin_panel_settings", color=_accent()).classes("text-xl")
            ui.label("Administrators").classes("text-md font-medium")
            ui.badge(f"{len(entries)}", color="grey").props("outline")

        if not entries:
            ui.label("Nobody is configured - the page would be unreachable; the "
                     "default list applies.").classes("text-sm text-grey-6")

        for identity in entries:
            with ui.row().classes("items-center gap-2 w-full") \
                    .style("border-bottom: 1px solid rgba(128,128,128,.18)"):
                ui.icon("person", color=_accent()).classes("text-base")
                ui.label(str(identity)).classes("text-sm flex-1")

                def drop(value=str(identity)) -> None:
                    result = access.remove_admin(value)
                    if result.get("ok"):
                        ui.notify(f"{value} removed", type="positive")
                        _reload_page()
                    else:
                        ui.notify(result.get("reason") or "not removed", type="warning")

                ui.button(icon="delete", on_click=drop) \
                    .props("flat round dense size=sm color=grey") \
                    .tooltip("Remove from the administrators")

        ui.label("Matched against username, display name, e-mail and NOMAD user "
                 "id - whichever the login carries.").classes("text-xs text-grey-6")


def _operator_list_panel(state: Dict[str, Any]) -> None:
    import access
    token = _access_token()
    with ui.column().classes("w-full gap-2 pt-4"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("engineering", color=_accent()).classes("text-xl")
            ui.label("Operators").classes("text-md font-medium")

        if not token:
            ui.label("Sign in to NOMAD to see the operator list.") \
                .classes("text-sm text-grey-6")
            return

        members = access.group_members(token)
        group = access.operator_group(token)
        if group is None:
            ui.label("The operator group could not be read from NOMAD. The token "
                     "needs groups:read.").classes("text-sm text-amber-7")
            return
        ui.badge(f"{len(members)} in {group.get('group_name')}", color="grey") \
            .props("outline")
        ui.label("Every member sees all requests: the group is added as "
                 "co-author to each request the form creates.") \
            .classes("text-xs text-grey-6")

        for member in members:
            with ui.row().classes("items-center gap-2 w-full") \
                    .style("border-bottom: 1px solid rgba(128,128,128,.18)"):
                ui.icon("person", color=_accent()).classes("text-base")
                ui.label(member["name"]).classes("text-sm flex-1")
                if member.get("username"):
                    ui.label(member["username"]).classes("text-xs text-grey-5")
                if member.get("role") == "owner":
                    ui.badge("owner", color="deep-purple").props("outline")

                def drop(uid=member["user_id"], who=member["name"]) -> None:
                    result = access.remove_operator(token, uid)
                    if result.get("ok"):
                        ui.notify(f"{who} is no longer an operator", type="positive")
                        _reload_page()
                    else:
                        ui.notify(result.get("reason") or "not removed", type="warning")

                ui.button(icon="person_remove", on_click=drop) \
                    .props("flat round dense size=sm color=grey") \
                    .tooltip("Remove from the operator group")


def _access_search_panel(state: Dict[str, Any]) -> None:
    """One search, two buttons: the same person may need either role."""
    import access
    token = _access_token()
    with ui.column().classes("w-full gap-2 pt-4"):
        ui.separator()
        with ui.row().classes("items-center gap-2"):
            ui.icon("person_add", color=_accent()).classes("text-xl")
            ui.label("Add a person").classes("text-md font-medium")
        if not token:
            ui.label("Sign in to NOMAD to search the user directory.") \
                .classes("text-sm text-grey-6")
            return

        query = ui.input("NOMAD name, username or user id") \
            .props("outlined dense clearable").classes("w-full")
        results = ui.column().classes("w-full gap-1")

        def run_search() -> None:
            results.clear()
            rows = access.search_users(token, query.value or "")
            if not rows:
                with results:
                    ui.label("No user found. Try the user name or the full user "
                             "id from NOMAD.").classes("text-sm text-grey-6")
                return
            with results:
                for row in rows[:8]:
                    with ui.row().classes("items-center gap-2 w-full") \
                            .style("border-bottom: 1px solid rgba(128,128,128,.15)"):
                        with ui.column().classes("gap-0 flex-1"):
                            ui.label(row["name"]).classes("text-sm font-medium")
                            ui.label(f"{row['username']} · {row['user_id']}") \
                                .classes("text-xs text-grey-5")

                        def make_admin(user=row) -> None:
                            # The user NAME is what a login token carries most
                            # reliably, so that is what the admin list stores.
                            identity = user["username"] or user["user_id"]
                            result = access.add_admin(identity)
                            if result.get("ok"):
                                ui.notify(f"{user['name']} is an administrator",
                                          type="positive")
                                _reload_page()
                            else:
                                ui.notify(result.get("reason") or "failed",
                                          type="warning")

                        def make_operator(user=row) -> None:
                            result = access.add_operator(token, user["user_id"])
                            if result.get("ok"):
                                ui.notify(f"{user['name']} is an operator",
                                          type="positive")
                                _reload_page()
                            else:
                                ui.notify(result.get("reason") or "failed",
                                          type="warning")

                        if not access.is_admin_identity(row["username"] or ""):
                            ui.button("Admin", on_click=make_admin) \
                                .props("flat dense no-caps size=sm")
                        ui.button("Operator", on_click=make_operator) \
                            .props("unelevated dense no-caps size=sm")

        query.on("keydown.enter", lambda e: run_search())
        ui.button("Search", icon="search", on_click=run_search) \
            .props("outline dense no-caps")


def _access_token() -> str:
    """The live browser session token (a Keycloak session carries all scopes)."""
    try:
        return str(_api["get_token"]() or "")
    except Exception:
        return ""


def _reload_page() -> None:
    ui.run_javascript("window.location.reload()")


def _save(state: Dict[str, Any], patch: Dict[str, Any], note: str = "") -> None:
    # The permission check lives here, not in the panels: every write goes
    # through this function, and a request can be sent by hand.
    try:
        roles.check_patch(state.get("role"), patch)
    except roles.NotAllowed as exc:
        ui.notify(str(exc), type="negative", position="top")
        return
    state["settings"] = settings_mod.save_settings(patch)
    ui.notify(note or "Saved", type="positive", position="top")
    # Die Panels bauen sich aus state auf, und state bleibt bis zum naechsten
    # Aufbau stehen - sonst zeigt die Seite nach dem Speichern den alten Stand
    # (Haken, Zeitstempel, Warteschlange).
    ui.run_javascript("window.location.reload()")


def _mail_panel(state: Dict[str, Any]) -> None:
    settings = state["settings"]
    mail = settings["mail"]
    ready, reason = mailer.is_configured(settings)
    with ui.element("div").classes("tga-panel w-full"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("mail", color=_accent()).classes("text-2xl")
            ui.label("Mail account").classes("text-lg font-medium")
            ui.badge("configured" if ready else "not configured",
                     color="green" if ready else "amber")
        if not ready:
            ui.label(f"Sending is off ({reason}). Notifications are queued and go out "
                     "as soon as the account is set and the queue is flushed."
                     ).classes("text-sm text-grey-5")

        host = ui.input("SMTP host", value=mail["host"]).classes("w-full")
        port = ui.number("Port", value=mail["port"], format="%d").classes("w-32")
        starttls = ui.checkbox("STARTTLS (port 587)", value=bool(mail["starttls"]))
        username = ui.input("Username", value=mail["username"]).classes("w-full")
        password = ui.input("Password", value="", password=True,
                            password_toggle_button=True).classes("w-full")
        if mail.get("password"):
            password.props("hint='a password is stored - leave empty to keep it'")
        sender = ui.input("Sender address", value=mail["from_address"]).classes("w-full")
        sender_name = ui.input("Sender name", value=mail["from_name"]).classes("w-64")
        reply_to = ui.input("Reply-To", value=mail["reply_to"]).classes("w-full")

        def save_mail() -> None:
            _save(state, {"mail": {
                "host": host.value or "", "port": int(port.value or 587),
                "starttls": bool(starttls.value), "username": username.value or "",
                "password": password.value or "", "from_address": sender.value or "",
                "from_name": sender_name.value or "", "reply_to": reply_to.value or "",
            }})
            password.value = ""

        test_box = ui.column().classes("w-full gap-1")
        test_to = ui.input("Test mail to", value=sender.value or "").classes("w-80")

        def send_test() -> None:
            recipient = (test_to.value or "").strip()
            test_box.clear()
            with test_box:
                if not recipient:
                    ui.label("Enter an address for the test mail.").classes("text-sm text-amber-400")
                    return
                ui.spinner()
            status, detail = mailer.send_mail(
                "TGA test mail", "This is a test from the TGA request system.",
                recipient, config=settings_mod.load_settings(), event="test")
            test_box.clear()
            with test_box:
                if status == "sent":
                    ui.label(f"Test mail sent to {recipient}.").classes("text-sm") \
                        .style("color:#16a34a")
                elif status == "queued":
                    ui.label(f"Not sent yet: {detail}. The mail is in the queue."
                             ).classes("text-sm text-amber-400")
                else:
                    ui.label(f"Failed: {detail}").classes("text-sm text-red-400")

        with ui.row().classes("gap-2 items-center"):
            ui.button("Save", icon="save", on_click=save_mail).props("unelevated")
            ui.button("Send test mail", icon="send", on_click=send_test).props("outline")
            test_to


def _recipient_panel(state: Dict[str, Any]) -> None:
    recipients = state["settings"]["recipients"]
    contacts = recipients.get("lab_contacts", {})
    with ui.element("div").classes("tga-panel w-full"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("groups", color=_accent()).classes("text-2xl")
            ui.label("Recipients").classes("text-lg font-medium")
        operators = ui.textarea(
            "Operator notifications (one address per line)",
            value="\n".join(recipients.get("operators", []))).classes("w-full")
        pedro = ui.input("Contact for sample drop-off", value=contacts.get("pedro", "")).classes("w-full")
        luca = ui.input("Second contact", value=contacts.get("luca", "")).classes("w-full")
        consultation = ui.input("Consultation address (both, comma separated)",
                                value=contacts.get("consultation", "")).classes("w-full")
        drop_off = ui.textarea("Drop-off address (shown in the request mail)",
                               value=recipients.get("drop_off", "")).classes("w-full")
        _dropoff_photos_panel()

        def save_recipients() -> None:
            _save(state, {"recipients": {
                "operators": [line.strip() for line in (operators.value or "").splitlines()
                              if line.strip()],
                "lab_contacts": {"pedro": pedro.value or "", "luca": luca.value or "",
                                 "consultation": consultation.value or ""},
                "drop_off": drop_off.value or "",
            }})

        ui.button("Save", icon="save", on_click=save_recipients).props("unelevated")


def _dropoff_photos_panel() -> None:
    """Photos an operator attaches to the drop-off instructions.

    Deliberately operator-only: the requester never uploads anything here. The
    lab photographs what the hand-in should look like, and every requester sees
    those photos next to the address - in the form, in the confirmation mail and
    in the request page.
    """
    with ui.column().classes("w-full gap-2 q-mt-sm"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("photo_camera", color=_accent()).classes("text-xl")
            ui.label("Drop-off instructions - photos").classes("font-medium")
        ui.label("Shown to the requester next to the drop-off address and sent "
                 "with the request confirmation. JPEG, PNG, GIF or WebP, "
                 f"max {dropoff_mod.MAX_BYTES // 1024 // 1024} MB, "
                 f"up to {dropoff_mod.MAX_PHOTOS} photos.") \
            .classes("text-xs text-grey-7")

        gallery = ui.row().classes("gap-3 flex-wrap")

        def draw() -> None:
            gallery.clear()
            photos = dropoff_mod.list_photos()
            with gallery:
                if not photos:
                    ui.label("No photos yet.").classes("text-xs text-grey-6")
                for photo in photos:
                    with ui.card().classes("q-pa-xs").style("width:190px"):
                        ui.image(dropoff_mod.as_data_uri(photo["name"])) \
                            .classes("w-full rounded").style("height:120px;object-fit:cover")
                        ui.label(photo["name"]).classes("text-xs ellipsis")
                        ui.label(f"{photo['size'] / 1024:.0f} KB")\
                            .classes("text-xs text-grey-6")

                        def make_remove(name: str):
                            def _remove() -> None:
                                dropoff_mod.remove(name)
                                draw()
                                ui.notify(f"Removed {name}", type="info")
                            return _remove

                        ui.button("Remove", icon="delete",
                                  on_click=make_remove(photo["name"])) \
                            .props("flat dense color=negative size=sm")

        draw()

        async def on_upload(event) -> None:
            # NiceGUI hands the file over asynchronously; read the bytes before
            # the temporary file is gone and validate them ourselves - the
            # browser's content type is a claim, not a fact.
            try:
                data = await event.file.read()
            except Exception as exc:  # noqa: BLE001 - report, never crash the page
                ui.notify(f"Could not read the file: {exc}", type="negative")
                return
            try:
                name = dropoff_mod.store(data, getattr(event.file, "name", "") or "")
            except dropoff_mod.PhotoError as exc:
                ui.notify(str(exc), type="negative")
                return
            draw()
            ui.notify(f"Added {name}", type="positive")

        ui.upload(on_upload=on_upload, auto_upload=True,
                  label="Add photo").props("accept=image/* flat").classes("w-full")

        ui.label("These photos describe the lab's hand-in process, so they are "
                 "not part of a measurement's archive and stay when requests are "
                 "deleted.").classes("text-xs text-grey-6")


def _notification_panel(state: Dict[str, Any]) -> None:
    toggles = state["settings"]["notifications"]
    labels = {
        "request_created_operator": "New request -> operators",
        "request_created_user": "New request -> requester",
        "results_ready_user": "Results ready -> requester",
        "results_ready_operator": "Results ready -> operators",
        "moved_to_elabftw": "Exported to eLabFTW -> requester",
        "processing_failed_operator": "Processing failed -> operators",
    }
    with ui.element("div").classes("tga-panel w-full"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("notifications", color=_accent()).classes("text-2xl")
            ui.label("Which event notifies whom").classes("text-lg font-medium")
        boxes = {event: ui.checkbox(label, value=bool(toggles.get(event, True)))
                 for event, label in labels.items()}
        # Die Zustimmung zur Ergebnis-Mail steht im Antragsformular: sie gehoert
        # zu einem Antrag und nicht in die Konfiguration, und ohne sie geht nur
        # an den Antragsteller nichts raus (die Operatoren werden unabhaengig
        # davon informiert).
        ui.button("Save", icon="save",
                  on_click=lambda: _save(state, {"notifications": {
                      event: bool(box.value) for event, box in boxes.items()}})) \
            .props("unelevated")


def _token_panel(state: Dict[str, Any]) -> None:
    """Create the operator PC tokens here instead of ssh-ing into the container.

    NOMAD itself has no page for this in 1.4.2, and its HTTP route only mints for
    the caller (see tokens.py). A token is a document in mongo, so the admin page
    can write it - the value is shown exactly once, right after creation.
    """
    with ui.element("div").classes("tga-panel w-full"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("key", color=_accent()).classes("text-2xl")
            ui.label("Operator access tokens").classes("text-lg font-medium")
            ready = tokens.available()
            ui.badge("ready" if ready else "database not reachable",
                     color="green" if ready else "amber")
        ui.label("One token per operator PC. The value appears once, directly "
                 "after creating it - copy it into the operator app "
                 "(Settings, NOMAD access token). It cannot be shown again.") \
            .classes("text-sm text-grey-5")
        if not ready:
            ui.label("This panel needs pymongo and a reachable NOMAD database in "
                     "this container. Without it the CLI in nomad/plugins/pat_cli.py "
                     "still works via docker exec.").classes("text-sm text-grey-6")
            return

        created = state.setdefault("created_token", None)
        show_box = ui.column().classes("w-full gap-1")
        user_id = ui.input("NOMAD user id (uuid)",
                           value=str(state.get("pat_user", ""))).classes("w-full")
        name = ui.input("Token name, e.g. operator-lab-pc").classes("w-full")
        scopes = ui.input("Scopes", value=", ".join(tokens.OPERATOR_SCOPES)) \
            .classes("w-full")
        with ui.row().classes("items-center gap-3"):
            days = ui.number("Valid for (days)", value=365, format="%d").classes("w-40")
            description = ui.input("Note (optional)").classes("flex-1")

        def render_created() -> None:
            show_box.clear()
            tok = state.get("created_token")
            if not tok:
                return
            with show_box:
                with ui.element("div").classes("tga-panel w-full") \
                        .style("border: 2px solid #16a34a"):
                    ui.label("Copy this now - it is not stored anywhere") \
                        .classes("text-sm font-medium")
                    ui.input("Token", value=tok["raw"]).props("readonly") \
                        .classes("w-full").style("font-family: monospace")
                    ui.label(f'Scopes: {", ".join(tok["scopes"])} - '
                             f'expires {tok["expires_at"][:10]}') \
                        .classes("text-xs text-grey-6")

        def create() -> None:
            result = tokens.create_token(
                user_id.value, name.value,
                tokens.normalise_scopes(scopes.value),
                int(days.value or 365), description.value or "")
            if not result.get("ok"):
                ui.notify(result.get("reason") or "Could not create the token",
                          type="negative", position="top")
                return
            # No page reload here: it would throw away the value that is only
            # shown once. The box below the button is enough.
            state["created_token"] = result
            state["pat_user"] = user_id.value
            ui.notify("Token created - copy it now", type="positive", position="top")
            render_created()

        ui.button("Create token", icon="vpn_key", on_click=create) \
            .props("unelevated").classes("self-start")
        render_created()

        ui.separator()
        ui.label("Existing tokens").classes("text-sm font-medium")
        listing = tokens.list_tokens(user_id.value or None)
        if not listing:
            ui.label("No tokens for this user.").classes("text-sm text-grey-5")
        for tok in listing:
            with ui.row().classes("items-center gap-2 w-full"):
                ui.icon("key" if not tok["revoked"] else "key_off") \
                    .classes("text-base " + ("text-grey-5" if tok["revoked"]
                                             else "text-green-7"))
                ui.label(tok["name"] or "(unnamed)").classes("text-sm flex-1")
                ui.label(f'{len(tok["scopes"])} scopes') \
                    .classes("text-xs text-grey-6 w-20 text-right")
                ui.label(tok["expired_at"][:10] or "-") \
                    .classes("text-xs text-grey-6 w-24 text-right")
                ui.label(tok["last_used_at"][:10] if tok["last_used_at"] else "never used") \
                    .classes("text-xs text-grey-6 w-24 text-right")
                if tok["revoked"]:
                    ui.badge("revoked", color="grey").classes("text-xs")
                else:
                    ui.button("", icon="block",
                              on_click=lambda t=tok: _revoke(t["id"])) \
                        .props("flat round dense size=sm color=grey-7") \
                        .tooltip("Revoke this token")

        def _revoke(tid: str) -> None:
            res = tokens.revoke_token(tid)
            if res.get("ok"):
                ui.notify("Token revoked", type="positive", position="top")
                ui.run_javascript("window.location.reload()")
            else:
                ui.notify(res.get("reason") or "Could not revoke",
                          type="negative", position="top")


def _queue_panel(state: Dict[str, Any]) -> None:
    summary = mailer.outbox_summary()
    with ui.element("div").classes("tga-panel w-full"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("schedule_send", color=_accent()).classes("text-2xl")
            ui.label("Queue").classes("text-lg font-medium")
            ui.badge(str(summary["count"]), color="amber" if summary["count"] else "grey")
        if summary["count"]:
            ui.label(f"{summary['count']} notification(s) waiting, oldest "
                     f"{summary['oldest'] or 'unknown'}. They go out as soon as the mail "
                     "account works.").classes("text-sm text-grey-5")
        else:
            ui.label("Nothing waiting.").classes("text-sm text-grey-5")
        box = ui.column().classes("w-full gap-1")

        def flush() -> None:
            result = mailer.flush_outbox()
            box.clear()
            with box:
                if result.get("reason"):
                    ui.label(f"Still not possible: {result['reason']}").classes("text-sm text-amber-400")
                else:
                    ui.label(f"Sent {result.get('sent', 0)}, kept {result.get('kept', 0)}."
                             ).classes("text-sm")
            ui.notify("Queue processed", position="top")

        def ask_delete() -> None:
            count = mailer.outbox_summary()["count"]
            if not count:
                ui.notify("Nothing is queued", type="info", position="top")
                return
            with ui.dialog() as dialog, ui.card().classes("gap-2"):
                ui.label(f"Delete {count} queued notification(s)?").classes("text-base")
                ui.label("They are gone for good. The requests they belong to are "
                         "not touched.").classes("text-sm text-grey-5")
                with ui.row().classes("gap-2 justify-end w-full"):
                    ui.button("Cancel", on_click=dialog.close).props("flat")
                    ui.button("Delete",
                              on_click=lambda: (mailer.outbox_clear(), dialog.close(),
                                                ui.notify(f"Deleted {count}",
                                                          type="positive", position="top"),
                                                ui.run_javascript("window.location.reload()"))
                              ).props("unelevated color=red")
            dialog.open()

        with ui.row().classes("gap-2"):
            ui.button("Send queued now", icon="outbox", on_click=flush).props("outline")
            ui.button("Delete queued", icon="delete_outline", on_click=ask_delete) \
                .props("outline color=red")
        box


def _audit_panel(state: Dict[str, Any]) -> None:
    with ui.element("div").classes("tga-panel w-full"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("history", color=_accent()).classes("text-2xl")
            ui.label("Last notifications").classes("text-lg font-medium")
        entries = list(reversed(settings_mod.sent_read(15)))
        if not entries:
            ui.label("Nothing sent or queued yet.").classes("text-sm text-grey-5")
        for entry in entries:
            status = entry.get("status", "")
            colour = {"sent": "green", "queued": "amber", "failed": "red"}.get(status, "grey")
            with ui.row().classes("items-center gap-2"):
                ui.badge(status, color=colour)
                ui.label(f"{entry.get('sent_at', '')}  {entry.get('subject', '')}  -> "
                         f"{', '.join(entry.get('to', []))}").classes("text-sm")
                if entry.get("detail"):
                    ui.label(entry["detail"]).classes("text-xs text-grey-5")


# ── endpoints: ELN download and the processing notification ─────────────────

@ui.page("/operator-login")
def page_operator_login(request: Request) -> None:
    """Send the operator EXE its identity, without a PIN.

    The EXE runs on localhost and cannot read NOMAD's cookie, so it cannot know
    who is at the instrument. This page is on NOMAD's origin: it reads the
    cookie, learns the user, mints a scoped token for exactly that user and
    forwards it to 127.0.0.1 - see operator_login.py for why the token travels
    in the URL fragment.
    """
    from fastapi.responses import HTMLResponse
    import operator_login

    token = _cookie_token(request)
    if token:
        _api["state"]()["auth"] = token

    # The identity comes from NOMAD, not from decoding the cookie: the payload is
    # unsigned, so anybody could write a name into it. whoami is also the only
    # way a plain personal access token works - user_from_token cannot decode one.
    import nomad_api
    verified = None
    if token:
        try:
            verified = nomad_api.whoami(token)
        except Exception:
            verified = None
    if not verified:
        # Nobody (recognisably) signed in: the usual sign-in card, then back here.
        user = _api["get_user"]()
        _head()
        _header("Operator sign-in", user)
        _needs_login(user, "The operator sign-in")
        return

    html = operator_login.start_page(token, request.query_params.get("port", "8080"),
                                     verified=verified)
    return HTMLResponse(html)


def _cookie_token(request: Request) -> str:
    """The session token from the cookie, decoded.

    NOMAD's GUI writes the Authorization cookie URL-encoded ("Bearer%20eyJ..."),
    and sent to the API like that it answers 401 - on the request list that
    looked like an expired session, on the download like "not allowed". The form
    decodes it too (app.fresh_token unquotes it), so the pages do the same here.
    """
    raw = str(request.cookies.get("Authorization", "") or "")
    decoded = urllib.parse.unquote(raw).strip()
    return decoded or raw.strip()


def _token_of(request: Request) -> str:
    return _cookie_token(request)


def _session_page(message: str) -> str:
    """A stand-alone page for a download that cannot draw a panel.

    A download is an ordinary page load in a new tab, so there is no page to put
    the session panel into. The poll script is the form's: the browser gets a
    fresh cookie once NOMAD is opened, and this page reloads itself then. A
    script inside a response like this one does run - unlike HTML that is added
    to an already loaded page, which the browser drops.
    """
    poll = _api.get("auth_poll_js") or ""
    return (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<title>NOMAD session</title>"
        "<style>body{font-family:system-ui,sans-serif;background:#0b1020;color:#e5e7eb;"
        "display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}"
        "div{max-width:34rem;padding:2rem;border:1px solid #334155;border-radius:12px}"
        "a{color:#a5b4fc}h2{margin-top:0;font-size:1.15rem}</style>"
        "<div><h2>NOMAD session</h2>"
        f"<p>{message}</p>"
        "<p>Open <a href='/nomad-oasis/gui' target='_blank'>NOMAD</a> once to refresh "
        "the session; this page reloads by itself afterwards.</p></div>"
        f"<script>{poll}</script></html>")


def _register_endpoints() -> None:
    """Two routes on the app's own FastAPI instance.

    They live under the same path prefix as the pages, so the existing reverse
    proxy entry covers them and the browser sends the NOMAD cookie along.
    """
    if getattr(nicegui_app, "_tga_endpoints", False):
        return
    nicegui_app._tga_endpoints = True

    @nicegui_app.get("/eln/{upload_id}")
    def download_eln(upload_id: str, request: Request):
        """The ELN package as a download, built from the entry's own data."""
        token = _token_of(request)
        raw_cookie = str(request.cookies.get("Authorization", "") or "").strip()
        if not token:
            return Response(_session_page("This tab has no NOMAD session."),
                            status_code=401, media_type="text/html")
        # Permission check through the API: only uploads this token may see are
        # read from disk (the staging volume has no per-user check of its own).
        status, response = _api["api"].api_json("GET", f"/uploads/{upload_id}", token)
        if status == 401 and raw_cookie and raw_cookie != token:
            # Zweiter Versuch mit dem Wert, wie er im Cookie steht: die GUI
            # schreibt ihn URL-kodiert, und welche Form die Instanz erwartet,
            # haengt an ihrer Version. Ein 401 hier heisst "Sitzung", nicht
            # "kein Zugriff" - vorher stand das als "not allowed" auf der Seite.
            status, response = _api["api"].api_json("GET", f"/uploads/{upload_id}", raw_cookie)
        if status == 401:
            log.warning("download %s: HTTP 401, token %s, cookie %s",
                        upload_id, _token_hint(token),
                        "url-encoded" if "%" in raw_cookie else "plain")
            return Response(_session_page("Your NOMAD session has expired."),
                            status_code=401, media_type="text/html")
        if status != 200:
            return Response("not allowed for this account", status_code=403)
        summary = entry_data.request_summary(upload_id)
        if not summary["fields"]:
            return Response("no processed data for this upload yet", status_code=404)
        window, delta = entry_data.dtg_settings(summary["fields"])
        settings = settings_mod.load_settings()
        code = str(upload_id)[:5]
        sample = summary["sample_name"] or str(
            (response.get("data") or {}).get("upload_name") or "")
        blob = eln_export.build_package(
            code=code, sample_name=sample, results=summary["results"],
            signals=summary["signals"],
            ctx={"entry_url": _gui_url(upload_id),
                 "requester": summary.get("requester", ""),
                 "operator": summary.get("operator", ""),
                 "measured_on": str(summary["fields"].get("last_processing_time") or "")[:10],
                 "exported_at": time.strftime("%Y-%m-%d %H:%M"),
                 "contacts": settings.get("recipients", {}).get("lab_contacts", {}),
                 "dtg_window": window, "dtg_delta": delta})
        filename = eln_export.package_filename(code, sample)
        return Response(blob, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{filename}"'})

    @nicegui_app.post("/internal/notify/results-ready")
    async def notify_results_ready(request: Request):
        """Called by the NOMAD plugin when a measurement has been processed.

        Answers immediately and does the work in the background: the plugin must
        not wait for mails, and the entry archive is often still being written
        when the processing call returns.
        """
        if not INTERNAL_SECRET or request.headers.get("X-TGA-Secret", "") != INTERNAL_SECRET:
            return Response("forbidden", status_code=403)
        try:
            payload = await request.json()
        except Exception:                                       # noqa: BLE001
            payload = {}
        upload_id = str((payload or {}).get("upload_id") or "")
        if not upload_id:
            return Response("upload_id missing", status_code=400)
        asyncio.create_task(_notify_when_ready(upload_id, (payload or {}).get("error", "")))
        return Response("queued", status_code=202)


async def _notify_when_ready(upload_id: str, error: str, timeout: float = 120.0) -> None:
    """Wait for the entry archive, then send the notification.

    The archive appears a moment after processing; notifying before that would
    send a mail with empty results. A failure report is sent right away because
    there is nothing to wait for.
    """
    try:
        if error:
            events.notify("processing_failed_operator",
                          {"filename": f"upload {upload_id}", "error": error,
                           "upload_url": _gui_url(upload_id)})
            return
        deadline = time.time() + timeout
        summary: Dict[str, Any] = {}
        while time.time() < deadline:
            summary = entry_data.request_summary(upload_id)
            if summary.get("results"):
                break
            await asyncio.sleep(5)
        # Einmal reicht: NOMAD verarbeitet denselben Upload mehrfach (json, gz)
        # und jede Verarbeitung meldet sich. Der Fingerabdruck beschreibt deshalb
        # den INHALT der Ergebnisse, nicht den Zeitpunkt - sonst waere jeder
        # zweite Durchlauf eine neue Mail.
        fingerprint = _results_fingerprint(summary.get("results", {}))
        if settings_mod.was_notified(upload_id) == fingerprint:
            log.info("results for %s already notified, staying quiet", upload_id)
            return
        settings_mod.mark_notified(upload_id, fingerprint)
        row = {"upload_id": upload_id, "code": upload_id[:5],
               "sample": summary.get("sample_name", ""), "created": "",
               "gui_url": _gui_url(upload_id)}
        ctx = _export_context(row, summary)
        ctx["results"] = summary.get("results", {})
        for event in ("results_ready_user", "results_ready_operator"):
            events.notify(event, ctx)
    except Exception as error:                     # noqa: BLE001
        log.exception("results notification failed for %s", upload_id)
