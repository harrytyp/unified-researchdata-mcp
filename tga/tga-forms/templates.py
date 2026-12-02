"""Saved request templates for the TGA form (DIT-196).

The requester builds a form once and wants it back next month: same sample
class, same temperature program, same comments. A template is exactly the form
state minus the fields that belong to one specific sample.

Storage is a JSON file on the shared volume (``TGA_CONFIG_DIR``), next to the
mail settings, so it survives a container rebuild. Templates are per requester:
the file is keyed by the NOMAD user id, never by a name, and one requester
cannot see another's list.

What a template deliberately does NOT keep:

- ``sample_name`` - it names one sample, not a procedure class.
- ``requester_email`` / ``notify_requester`` - a per-person decision.
- ``rules_ack`` / ``consulted`` - a confirmation that has to be given for every
  request, not inherited from an old one. Restoring them would let a stale
  "yes" stand in for a fresh check against the sample in hand.
- ``last_suggestion`` - derived UI state.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
import uuid
from typing import Any, Dict, List, Optional

# Where the shared volume is mounted. Same variable as notify.settings uses, so
# tests can point both at one harmless directory.
DATA_DIR = os.environ.get("TGA_CONFIG_DIR", "/data")
TEMPLATES_FILE = os.path.join(DATA_DIR, "templates.json")

# Form keys a template stores. Everything else is per-sample or a confirmation.
KEPT_KEYS = (
    # Kein gas_flow_rate/balance_flow_rate: die Purge-Fluesse sind
    # die Einstellung des Labors in der Bediener-App, nicht Teil des Antrags.
    "crucible_type", "gas_atmosphere",
    "procedure_name", "comments",
    "mass_unit", "temp_unit", "rate_unit", "time_unit", "flow_unit",
    "metallic", "ms_coupling",
)
# A template's own record. Not part of the restored form state.
META_KEYS = ("id", "name", "created", "used", "last_used", "source")


def _read(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: str, data: Dict[str, Any]) -> None:
    """Atomic write, same pattern as notify.settings (tmp + fsync + replace)."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=directory, delete=False, suffix=".tmp")
    try:
        json.dump(data, handle, indent=1, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    finally:
        handle.close()
    os.replace(handle.name, path)


def _normalise_segments(segments: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Keep the shape the form works with, drop nothing / never invent values."""
    out: List[Dict[str, Any]] = []
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        out.append({
            "type": seg.get("type") or "ramp",
            "end_temp": seg.get("end_temp"),
            "rate": seg.get("rate"),
            "duration_min": seg.get("duration_min"),
            "flow_rate": seg.get("flow_rate"),
        })
    return out


def snapshot(form: Dict[str, Any], segments: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """The part of a form state that is worth keeping as a template."""
    kept = {key: (form or {}).get(key) for key in KEPT_KEYS}
    kept["segments"] = _normalise_segments(segments)
    return kept


def list_templates(user_id: str, path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Templates of one requester, most recently used first.

    ``used`` counts how often one was applied, so the caller can group the list
    into "often used" (used twice or more) without a second file.
    """
    path = path or TEMPLATES_FILE
    all_users = _read(path)
    entries = all_users.get(user_id) or []
    if not isinstance(entries, list):
        return []
    clean = [e for e in entries if isinstance(e, dict) and e.get("name")]
    return sorted(clean, key=lambda e: (
        -int(e.get("used") or 0),
        -float(e.get("last_used") or 0),
    ))


def save_template(user_id: str, name: str, form: Dict[str, Any],
                  segments: Optional[List[Dict[str, Any]]],
                  source: str = "form",
                  path: Optional[str] = None) -> Dict[str, Any]:
    """Store a template. Saving under an existing name replaces that entry.

    Replacing instead of adding a second entry with the same name matters: the
    list is read by name, and two identical names make the wrong one apply.
    """
    name = (name or "").strip()
    if not name:
        raise ValueError("A template needs a name.")
    if not user_id:
        raise ValueError("A template belongs to a requester.")
    path = path or TEMPLATES_FILE
    all_users = _read(path)
    entries = all_users.setdefault(user_id, [])
    if not isinstance(entries, list):
        entries = all_users[user_id] = []
    record = snapshot(form, segments)
    now = time.time()
    for entry in entries:
        if isinstance(entry, dict) and entry.get("name") == name:
            entry.update(record)
            entry["source"] = source
            entry["updated"] = now
            _write(path, all_users)
            return entry
    entry = {
        "id": uuid.uuid4().hex[:10],
        "name": name,
        "created": now,
        "used": 0,
        "last_used": 0.0,
        "source": source,
    }
    entry.update(record)
    entries.append(entry)
    _write(path, all_users)
    return entry


def delete_template(user_id: str, template_id: str,
                    path: Optional[str] = None) -> bool:
    path = path or TEMPLATES_FILE
    all_users = _read(path)
    entries = all_users.get(user_id) or []
    if not isinstance(entries, list):
        return False
    keep = [e for e in entries
            if not (isinstance(e, dict) and e.get("id") == template_id)]
    if len(keep) == len(entries):
        return False
    all_users[user_id] = keep
    _write(path, all_users)
    return True


def mark_used(user_id: str, template_id: str, path: Optional[str] = None) -> bool:
    """Count one application. This is what makes it "often used"."""
    path = path or TEMPLATES_FILE
    all_users = _read(path)
    entries = all_users.get(user_id) or []
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and entry.get("id") == template_id:
            entry["used"] = int(entry.get("used") or 0) + 1
            entry["last_used"] = time.time()
            _write(path, all_users)
            return True
    return False


def apply_template(template: Dict[str, Any], form: Dict[str, Any],
                   segments: Optional[List[Dict[str, Any]]]) -> tuple:
    """Restore a template into the current form state.

    Returns ``(form, segments)``. The per-sample and confirmation keys keep
    whatever the form has now - see the module docstring for why.
    """
    out = dict(form or {})
    for key in KEPT_KEYS:
        if key in (template or {}):
            out[key] = template[key]
    new_segments = _normalise_segments((template or {}).get("segments")) or list(segments or [])
    return out, new_segments


def from_nomad_entry(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Build a template from a NOMAD TgaMeasurement entry (the import path).

    Only fields the entry actually carries are taken; a missing one stays
    missing so the form shows its own default instead of an invented value.
    """
    if not isinstance(entry, dict):
        return None
    data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
    sample = data.get("sample") if isinstance(data.get("sample"), dict) else {}

    form: Dict[str, Any] = {}
    for key in ("crucible_type", "gas_atmosphere",
                "procedure_name", "comments",
                "metallic", "ms_coupling",
                # DIT-293: the flags are part of the request, so an imported
                # request carries them back into the form with the rest.
                "destructive_ack", "sample_reusable"):
        if data.get(key) not in (None, ""):
            form[key] = data[key]
    segments = []
    for seg in data.get("temperature_segments") or []:
        if not isinstance(seg, dict):
            continue
        mdef = str(seg.get("m_def") or "").lower()
        if "isothermal" in mdef:
            seg_type = "isothermal"
        elif "massflow" in mdef or "mass_flow" in mdef:
            seg_type = "mass_flow"
        elif "balanceflow" in mdef or "balance_flow" in mdef:
            seg_type = "balance_flow"
        else:
            seg_type = "ramp"
        segments.append({
            "type": seg_type,
            "end_temp": seg.get("end_temp"),
            "rate": seg.get("rate"),
            "duration_min": seg.get("duration_min"),
            "flow_rate": seg.get("flow_rate"),
        })
    if not form and not segments:
        return None
    # The sample name is the only thing worth carrying as a suggestion for the
    # template's name, never as stored form state.
    suggested = str(sample.get("sample_name") or "").strip()
    return {
        "name": (suggested or "Imported request")[:60],
        "form": form,
        "segments": segments,
    }
