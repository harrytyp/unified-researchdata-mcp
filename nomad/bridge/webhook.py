#!/usr/bin/env python3
"""
elabFTW → NOMAD Webhook.

A lightweight HTTP endpoint that receives elabFTW experiment IDs and
creates corresponding NOMAD entries. Designed to be called from elabFTW
custom links/buttons.

Usage:
  # From elabFTW extra field / button:
  # "Send to NOMAD" → https://researchmcp.duckdns.org/integrations/import/42

  # Direct API call:
  curl -X POST https://researchmcp.duckdns.org/integrations/import \\
    -H "Content-Type: application/json" \\
    -d '{"experiment_id": 42}'

Returns NOMAD URL for the created entry.
"""

import json
import os
import sys
from urllib.parse import quote

import requests
import yaml


def load_config():
    """Load shared config from the NOMAD plugin directory."""
    paths = [
        '/app/plugins/three_way_sync/config.yaml',
        os.path.join(os.path.dirname(__file__), 'config.yaml'),
    ]
    for path in paths:
        if os.path.exists(path):
            with open(path) as f:
                return yaml.safe_load(f)
    return {}


def import_experiment(experiment_id, config=None):
    """Import an elabFTW experiment into NOMAD and return the NOMAD entry URL.

    Steps:
    1. Fetch experiment from elabFTW API
    2. Create NOMAD upload (if needed)
    3. Create NOMAD entry with external_id set
    4. Write NOMAD URL back into elabFTW experiment
    """
    if config is None:
        config = load_config()

    elab = config.get('elabftw', {})
    nomad_cfg = config.get('nomad', {})

    elab_url = elab.get('api_url', 'https://elntest.ub.tum.de/api/v2')
    elab_key = elab.get('api_key', '')
    nomad_url = nomad_cfg.get('api_url', 'http://localhost:8000/nomad-oasis/api/v1')
    nomad_key = nomad_cfg.get('api_key', '')

    # Step 1: Fetch from elabFTW
    headers = {"Authorization": elab_key}
    resp = requests.get(
        f"{elab_url}/experiments/{experiment_id}?format=json&json=true",
        headers=headers, timeout=15,
    )
    if resp.status_code != 200:
        return {"error": f"elabFTW returned HTTP {resp.status_code}"}

    exp = resp.json()
    title = exp.get('title', exp.get('name', f'elabFTW Experiment {experiment_id}'))

    # Step 2: Create NOMAD upload
    nomad_headers = {"Authorization": f"Bearer {nomad_key}"} if nomad_key else {}
    upload_resp = requests.post(
        f"{nomad_url}/uploads",
        headers=nomad_headers,
        json={"upload_name": f"elabFTW Import: {title[:50]}"},
        timeout=15,
    )
    if upload_resp.status_code not in (200, 201):
        return {"error": f"NOMAD upload failed: HTTP {upload_resp.status_code}"}

    upload_id = upload_resp.json().get('upload_id') or upload_resp.json().get('pid')

    # Step 3: Create NOMAD entry
    entry_payload = {
        "entry_name": title,
        "data": {
            "m_def": "nomad_external_eln_integrations.schema_packages.elabftw:elabftw_schema.ElabftwProject",
            "project_url": f"https://elntest.ub.tum.de/experiments.php?mode=view&id={experiment_id}",
            "api_key": elab_key,
            "Sync_Project": True,
        },
        "metadata": {
            "external_id": str(experiment_id),
        }
    }
    entry_resp = requests.post(
        f"{nomad_url}/uploads/{upload_id}/archive",
        headers=nomad_headers,
        json=entry_payload,
        timeout=30,
    )
    if entry_resp.status_code not in (200, 201):
        return {"error": f"NOMAD entry creation: HTTP {entry_resp.status_code}"}

    entry_data = entry_resp.json()
    entry_id = entry_data.get('entry_id') or entry_data.get('pid')

    # Step 4: Write NOMAD link back into elabFTW
    nomad_entry_url = f"https://researchmcp.duckdns.org/nomad-oasis/gui/user/uploads/entry/{upload_id}/{entry_id}"
    requests.put(
        f"{elab_url}/experiments/{experiment_id}",
        headers=headers,
        json={"extra_fields": {"NOMAD URL": nomad_entry_url}},
        timeout=15,
    )

    return {
        "status": "ok",
        "elabftw_id": experiment_id,
        "nomad_entry_id": entry_id,
        "nomad_upload_id": upload_id,
        "nomad_url": nomad_entry_url,
        "title": title,
    }




