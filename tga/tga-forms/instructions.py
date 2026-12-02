"""Photos for the lab instructions the operators maintain (DIT-285).

The form shows a few instructions that belong to the lab, not to the requester:
how to prepare the sample, how the crucible is handled and where the pan goes.
Some of that is easier to show than to describe, so an operator can attach a
photo with a caption to each instruction.

Storage lives next to the other form state on the shared volume
(``TGA_CONFIG_DIR`` / ``DATA_DIR``)::

    <data>/instructions/<photo-id>.<ext>
    <data>/instructions/index.json

The index is a small mapping ``instruction id -> [photo record]``. A photo
record carries the generated file name, the caption and the order. Missing
directory, missing index or a broken index all mean the same thing: no photos.
That is the state of a fresh install and must never stop the form from
starting.

Only the people who may open the admin page may change the photos. The check
is the existing one from :mod:`notify.settings`; this module does not invent a
second permission model.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import uuid
from typing import Any, Dict, List, Optional

from notify import settings as settings_mod

# The instructions the form renders. Keep the ids stable: the index is keyed by
# them, so renaming one would orphan its photos.
INSTRUCTIONS = (
    {"id": "sample_prep", "title": "Sample preparation"},
    {"id": "crucible_handling", "title": "Crucible handling"},
    {"id": "pan_placement", "title": "Pan placement"},
)
INSTRUCTION_TITLES = {item["id"]: item["title"] for item in INSTRUCTIONS}

MAX_PHOTO_BYTES = 5 * 1024 * 1024
ALLOWED_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
_MIME_BY_EXTENSION = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def _config_dir() -> str:
    """The shared data directory, read at call time so tests can redirect it."""
    return (os.environ.get("TGA_CONFIG_DIR")
            or getattr(settings_mod, "DATA_DIR", "")
            or "/data")


def instructions_dir(base_dir: Optional[str] = None) -> str:
    """The directory holding the photos and their index."""
    return base_dir or os.path.join(_config_dir(), "instructions")


def index_path(base_dir: Optional[str] = None) -> str:
    return os.path.join(instructions_dir(base_dir), "index.json")


def can_edit(user: Optional[Dict[str, Any]]) -> bool:
    """May this account change the instruction photos?

    Exactly the gate of the admin page. Operators who are meant to maintain the
    photos are administrators in the form's settings; a requester only sees.
    """
    return settings_mod.is_admin(user)


def _read_index(base_dir: Optional[str] = None) -> Dict[str, List[Dict[str, Any]]]:
    try:
        with open(index_path(base_dir), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: Dict[str, List[Dict[str, Any]]] = {}
    for key, value in data.items():
        if isinstance(value, list):
            out[str(key)] = [item for item in value if isinstance(item, dict)]
    return out


def load_index(base_dir: Optional[str] = None) -> Dict[str, List[Dict[str, Any]]]:
    """The whole index. An unreadable or absent file is an empty index."""
    return _read_index(base_dir)


def _write_index(data: Dict[str, List[Dict[str, Any]]],
                 base_dir: Optional[str] = None) -> None:
    path = index_path(base_dir)
    if not data:
        # Back to the fresh-install state instead of leaving an empty file.
        try:
            os.remove(path)
        except OSError:
            pass
        return
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=directory, delete=False, suffix=".tmp")
    try:
        json.dump(data, handle, indent=1, ensure_ascii=False, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    finally:
        handle.close()
    os.replace(handle.name, path)


def _normalise_instruction(instruction_id: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(instruction_id or "").strip())
    if not value or value in (".", ".."):
        raise ValueError("an instruction id is required")
    return value


def _extension(filename: str, data: bytes) -> str:
    ext = os.path.splitext(os.path.basename(str(filename or "")))[1].lower()
    if not ext:
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            ext = ".png"
        elif data.startswith(b"\xff\xd8\xff"):
            ext = ".jpg"
        elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            ext = ".webp"
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("photo must be a PNG, JPG/JPEG or WebP image")
    return ext


def _as_bytes(data: Any) -> bytes:
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    if hasattr(data, "read"):
        return bytes(data.read() or b"")
    raise ValueError("photo data is required")


def photo_path(record: Dict[str, Any], base_dir: Optional[str] = None) -> str:
    """Absolute path of one photo. Only the generated file name is trusted."""
    name = os.path.basename(str((record or {}).get("file") or ""))
    return os.path.join(instructions_dir(base_dir), name)


def mime_for(record: Dict[str, Any]) -> str:
    ext = os.path.splitext(str((record or {}).get("file") or ""))[1].lower()
    return _MIME_BY_EXTENSION.get(ext, "application/octet-stream")


def read_photo_file(record: Dict[str, Any], base_dir: Optional[str] = None) -> bytes:
    """Read one photo's bytes; a missing/broken file yields b"" for the UI."""
    try:
        with open(photo_path(record, base_dir), "rb") as handle:
            return handle.read()
    except OSError:
        return b""


