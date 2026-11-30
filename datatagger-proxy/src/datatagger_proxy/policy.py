"""Tool scopes, rate limiting and audit for the hosted DataTagger MCP proxy.

Kept out of ``app.py`` so the scope rules can be tested without FastAPI, and so
the same rules are readable in one place instead of being spread over two
middlewares and a register form.
"""
from __future__ import annotations

import json
import os
import time
from collections import deque
from typing import Iterable, Optional

# ── Tool classification ──────────────────────────────────────────────────────
# Mirrors the 23 tools the library registers. A tool missing here is never
# served, which is the safe direction for a list that has to stay in step.

READ_TOOLS = frozenset({
    "search_datatagger",
    "list_projects",
    "get_project",
    "list_folders",
    "get_folder",
    "list_datasets",
    "download_version_file",
    "get_folder_permissions",
    "list_metadata",
})

# Writes that do not destroy anything and that a researcher can be trusted with:
# publishing, restoring a version, attaching metadata, comparing versions.
HYBRID_WRITE_TOOLS = frozenset({
    "publish_dataset",
    "restore_dataset_version",
    "add_metadata_to_dataset",
    "compare_dataset_versions",
})

# Everything that creates, renames, uploads, shares or deletes.
FULL_WRITE_TOOLS = frozenset({
    "create_project",
    "update_project",
    "delete_project",
    "create_folder",
    "update_folder",
    "delete_folder",
    "create_dataset",
    "delete_dataset",
    "upload_dataset_file",
    "set_folder_permissions",
})

ALL_TOOLS = READ_TOOLS | HYBRID_WRITE_TOOLS | FULL_WRITE_TOOLS

PROFILES = ("r", "h", "f")
PROFILE_RANK = {"r": 0, "h": 1, "f": 2}

# The old deployment accepted X-Write-Scope with these spellings.
_WRITE_SCOPES = {
    "read": "r", "readonly": "r", "r": "r",
    "hybrid": "h", "h": "h",
    "full": "f", "f": "f",
}

# Tools that are never served by the hosted service, whatever the profile or the
# selection says. Empty the variable to serve them again.
DEFAULT_DENY_TOOLS = "delete_project"


def deny_tools() -> frozenset[str]:
    raw = os.environ.get("DT_DENY_TOOLS", DEFAULT_DENY_TOOLS)
    return frozenset(t.strip() for t in raw.split(",") if t.strip())


def normalise_profile(value: str | None) -> str:
    """A profile name or an old X-Write-Scope value; anything else is read-only."""
    if not value:
        return "r"
    v = value.strip().lower()
    v = _WRITE_SCOPES.get(v, v)
    return v if v in PROFILES else "r"


def narrow(profile: str | None, requested: str | None) -> tuple[str | None, bool]:
    """(effective profile, was narrowed) — a request may only narrow a token.

    ``profile`` is None for a token issued before the profile existed; such a
    token is limited by its own tool list, and a narrower request still applies.
    """
    wanted = _WRITE_SCOPES.get((requested or "").strip().lower())
    if not wanted:
        return profile, False
    current_rank = PROFILE_RANK.get(profile or "f", 2)
    if PROFILE_RANK[wanted] < current_rank:
        return wanted, True
    return profile, False


def profile_tools(profile: str) -> frozenset[str]:
    if profile == "f":
        return ALL_TOOLS
    if profile == "h":
        return READ_TOOLS | HYBRID_WRITE_TOOLS
    return READ_TOOLS


def effective_tools(profile: Optional[str], selected: Optional[Iterable[str]] = None) -> list[str]:
    """The tools one token may use, never wider than its profile.

    A token without a profile (issued before this existed) is limited by the
    tool list it carries; without one it is read-only.
    """
    if profile is None:
        allowed = set(selected) if selected is not None else set(READ_TOOLS)
    else:
        allowed = set(profile_tools(profile))
        if selected is not None:
            allowed &= set(selected)
    allowed &= ALL_TOOLS
    allowed -= deny_tools()
    return sorted(allowed)


# ── Audit ────────────────────────────────────────────────────────────────────


def audit(event: str, **fields) -> None:
    """Append one JSONL record. A broken path must never break the service."""
    path = os.environ.get("DT_AUDIT_LOG", "")
    if not path:
        return
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event, **fields}
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ── Rate limiting ────────────────────────────────────────────────────────────


class RateLimiter:
    """Sliding window per key, in process. Enough for two replicas behind one
    proxy; not a substitute for a real edge limit."""

    def __init__(self, limit: int, window: float = 60.0) -> None:
        self.limit = max(0, limit)
        self.window = window
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        if self.limit == 0:            # 0 disables the limit
            return True
        now = time.time()
        hits = self._hits.setdefault(key, deque())
        while hits and now - hits[0] > self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        return True