# === eLabFTW 6.1 outgoing webhooks (signed, idempotent receiver) ===
#
# eLabFTW 6.1+ POSTs a small JSON body ({event, event_id, id, team, url, at,
# actor}) with three headers:
#   X-Elabftw-Event, X-Elabftw-Delivery, X-Elabftw-Signature (sha256=<hmac>).
# The receiver below verifies the HMAC-SHA256 over the raw bytes, deduplicates
# retries by delivery id, ignores events caused by our own API key (echo loop)
# and imports experiment events into NOMAD. Deliveries are retried by eLabFTW
# for ~15 minutes, so the idempotency set is bounded (in-memory, latest 2048
# delivery ids; a restart forgets old retries, which is acceptable because a
# re-import is prevented by the external_id check in NOMAD).

import collections as _collections
import hashlib as _hashlib
import hmac as _hmac
import threading as _threading

_SEEN_DELIVERIES: "_collections.OrderedDict[str, bool]" = _collections.OrderedDict()
_SEEN_LOCK = _threading.Lock()
_SEEN_MAX = 2048

EXPERIMENT_EVENTS = ("experiment.created", "experiment.updated", "experiment.status_changed")


def verify_signature(secret: str, raw_body: bytes, signature_header: str | None) -> bool:
    """Constant-time check of the X-Elabftw-Signature header (``sha256=<hex>``)."""
    if not secret or not signature_header:
        return False
    expected = "sha256=" + _hmac.new(
        secret.encode("utf-8"), raw_body, _hashlib.sha256
    ).hexdigest()
    return _hmac.compare_digest(expected, str(signature_header).strip())


def remember_delivery(delivery_id: str) -> bool:
    """Record a delivery id; return True the first time, False for a retry."""
    if not delivery_id:
        return True
    with _SEEN_LOCK:
        if delivery_id in _SEEN_DELIVERIES:
            return False
        _SEEN_DELIVERIES[delivery_id] = True
        while len(_SEEN_DELIVERIES) > _SEEN_MAX:
            _SEEN_DELIVERIES.popitem(last=False)
        return True


def _header(headers, name: str) -> str | None:
    """Case-insensitive header lookup that works for Flask headers and plain dicts."""
    if headers is None:
        return None
    value = None
    try:
        value = headers.get(name)
    except Exception:  # noqa: BLE001
        value = None
    if value is None:
        try:
            lowered = {str(k).lower(): v for k, v in dict(headers).items()}
            value = lowered.get(name.lower())
        except Exception:  # noqa: BLE001
            value = None
    return None if value is None else str(value)


def handle_event(event: dict, config: dict | None = None) -> tuple[int, dict]:
    """Handle one verified webhook payload. Returns (HTTP status, JSON body)."""
    if config is None:
        config = load_config()
    event_name = str((event or {}).get("event") or "")
    actor = (event or {}).get("actor") or {}
    own_key_id = str((config.get("elabftw") or {}).get("api_key_id") or "")
    if own_key_id and str(actor.get("apikey_id") or "") == own_key_id:
        return 200, {"status": "ignored", "reason": "event caused by this integration's own API key"}
    if event_name not in EXPERIMENT_EVENTS:
        return 200, {"status": "ignored", "reason": f"event {event_name!r} not handled"}
    entity_id = (event or {}).get("id")
    if entity_id is None or str(entity_id).strip() == "":
        return 400, {"error": "webhook payload has no entity id"}
    result = import_experiment(str(entity_id), config)
    if isinstance(result, dict) and "error" in result:
        return 502, result
    return 200, {
        "status": "ok",
        "event": event_name,
        "elabftw_id": str(entity_id),
        "nomad_entry_id": result.get("nomad_entry_id") if isinstance(result, dict) else None,
    }