def _order(record: Dict[str, Any]) -> int:
    try:
        return int(record.get("order"))
    except (TypeError, ValueError):
        return 0


def list_photos(instruction_id: str, base_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """Photos of one instruction, in display order."""
    key = _normalise_instruction(instruction_id)
    photos = _read_index(base_dir).get(key) or []
    return sorted(photos, key=lambda item: (_order(item),
                                           float(item.get("added") or 0),
                                           str(item.get("id") or "")))


def save_photo(instruction_id: str, data: Any, filename: str = "",
               caption: str = "", order: Optional[int] = None,
               base_dir: Optional[str] = None) -> Dict[str, Any]:
    """Store one uploaded photo and return its index record.

    The file name is generated, never taken from the browser: the extension is
    validated (and detected from the bytes when missing), the size is capped and
    the caption/order live in the index.
    """
    key = _normalise_instruction(instruction_id)
    blob = _as_bytes(data)
    if not blob:
        raise ValueError("the photo is empty")
    if len(blob) > MAX_PHOTO_BYTES:
        raise ValueError(f"photo is larger than {MAX_PHOTO_BYTES // (1024 * 1024)} MB")
    ext = _extension(filename, blob)

    index = _read_index(base_dir)
    current = index.get(key) or []
    photo_id = uuid.uuid4().hex
    if order is None:
        order = max((_order(item) for item in current), default=-1) + 1
    record = {
        "id": photo_id,
        "file": photo_id + ext,
        "caption": str(caption or "").strip(),
        "order": int(order),
        "added": time.time(),
    }

    directory = instructions_dir(base_dir)
    os.makedirs(directory, exist_ok=True)
    target = os.path.join(directory, record["file"])
    handle = tempfile.NamedTemporaryFile("wb", dir=directory, delete=False,
                                         suffix=".tmp")
    try:
        handle.write(blob)
        handle.flush()
        os.fsync(handle.fileno())
    finally:
        handle.close()
    try:
        os.chmod(handle.name, 0o600)
        os.replace(handle.name, target)
        current.append(record)
        index[key] = current
        _write_index(index, base_dir)
    except Exception:
        try:
            os.remove(handle.name)
        except OSError:
            pass
        try:
            os.remove(target)
        except OSError:
            pass
        raise
    return dict(record)


def update_photo(instruction_id: str, photo_id: str,
                 caption: Optional[str] = None, order: Optional[int] = None,
                 base_dir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Change a photo's caption and/or order. Returns None when it is gone."""
    key = _normalise_instruction(instruction_id)
    index = _read_index(base_dir)
    entries = index.get(key) or []
    for record in entries:
        if str(record.get("id")) != str(photo_id):
            continue
        if caption is not None:
            record["caption"] = str(caption).strip()
        if order is not None:
            record["order"] = int(order)
        index[key] = entries
        _write_index(index, base_dir)
        return dict(record)
    return None


def reorder_photos(instruction_id: str, photo_ids: List[str],
                   base_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """Set the display order from ``photo_ids``; unknown ids stay at the end."""
    key = _normalise_instruction(instruction_id)
    index = _read_index(base_dir)
    entries = index.get(key) or []
    by_id = {str(record.get("id")): record for record in entries}
    ordered: List[Dict[str, Any]] = []
    for photo_id in photo_ids:
        record = by_id.pop(str(photo_id), None)
        if record is not None:
            ordered.append(record)
    ordered.extend(record for record in entries
                   if str(record.get("id")) in by_id)
    for position, record in enumerate(ordered):
        record["order"] = position
    if entries:
        index[key] = ordered
        _write_index(index, base_dir)
    return [dict(record) for record in ordered]


def delete_photo(instruction_id: str, photo_id: str,
                 base_dir: Optional[str] = None) -> bool:
    """Delete one photo and its index entry. False when there was nothing."""
    key = _normalise_instruction(instruction_id)
    index = _read_index(base_dir)
    entries = index.get(key) or []
    keep = [record for record in entries
            if str(record.get("id")) != str(photo_id)]
    if len(keep) == len(entries):
        return False
    for record in entries:
        if str(record.get("id")) == str(photo_id):
            try:
                os.remove(photo_path(record, base_dir))
            except OSError:
                pass
            break
    if keep:
        index[key] = keep
    else:
        index.pop(key, None)
    _write_index(index, base_dir)
    return True


def read_photo(instruction_id: str, photo_id: str,
               base_dir: Optional[str] = None) -> Optional[bytes]:
    """Read a photo by instruction and photo id (used by checks and the UI)."""
    key = _normalise_instruction(instruction_id)
    for record in (_read_index(base_dir).get(key) or []):
        if str(record.get("id")) == str(photo_id):
            return read_photo_file(record, base_dir)
    return None
