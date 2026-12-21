"""Tests for the eLabFTW 6.1 webhook receiver in ``webhook.py`` (no Flask/network needed).

    python nomad/bridge/test_webhook_receiver.py
    pytest nomad/bridge/test_webhook_receiver.py
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import webhook  # noqa: E402

SECRET = "6f1e0c2a9b7d4e3f8a5c1b0d9e2f7a4c3b6d5e8f1a0c9b2d7e4f3a6c5b8d1e0f"


def sign(raw: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def event_payload(event: str = "experiment.created", event_id: str = "evt-1",
                  entity_id: int = 42, apikey_id=None) -> bytes:
    return json.dumps({
        "event": event,
        "event_id": event_id,
        "id": entity_id,
        "team": 1,
        "url": f"https://eln.example.org/api/v2/experiments/{entity_id}",
        "at": "2026-12-21T10:00:00+00:00",
        "actor": {"userid": 4, "apikey_id": apikey_id},
    }).encode("utf-8")


class WebhookReceiverTests(unittest.TestCase):
    def setUp(self) -> None:
        self.calls: list[str] = []
        self._orig_import = webhook.import_experiment
        webhook.import_experiment = lambda exp_id, config=None: (
            self.calls.append(str(exp_id)) or {"status": "ok", "nomad_entry_id": "E-1"}
        )
        self.config = {"elabftw": {"webhook_secret": SECRET, "api_key_id": "7"}}

    def tearDown(self) -> None:
        webhook.import_experiment = self._orig_import

    def test_signature_accepts_only_matching_hmac(self) -> None:
        raw = event_payload()
        self.assertTrue(webhook.verify_signature(SECRET, raw, sign(raw)))
        self.assertFalse(webhook.verify_signature(SECRET, raw, sign(raw, "other-secret")))
        self.assertFalse(webhook.verify_signature(SECRET, raw, ""))
        self.assertFalse(webhook.verify_signature(SECRET, raw + b" ", sign(raw)))
        self.assertFalse(webhook.verify_signature("", raw, sign(raw)))

    def test_missing_secret_is_503(self) -> None:
        status, body = webhook.receive({}, event_payload(), {"elabftw": {}})
        self.assertEqual(status, 503)
        self.assertIn("secret", body["error"])

    def test_bad_signature_is_401_and_does_not_import(self) -> None:
        raw = event_payload()
        status, body = webhook.receive({"X-Elabftw-Signature": "sha256=00"}, raw, self.config)
        self.assertEqual(status, 401)
        self.assertEqual(self.calls, [])

    def test_valid_experiment_event_imports_once(self) -> None:
        raw = event_payload(event_id="evt-42")
        headers = {"X-Elabftw-Event": "experiment.created", "X-Elabftw-Delivery": "evt-42",
                   "X-Elabftw-Signature": sign(raw)}
        status, body = webhook.receive(headers, raw, self.config)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(self.calls, ["42"])

    def test_retry_with_same_delivery_is_deduplicated(self) -> None:
        raw = event_payload(event_id="evt-43")
        headers = {"X-Elabftw-Delivery": "evt-43", "X-Elabftw-Signature": sign(raw)}
        self.assertEqual(webhook.receive(headers, raw, self.config)[1]["status"], "ok")
        status, body = webhook.receive(headers, raw, self.config)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "duplicate")
        self.assertEqual(self.calls, ["42"])

    def test_other_events_are_ignored(self) -> None:
        raw = event_payload(event="item.created", event_id="evt-44")
        status, body = webhook.receive({"X-Elabftw-Signature": sign(raw)}, raw, self.config)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ignored")
        self.assertEqual(self.calls, [])

    def test_own_api_key_events_are_skipped(self) -> None:
        raw = event_payload(apikey_id=7, event_id="evt-45")
        status, body = webhook.receive({"X-Elabftw-Signature": sign(raw)}, raw, self.config)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ignored")
        self.assertEqual(self.calls, [])

    def test_invalid_json_is_400(self) -> None:
        raw = b"not-json"
        status, body = webhook.receive({"X-Elabftw-Signature": sign(raw)}, raw, self.config)
        self.assertEqual(status, 400)

    def test_import_error_becomes_502(self) -> None:
        webhook.import_experiment = lambda exp_id, config=None: {"error": "NOMAD upload failed: HTTP 500"}
        raw = event_payload(event_id="evt-46")
        status, body = webhook.receive({"X-Elabftw-Signature": sign(raw)}, raw, self.config)
        self.assertEqual(status, 502)


if __name__ == "__main__":
    unittest.main(verbosity=2)