def receive(headers, raw_body: bytes, config: dict | None = None) -> tuple[int, dict]:
    """Full receiver: verify signature, deduplicate, dispatch. Framework-agnostic."""
    if config is None:
        config = load_config()
    secret = (config.get("elabftw") or {}).get("webhook_secret") or os.environ.get(
        "ELABFTW_WEBHOOK_SECRET", ""
    )
    if not secret:
        return 503, {"error": "webhook secret not configured (elabftw.webhook_secret or ELABFTW_WEBHOOK_SECRET)"}
    signature = _header(headers, "X-Elabftw-Signature")
    if not verify_signature(str(secret), raw_body or b"", signature):
        return 401, {"error": "invalid or missing X-Elabftw-Signature"}
    try:
        event = json.loads((raw_body or b"").decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return 400, {"error": f"payload is not valid JSON: {exc}"}
    if not isinstance(event, dict):
        return 400, {"error": "payload must be a JSON object"}
    delivery_id = (_header(headers, "X-Elabftw-Delivery") or event.get("event_id") or "").strip()
    if not remember_delivery(delivery_id):
        return 200, {"status": "duplicate", "delivery": delivery_id}
    return handle_event(event, config)


# === WSGI/ASGI app for serving behind Caddy ===

try:
    from flask import Flask, request, jsonify, redirect

    app = Flask(__name__)

    @app.route("/integrations/import", methods=["POST"])
    def webhook_import():
        """POST webhook: import an elabFTW experiment."""
        data = request.get_json(force=True) or {}
        exp_id = data.get("experiment_id") or request.args.get("id")
        if not exp_id:
            return jsonify({"error": "Missing experiment_id"}), 400
        result = import_experiment(str(exp_id))
        if "error" in result:
            return jsonify(result), 500
        return jsonify(result)

    @app.route("/integrations/import/<path:exp_id>", methods=["GET", "POST"])
    def webhook_import_path(exp_id):
        """GET or POST with experiment ID in URL path."""
        result = import_experiment(str(exp_id))
        if "error" in result:
            return jsonify(result), 500
        # If GET from browser, redirect to the NOMAD entry
        if request.method == "GET" and "nomad_url" in result:
            return redirect(result["nomad_url"])
        return jsonify(result)

    @app.route("/integrations/health")
    def health():
        return jsonify({"status": "ok", "service": "elabftw-nomad-bridge"})

    @app.route("/webhooks/elabftw", methods=["POST"])
    def elabftw_webhook():
        """Native eLabFTW 6.1 outgoing webhook receiver (signed, idempotent)."""
        raw = request.get_data(cache=True) or b""
        status_code, body = receive(request.headers, raw)
        return jsonify(body), status_code

except ImportError:
    app = None
    print("Flask not available. Run: pip install flask")
    print("The webhook server needs Flask to run.")


# === CLI mode ===

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        # Run as HTTP server
        port = int(sys.argv[2]) if len(sys.argv) > 2 else 8081
        if app:
            app.run(host="0.0.0.0", port=port, debug=False)
        else:
            print("Flask required for serve mode.")
            sys.exit(1)
    elif len(sys.argv) > 1:
        # Import specific experiment from CLI
        result = import_experiment(sys.argv[1])
        print(json.dumps(result, indent=2))
    else:
        print("Usage:")
        print("  python3 webhook.py serve [port]     # Start webhook server")
        print("  python3 webhook.py <experiment_id>   # Import experiment")
        print("  curl ...                             # POST to /integrations/import")
