"""Photos the lab attaches to its drop-off instructions.

These are OPERATOR material, not requester uploads: the lab photographs how a
sample should be handed in (labelled crucible, packaging, the shelf in room MW
2228) and the form shows those photos next to the drop-off address and sends
them with the request confirmation.

Storage is deliberately boring - files in the config directory, referenced by
name from the settings. That keeps them out of the archive (they describe the
lab's process, not one measurement) and lets an operator replace one photo
without touching any request.
"""

from __future__ import annotations

import imghdr
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .settings import DATA_DIR

PHOTO_DIR = Path(DATA_DIR) / "dropoff-photos"

# What a phone camera produces, nothing else. SVG is excluded on purpose: it can
# carry script and these files are served back to the browser.
ALLOWED_TYPES = {
    "jpeg": (".jpg", "image/jpeg"),
    "png": (".png", "image/png"),
    "gif": (".gif", "image/gif"),
    "webp": (".webp", "image/webp"),
}

MAX_BYTES = 8 * 1024 * 1024
MAX_PHOTOS = 6

SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,120}$")


class PhotoError(ValueError):
    """A photo was rejected - the message is meant for the operator."""


def _ensure_dir() -> Path:
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    return PHOTO_DIR


def sniff(data: bytes) -> Optional[str]:
    """Real image type from the bytes, never from the client's file name.

    Magic-number check instead of ``imghdr``: that module is deprecated since
    3.11 and gone in 3.13, and the container's 3.12 would only hide it.
    """
    head = data[:16]
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def check(data: bytes) -> str:
    """Validate an upload and return the detected type."""
    if not data:
        raise PhotoError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise PhotoError(
            f"The photo is {len(data) / 1024 / 1024:.1f} MB - the limit is "
            f"{MAX_BYTES // 1024 // 1024} MB. Please use a smaller one.")
    kind = sniff(data)
    if not kind:
        raise PhotoError("That is not a JPEG, PNG, GIF or WebP image.")
    return kind


def list_photos() -> List[Dict[str, Any]]:
    """Existing photos, newest last, with the size a caller wants to show."""
    if not PHOTO_DIR.is_dir():
        return []
    out = []
    for path in sorted(PHOTO_DIR.iterdir()):
        if not path.is_file() or not SAFE_NAME.match(path.name):
            continue
        kind = sniff(path.read_bytes()[:64])
        if not kind:
            continue
        out.append({
            "name": path.name,
            "size": path.stat().st_size,
            "type": kind,
            "mime": ALLOWED_TYPES[kind][1],
            "modified": time.strftime("%Y-%m-%d %H:%M",
                                      time.localtime(path.stat().st_mtime)),
        })
    return out


def store(data: bytes, original_name: str = "") -> str:
    """Save a photo and return its stored name.

    The stored name is generated, not taken from the upload: a client-supplied
    name can contain path separators or collide with an existing photo, and a
    predictable name ("dropoff-1.jpg") would let one operator silently
    overwrite what another one put there.
    """
    kind = check(data)
    if len(list_photos()) >= MAX_PHOTOS:
        raise PhotoError(
            f"There are already {MAX_PHOTOS} photos - remove one before adding another.")
    _ensure_dir()
    extension = ALLOWED_TYPES[kind][0]
    stem = re.sub(r"[^A-Za-z0-9]+", "-",
                  Path(original_name or "photo").stem).strip("-").lower()[:40] or "photo"
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{stem}{extension}"
    target = PHOTO_DIR / name
    counter = 1
    while target.exists():
        name = f"{time.strftime('%Y%m%d-%H%M%S')}-{stem}-{counter}{extension}"
        target = PHOTO_DIR / name
        counter += 1
    target.write_bytes(data)
    return name


def path_for(name: str) -> Optional[Path]:
    """Resolve a stored name, refusing anything that escapes the photo dir."""
    if not name or not SAFE_NAME.match(name):
        return None
    candidate = (PHOTO_DIR / name).resolve()
    try:
        candidate.relative_to(PHOTO_DIR.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def read(name: str) -> Optional[bytes]:
    path = path_for(name)
    return path.read_bytes() if path else None


def remove(name: str) -> bool:
    path = path_for(name)
    if not path:
        return False
    path.unlink()
    return True


def as_data_uri(name: str) -> str:
    """A data URI for the form, so the browser needs no extra route."""
    import base64

    data = read(name)
    if not data:
        return ""
    kind = sniff(data[:64]) or "png"
    return f"data:{ALLOWED_TYPES[kind][1]};base64,{base64.b64encode(data).decode()}"
