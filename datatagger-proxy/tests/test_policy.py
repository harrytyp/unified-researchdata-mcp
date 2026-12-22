"""Offline tests for the proxy policy and the HTTP surface it guards.

Run:  python tests/test_policy.py
Needs: mcp, httpx, fastapi, uvicorn, starlette, and the datatagger-mcp library
importable (installed or via PYTHONPATH).
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

os.environ.setdefault("MCP_JWT_SECRET", "test-secret-not-a-real-one")
os.environ.setdefault("DT_AUDIT_LOG", "")   # keep the tests from writing files

from datatagger_proxy import policy            # noqa: E402
from datatagger_proxy.jwt_token import encode_token, decode_token  # noqa: E402


# ── Policy ───────────────────────────────────────────────────────────────────


def test_tool_classes_cover_the_library():
    """The 23 tools of the library, split without gaps or overlap."""
    assert len(policy.READ_TOOLS) == 9
    assert len(policy.HYBRID_WRITE_TOOLS) == 4
    assert len(policy.FULL_WRITE_TOOLS) == 10
    assert len(policy.ALL_TOOLS) == 23
    assert not (policy.READ_TOOLS & policy.HYBRID_WRITE_TOOLS)
    assert not (policy.READ_TOOLS & policy.FULL_WRITE_TOOLS)
    assert not (policy.HYBRID_WRITE_TOOLS & policy.FULL_WRITE_TOOLS)


def test_profiles_are_nested():
    r = policy.profile_tools("r")
    h = policy.profile_tools("h")
    f = policy.profile_tools("f")
    assert r < h < f


def test_read_profile_has_no_writes():
    tools = policy.effective_tools("r")
    assert set(tools) == set(policy.READ_TOOLS)
    assert "publish_dataset" not in tools
    assert "create_dataset" not in tools


def test_hybrid_profile_can_publish_but_not_delete():
    tools = set(policy.effective_tools("h"))
    assert "publish_dataset" in tools
    assert "add_metadata_to_dataset" in tools
    assert "delete_dataset" not in tools
    assert "create_dataset" not in tools


def test_delete_project_is_denied_by_default():
    for profile in policy.PROFILES:
        assert "delete_project" not in policy.effective_tools(profile)
    assert policy.deny_tools() == frozenset({"delete_project"})


def test_deny_list_is_configurable(monkeypatch):
    monkeypatch.setenv("DT_DENY_TOOLS", "delete_dataset, set_folder_permissions")
    tools = policy.effective_tools("f")
    assert "delete_project" in tools          # no longer denied
    assert "delete_dataset" not in tools
    assert "set_folder_permissions" not in tools


def test_selection_can_only_narrow(monkeypatch):
    monkeypatch.setenv("DT_DENY_TOOLS", "")
    picked = {"search_datatagger", "create_dataset"}
    # asking for a write the profile forbids does not grant it
    assert policy.effective_tools("r", picked) == ["search_datatagger"]
    # asking for a subset of a full profile keeps only the subset
    assert policy.effective_tools("f", picked) == ["create_dataset", "search_datatagger"]


def test_unknown_tool_names_are_dropped(monkeypatch):
    monkeypatch.setenv("DT_DENY_TOOLS", "")
    assert policy.effective_tools("f", {"delete_everything"}) == []


def test_narrow_only_ever_lowers():
    assert policy.narrow("f", "read") == ("r", True)
    assert policy.narrow("h", "readonly") == ("r", True)
    assert policy.narrow("r", "full") == ("r", False)      # widening refused
    assert policy.narrow("h", "full") == ("h", False)
    assert policy.narrow("h", "") == ("h", False)
    assert policy.narrow("h", "nonsense") == ("h", False)


def test_legacy_token_without_profile_keeps_its_tools():
    tools = policy.effective_tools(None, ["list_projects", "create_dataset"])
    assert tools == ["create_dataset", "list_projects"]
    assert policy.effective_tools(None) == sorted(policy.READ_TOOLS)


def test_rate_limiter_window():
    limiter = policy.RateLimiter(2, window=60)
    assert limiter.allow("a")
    assert limiter.allow("a")
    assert not limiter.allow("a")
    assert limiter.allow("b")            # other key unaffected


def test_rate_limiter_zero_disables():
    limiter = policy.RateLimiter(0)
    assert all(limiter.allow("a") for _ in range(50))


# ── Token ────────────────────────────────────────────────────────────────────


def test_token_roundtrip_carries_profile_and_scope():
    token = encode_token("https://datatagger.ub.tum.de", "KEY", profile="h",
                         enabled_tools=["list_projects"])
    payload = decode_token(token)
    assert payload["u"] == "https://datatagger.ub.tum.de"
    assert payload["k"] == "KEY"
    assert payload["p"] == "h"
    assert payload["t"] == ["list_projects"]


def test_tampered_and_expired_tokens_are_refused():
    token = encode_token("https://x", "KEY", profile="f")
    body, sig = token.split(".", 1)
    assert decode_token(body + "." + ("0" * len(sig))) is None
    expired = encode_token("https://x", "KEY", profile="f", expiry_days=-1)
    assert decode_token(expired) is None


def test_base64_padding_variants_decode():
    """Tokens are unpadded; every length modulo 4 must still round-trip."""
    for base_url in ["https://a", "https://datatagger.ub.tum.de", "https://x.example.org/api"]:
        for key in ["K", "KEY-0123456789", "K" * 40]:
            token = encode_token(base_url, key, profile="r", expiry_days=1)
            payload = decode_token(token)
            assert payload and payload["u"] == base_url and payload["k"] == key


# ── HTTP surface ─────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    from datatagger_proxy.app import app
    # localhost is on the library's DNS-rebinding allow-list; the default
    # "testserver" host is not, and the MCP app answers 400 for it.
    with TestClient(app, base_url="http://localhost") as c:
        yield c


def test_status_route(client):
    body = client.get("/status").json()
    assert body["service"] == "datatagger-mcp"
    assert body["profiles"] == ["r", "h", "f"]
    assert body["denied_tools"] == ["delete_project"]


def test_mcp_without_token_is_401(client):
    for method in ("initialize", "tools/list"):
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method},
                        headers={"accept": "application/json, text/event-stream"})
        assert r.status_code == 401, f"{method}: expected 401, got {r.status_code}"
        assert r.json()["error"]["code"] == -32001
    r = client.post("/mcp?token=", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={"accept": "application/json, text/event-stream"})
    assert r.status_code == 401


def test_mcp_with_broken_token_is_401(client):
    r = client.post("/mcp?token=garbage", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers={"accept": "application/json, text/event-stream"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == -32001


def test_mcp_read_profile_serves_only_reads(client):
    token = encode_token("https://datatagger.ub.tum.de", "KEY", profile="r")
    tools = _tools(client.post(f"/mcp?token={token}",
                               json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                               headers={"accept": "application/json, text/event-stream"}))
    assert set(tools) == set(policy.READ_TOOLS)


def test_mcp_write_call_is_refused_for_read_token(client):
    token = encode_token("https://datatagger.ub.tum.de", "KEY", profile="r")
    r = client.post(f"/mcp?token={token}",
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                          "params": {"name": "create_dataset", "arguments": {}}},
                    headers={"accept": "application/json, text/event-stream"})
    assert "not enabled" in r.text


def test_x_write_scope_narrows_but_never_widens(client):
    full = encode_token("https://datatagger.ub.tum.de", "KEY", profile="f")
    narrowed = _tools(client.post(f"/mcp?token={full}",
                                  json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
                                  headers={"accept": "application/json, text/event-stream",
                                           "x-write-scope": "read"}))
    assert set(narrowed) == set(policy.READ_TOOLS)

    read_only = encode_token("https://datatagger.ub.tum.de", "KEY", profile="r")
    widened = _tools(client.post(f"/mcp?token={read_only}",
                                 json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
                                 headers={"accept": "application/json, text/event-stream",
                                          "x-write-scope": "full"}))
    assert set(widened) == set(policy.READ_TOOLS)


def _tools(response):
    """tool names from a Streamable-HTTP answer (SSE or plain JSON)."""
    text = response.text
    for line in text.splitlines():
        if line.startswith("data: "):
            text = line[6:]
            break
    return [t["name"] for t in json.loads(text)["result"]["tools"]]


def _accepting_key(monkeypatch):
    async def accepting(base_url, api_key):
        return 200, ""
    import datatagger_proxy.app as app_module
    monkeypatch.setattr(app_module, "_validate_key", accepting)


def test_register_step_two_issues_a_scoped_token(client, monkeypatch):
    """The profile form posts validated=1; the token must carry the profile."""
    _accepting_key(monkeypatch)
    r = client.post("/register", data={
        "api_key": "KEY", "base_url": "https://datatagger.ub.tum.de",
        "validated": "1", "profile": "h",
        "tools": ["search_datatagger", "publish_dataset", "create_dataset"],
    })
    assert r.status_code == 200
    assert "&middot;" in r.text and "hybrid" in r.text
    token = r.text.split("token=")[1].split("<")[0].split("&")[0]
    payload = decode_token(token)
    assert payload["p"] == "h"
    # create_dataset is a full write, so asking for it under "h" must not grant it
    assert payload["t"] == ["publish_dataset", "search_datatagger"]


def test_register_full_profile_still_denies_delete_project(client, monkeypatch):
    _accepting_key(monkeypatch)
    r = client.post("/register", data={
        "api_key": "KEY", "base_url": "https://datatagger.ub.tum.de",
        "validated": "1", "profile": "f", "tools": ["all"],
    })
    token = r.text.split("token=")[1].split("<")[0].split("&")[0]
    payload = decode_token(token)
    assert payload["p"] == "f"
    assert "delete_project" not in payload["t"]
    assert len(payload["t"]) == len(policy.ALL_TOOLS) - 1


def test_register_rejects_an_empty_selection(client, monkeypatch):
    _accepting_key(monkeypatch)
    r = client.post("/register", data={
        "api_key": "KEY", "base_url": "https://datatagger.ub.tum.de",
        "validated": "1", "profile": "r", "tools": ["create_dataset"],
    })
    assert r.status_code == 400
    assert "Nothing selected" in r.text


def test_register_validated_flag_cannot_skip_key_check(client, monkeypatch):
    async def rejecting(base_url, api_key):
        return 401, ""
    import datatagger_proxy.app as app_module
    monkeypatch.setattr(app_module, "_validate_key", rejecting)
    r = client.post("/register", data={
        "api_key": "junk", "base_url": "https://datatagger.ub.tum.de",
        "validated": "1", "profile": "f", "tools": ["all"],
    })
    assert r.status_code == 401
    assert "token=" not in r.text


def test_register_refuses_private_base_url(client, monkeypatch):
    monkeypatch.delenv("DT_ALLOW_PRIVATE_BASE_URLS", raising=False)
    r = client.post("/register", data={
        "api_key": "junk", "base_url": "http://127.0.0.1:9",
        "validated": "1", "profile": "r",
    })
    assert r.status_code == 400
    assert "public internet address" in r.text


def test_register_private_base_url_allowed_with_opt_in(client, monkeypatch):
    monkeypatch.setenv("DT_ALLOW_PRIVATE_BASE_URLS", "1")
    _accepting_key(monkeypatch)
    r = client.post("/register", data={
        "api_key": "KEY", "base_url": "http://127.0.0.1:9",
        "validated": "1", "profile": "r", "tools": ["list_projects"],
    })
    assert r.status_code == 200
    assert "token=" in r.text


def test_client_ip_uses_the_proxy_written_hop():
    import datatagger_proxy.app as app_module
    scope = {"type": "http",
             "headers": [(b"x-forwarded-for", b"203.0.113.9, 198.51.100.4")],
             "client": ("10.0.0.1", 1234)}
    assert app_module._client_ip(scope) == "198.51.100.4"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
