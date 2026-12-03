"""The notification texts.

English on purpose: they go to operators, requesters and outside collaborators,
and the lab works in English.

Each builder returns ``(subject, text, html)``. The plain text version carries
every fact on its own - HTML only adds links and bold text for the two cases
where a mail client shows it, so nothing is lost in a text-only reader.

Style rules kept from the form app: no em dashes, short sentences, the concrete
action first (what to write on the sample, where to bring it, which link to
open).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .entry_data import segment_lines

Message = tuple          # (subject, text, html)


def _line(label: str, value: Any) -> str:
    return f"{label}: {value}" if value not in (None, "") else ""


def _dropoff_photo_names() -> List[str]:
    """Names of the lab's hand-in photos, for attaching to the mails.

    Names only: the mailer reads the bytes when it builds the message, so a
    photo removed between building the context and sending it simply is not
    attached instead of failing the whole notification.
    """
    try:
        from notify import dropoff
        return [photo["name"] for photo in dropoff.list_photos()]
    except Exception:  # noqa: BLE001 - a missing photo must never block a mail
        return []


def _parameter_lines(params: Optional[Dict[str, Any]]) -> List[str]:
    """The parameter overview both the operator and the requester get.

    The operator reads this to set the instrument up, the requester to check the
    submission - same list, so a disagreement is visible in the same words.
    """
    params = params or {}
    lines: List[str] = []
    for label, value in (
        ("Atmosphere", params.get("atmosphere")),
        ("Gas flows", params.get("gas_flows")),
        ("Mass spectrometer", params.get("ms_coupling")),
        ("Sample mass", params.get("sample_mass")),
        ("Estimated run time", params.get("runtime")),
    ):
        text = _line(label, value)
        if text:
            lines.append(text)

    segments = params.get("segments") or []
    if segments:
        program = ["Temperature program"] + [
            "  " + line for line in segment_lines(segments)]
        lines.append("\n".join(program))
    # Liste zurueckgeben, nicht einen fertigen Text: der Aufrufer haengt die
    # Bloecke selbst zusammen (ein zurueckgegebener String wurde hier schon
    # einmal Zeichen fuer Zeichen ausgegeben).
    return [line for line in lines if line]


def _esc(value: Any) -> str:
    return (str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _html(subject: str, paragraphs: List[str], bullets: Optional[List[str]] = None,
          action: Optional[Dict[str, str]] = None,
          action_label: str = "", raw: Optional[List[str]] = None) -> str:
    """Small HTML body: paragraphs, an optional list, one button-like link.

    ``raw`` lines are inserted unescaped - only for the warning block, whose
    emphasis has to survive. Everything from the request goes through ``_esc``.
    """
    parts = [f"<h2>{_esc(subject)}</h2>"]
    parts += [f"<p>{_esc(p)}</p>" for p in paragraphs if p]
    parts += [line for line in (raw or []) if line]
    if bullets:
        parts.append("<ul>" + "".join(f"<li>{_esc(b)}</li>" for b in bullets) + "</ul>")
    if action:
        for label, url in action.items():
            parts.append(f'<p><a href="{_esc(url)}">{_esc(label)}</a></p>')
    parts.append('<hr><p style="color:#666;font-size:12px">'
                 'Automatic message from the TGA request system. '
                 'Please do not reply to the operator address directly, '
                 'use the contacts listed above.</p>')
    return "\n".join(parts)


def _contacts_text(contacts: Optional[Dict[str, str]]) -> str:
    contacts = contacts or {}
    pedro = contacts.get("pedro") or contacts.get("consultation", "")
    luca = contacts.get("luca") or ""
    lines = []
    if pedro:
        lines.append(f"  Pedro Braun: {pedro}")
    if luca:
        lines.append(f"  Luca Reichert: {luca}")
    return "\n".join(lines)


def _contacts_html(contacts: Optional[Dict[str, str]]) -> str:
    """The same contacts as clickable mailto links (HTML part of a mail)."""
    contacts = contacts or {}
    pedro = contacts.get("pedro") or ""
    luca = contacts.get("luca") or ""
    links = []
    if pedro:
        links.append(f'<a href="mailto:{_esc(pedro)}">Pedro Braun</a> ({_esc(pedro)})')
    if luca:
        links.append(f'<a href="mailto:{_esc(luca)}">Luca Reichert</a> ({_esc(luca)})')
    return " or ".join(links)


def _exception_flags(ctx: Dict[str, Any]) -> tuple:
    """Is this request a metallic sample, an MS-coupled one, or both?

    The flags travel in the context when the caller knows them. They are also
    readable from the consultation reasons the form sent: a request only lands
    in those two groups after a consultation, so a caller that builds the
    context from the NOMAD entry alone still produces the right warning.
    """
    reasons = " ".join(str(reason).lower() for reason in (ctx.get("consultation") or []))
    params = ctx.get("parameters") or {}
    coupled = str(params.get("ms_coupling") or "").lower().startswith("coupled")
    metal = bool(ctx.get("metallic")) or "metallic" in reasons
    ms = bool(ctx.get("ms_coupling")) or coupled or "mass-spectrometer" in reasons
    return metal, ms


def _subject_prefix(metal: bool, ms: bool) -> str:
    """The subject tag an operator can filter on - one glance, no reading."""
    if metal and ms:
        return "[METAL+MS] "
    if metal:
        return "[METAL] "
    if ms:
        return "[MS] "
    return ""


def _warning_lines(metal: bool, ms: bool) -> List[str]:
    """The plaintext warning section for the operator mail (empty if neither)."""
    lines: List[str] = []
    if metal:
        lines += ["", *METAL_WARNING]
    if ms:
        lines += ["", *MS_WARNING]
    return lines


def _warning_paragraphs(metal: bool, ms: bool) -> List[str]:
    """The same warnings for the HTML part - as its own paragraphs."""
    out: List[str] = []
    if metal:
        out += [f'<strong style="color:#b45309">{METAL_WARNING[0]}</strong>',
                *METAL_WARNING[1:]]
    if ms:
        out += [f'<strong style="color:#b45309">{MS_WARNING[0]}</strong>',
                *MS_WARNING[1:]]
    return out


# The warning block. The sign is written as an escape, so the source file stays
# plain ASCII where it matters and no editor can turn the sign into a dash.
WARN_SIGN = "\u26a0"
METAL_WARNING = (
    f"{WARN_SIGN} METALLIC SAMPLE - alumina crucible, confirm before starting",
    "  Metallic samples need an aluminium crucible. Check that one is available "
    "and order it if not.",
    "  Do not start the run before the requester confirmed the measurement with "
    "the lab.",
)
MS_WARNING = (
    f"{WARN_SIGN} MS COUPLING - manual workflow, prepare the coupling before starting",
    "  The mass spectrometer has to be prepared by hand for this run. It is not "
    "part of the standard setup.",
    "  The requester agreed this with the lab before submitting.",
)


# ── request created ─────────────────────────────────────────────────────────

def request_created_operator(ctx: Dict[str, Any]) -> Message:
    """Goes to the operators: what to write on the sample and how it is set up."""
    code = ctx.get("code", "")
    sample = ctx.get("sample_name", "")
    # Der Betreff-Praefix ist der einzige Hinweis, den ein Operator ohne
    # Oeffnen der Mail sieht: [METAL] / [MS] / [METAL+MS].
    metal, ms = _exception_flags(ctx)
    subject = f"{_subject_prefix(metal, ms)}[TGA] New request {code} - {sample}".strip()
    params = _parameter_lines(ctx.get("parameters"))
    consultation = ctx.get("consultation") or []

    text_lines = [
        f"A new TGA request was submitted and is waiting for measurement.",
        "",
        f"Sample code: {code}",
        f"Write this code on the sample and on the crucible.",
        f"Sample name: {sample}",
        f"Requester: {ctx.get('requester', '')} <{ctx.get('requester_email', '')}>",
    ]
    # Warnungen stehen bewusst VOR den Parametern: was zu tun ist, vor dem
    # Setup. Plaintext, damit sie auch ohne HTML-Client ankommen.
    warnings = _warning_lines(metal, ms)
    if warnings:
        text_lines += ["", *warnings]
    text_lines += ["", "Parameters", *params]
    if consultation:
        text_lines += ["", "Needs agreement with the lab before it runs",
                       *[f"  - {reason}" for reason in consultation]]
    if ctx.get("drop_off"):
        text_lines += ["", "Sample drop-off (agreed by email)", ctx.get("drop_off", "")]
    text_lines += ["", "NOMAD entry", ctx.get("entry_url", "")]
    action = {"Open the NOMAD entry": ctx.get("entry_url", "")} if ctx.get("entry_url") else None
    html = _html(subject, [
        "A new TGA request was submitted and is waiting for measurement.",
        f"Write sample code {code} on the sample and on the crucible.",
        f"Requester: {ctx.get('requester', '')} <{ctx.get('requester_email', '')}>",
    ], bullets=params, action=action, raw=_warning_paragraphs(metal, ms))
    return subject, "\n".join(text_lines), html


def request_created_user(ctx: Dict[str, Any]) -> Message:
    """Goes to the requester: what to write on the sample, where to bring it."""
    code = ctx.get("code", "")
    sample = ctx.get("sample_name", "")
    # Kein Praefix fuer den Antragsteller: er weiss, was er beantragt hat.
    subject = f"[TGA] Request received: {sample} ({code})".strip()
    params = _parameter_lines(ctx.get("parameters"))
    contacts = ctx.get("contacts") or {}

    text_lines = [
        "Your TGA request was submitted.",
        "",
        f"Sample code: {code}",
        f"Write this code on the sample you hand in, so it can be matched to this request.",
        "",
        "Next step",
        "Agree the drop-off with the lab by email before you bring the sample in:",
        _contacts_text(contacts) or "  (contacts are not configured yet)",
        "",
        "Drop-off address",
        ctx.get("drop_off", ""),
        "",
        "Your parameters",
        *params,
    ]
    if ctx.get("consultation"):
        text_lines += ["", "The lab has to confirm these points before the measurement:",
                       *[f"  - {reason}" for reason in ctx.get("consultation")]]
    text_lines += ["", "NOMAD entry", ctx.get("entry_url", "")]
    # Fragen sollen nicht im Nichts landen: die Kontakte gehoeren in jede
    # Bestaetigung, nicht nur in die Ergebnis-Mail.
    text_lines += ["", "Questions about this measurement?",
                   "Write to the lab:", _contacts_text(contacts)
                   or "  (contacts are not configured yet)"]
    action = {"Open your request in NOMAD": ctx.get("entry_url", "")} if ctx.get("entry_url") else None
    html = _html(subject, [
        f"Your TGA request for {sample} was submitted.",
        f"Write sample code {code} on the sample you hand in.",
        "Agree the drop-off with the lab by email before you bring the sample in.",
        "Drop-off: " + (ctx.get("drop_off") or "").replace("\n", ", "),
        "Questions about this measurement? Write to the lab.",
    ], bullets=params, action=action,
        raw=[f"<p>{_contacts_html(contacts)}</p>"] if _contacts_html(contacts) else None)
    return subject, "\n".join(text_lines), html


# ── results ready ───────────────────────────────────────────────────────────

def _result_lines(results: Optional[Dict[str, Any]]) -> List[str]:
    results = results or {}
    lines = []
    for label, key in (("Mass loss", "mass_loss"),
                       ("Onset (Td5)", "td5"),
                       ("Onset (Td10)", "td10"),
                       ("Residue", "residue"),
                       ("Sample mass", "sample_mass"),
                       ("Crucible", "pan")):
        text = _line(label, results.get(key))
        if text:
            lines.append(text)
    return lines


def results_ready_user(ctx: Dict[str, Any]) -> Message:
    """Goes to the requester: the measurement is done, here is how to get it."""
    sample = ctx.get("sample_name", "")
    code = ctx.get("code", "")
    subject = f"[TGA] Results ready: {sample} ({code})".strip()
    results = _result_lines(ctx.get("results"))
    eln_action = {}
    if ctx.get("elabftw_url"):
        eln_action["Open the entry in eLabFTW"] = ctx["elabftw_url"]
    elif ctx.get("elabftw_instance"):
        eln_action["Open your eLabFTW"] = ctx["elabftw_instance"]
    if ctx.get("download_url"):
        eln_action["Download the data package"] = ctx["download_url"]

    text_lines = [
        "The measurement of your sample is finished.",
        "",
        f"Sample code: {code}",
        f"Sample name: {sample}",
        "",
        "Results",
        *results,
        "",
        "Curves and raw data",
        "The NOMAD entry has the mass and DTG curves, the cleaned DTG curve and "
        "all result values.",
        ctx.get("entry_url", ""),
        "",
        "Take it into your ELN",
    ]
    if ctx.get("elabftw_url"):
        text_lines.append(f"  The entry was pushed to eLabFTW: {ctx['elabftw_url']}")
    else:
        text_lines.append("  Push the entry to your eLabFTW from the request page "
                          "(choose your instance, team and API key there).")
    if ctx.get("requests_url"):
        text_lines.append(f"  Your requests: {ctx['requests_url']}")
    if ctx.get("download_url"):
        text_lines.append(f"  Or download the package for a manual upload: {ctx['download_url']}")
    text_lines += ["", "Questions about the measurement",
                   _contacts_text(ctx.get("contacts")) or "  (contacts are not configured yet)"]
    action = dict(eln_action)
    if ctx.get("entry_url"):
        action["Open the entry in NOMAD"] = ctx["entry_url"]
    html = _html(subject, [
        f"The measurement of {sample} is finished.",
        "The curves and every result value are in the NOMAD entry.",
        "You can pull the entry into your ELN from the request page, or download "
        "the data package for a manual upload.",
    ], bullets=results, action=action)
    return subject, "\n".join(text_lines), html


def results_ready_operator(ctx: Dict[str, Any]) -> Message:
    """Short note to the operators: the run is processed and in NOMAD."""
    sample = ctx.get("sample_name", "")
    code = ctx.get("code", "")
    subject = f"[TGA] Processed: {sample} ({code})".strip()
    text_lines = [
        "The measurement was processed automatically.",
        "",
        f"Sample code: {code}",
        f"Sample name: {sample}",
        _line("Residue", (ctx.get("results") or {}).get("residue")),
        "",
        "NOMAD entry",
        ctx.get("entry_url", ""),
    ]
    action = {"Open the NOMAD entry": ctx.get("entry_url", "")} if ctx.get("entry_url") else None
    html = _html(subject, ["The measurement was processed automatically."],
                 bullets=_result_lines(ctx.get("results")), action=action)
    return subject, "\n".join([line for line in text_lines if line is not None]), html


def processing_failed_operator(ctx: Dict[str, Any]) -> Message:
    """A run could not be processed - the operators have to look at the file."""
    # Der Betreff muss auch dann etwas sagen, wenn kein Datei- und kein
    # Probenname bekannt ist: eine leere Betreffzeile faellt im Postfach nicht auf.
    what = ctx.get("filename") or ctx.get("sample_name") or ctx.get("code") or "unknown file"
    subject = f"[TGA] Processing failed: {what}".strip()
    text_lines = [
        "The automatic processing of a measurement failed.",
        "",
        _line("File", ctx.get("filename")),
        _line("Sample", ctx.get("sample_name")),
        _line("Error", ctx.get("error")),
        "",
        "Upload in NOMAD",
        ctx.get("upload_url", "") or ctx.get("entry_url", ""),
    ]
    action = {"Open the upload": ctx.get("upload_url", "")} if ctx.get("upload_url") else None
    html = _html(subject, ["The automatic processing of a measurement failed.",
                           f"Error: {ctx.get('error', '')}"], action=action)
    return subject, "\n".join(text_lines), html


def moved_to_elabftw(ctx: Dict[str, Any]) -> Message:
    """Confirmation that the entry was pushed into an ELN."""
    sample = ctx.get("sample_name", "")
    subject = f"[TGA] Exported to eLabFTW: {sample} ({ctx.get('code', '')})".strip()
    text_lines = [
        "The measurement was exported to eLabFTW.",
        "",
        _line("Sample", sample),
        _line("Instance", ctx.get("elabftw_instance")),
        _line("Team", ctx.get("elabftw_team")),
        _line("Experiment", ctx.get("elabftw_url")),
        _line("Exported by", ctx.get("exported_by")),
        "",
        "NOMAD entry",
        ctx.get("entry_url", ""),
    ]
    action = {}
    if ctx.get("elabftw_url"):
        action["Open the eLabFTW experiment"] = ctx["elabftw_url"]
    if ctx.get("entry_url"):
        action["Open the NOMAD entry"] = ctx["entry_url"]
    html = _html(subject, ["The measurement was exported to eLabFTW."],
                 bullets=[f"Instance: {ctx.get('elabftw_instance', '')}",
                          f"Experiment: {ctx.get('elabftw_url', '')}"],
                 action=action or None)
    return subject, "\n".join(text_lines), html


BUILDERS = {
    "request_created_operator": request_created_operator,
    "request_created_user": request_created_user,
    "results_ready_user": results_ready_user,
    "results_ready_operator": results_ready_operator,
    "processing_failed_operator": processing_failed_operator,
    "moved_to_elabftw": moved_to_elabftw,
}

# Who gets which event. "operators" is the list from the settings, "requester"
# is the address stored with the request.
DEFAULT_AUDIENCE = {
    "request_created_operator": "operators",
    "request_created_user": "requester",
    "results_ready_user": "requester",
    "results_ready_operator": "operators",
    "processing_failed_operator": "operators",
    "moved_to_elabftw": "requester",
}
