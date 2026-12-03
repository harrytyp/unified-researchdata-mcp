"""Checks for the operator drop-off photos (DIT-285, corrected).

No server, no browser: the module and the mail are tested directly, because the
question is "does an operator upload reach the requester" and that is decided in
these functions.

Run:  python check_dropoff.py
"""

import base64
import os
import shutil
import struct
import sys
import tempfile
import zlib

BASE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="dropoff-check-")
os.environ["TGA_CONFIG_DIR"] = TMP
sys.path.insert(0, BASE)

PASS, FAIL = [], []


def _assert(value, msg):
    assert value, msg


def check(name, fn):
    try:
        fn()
    except AssertionError as exc:
        FAIL.append((name, str(exc) or "assertion failed"))
        print(f"  FAIL  {name}: {exc}")
    except Exception as exc:  # noqa: BLE001
        FAIL.append((name, f"{type(exc).__name__}: {exc}"))
        print(f"  FAIL  {name}: {type(exc).__name__}: {exc}")
    else:
        PASS.append(name)
        print(f"  ok    {name}")


def png_bytes(width=8, height=8, colour=(200, 30, 40)) -> bytes:
    """A real PNG, so the magic-number check has something to accept."""
    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + bytes(colour) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def jpeg_bytes() -> bytes:
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 64 + b"\xff\xd9"


from notify import dropoff  # noqa: E402  (needs TGA_CONFIG_DIR first)

print("1. a photo an operator adds is accepted and stored")
check("store a real PNG", lambda: dropoff.store(png_bytes(), "hand-in.png"))
check("photo is listed", lambda: _assert(dropoff.list_photos(), "no photo listed"))


def test_stored_name_is_generated():
    name = dropoff.store(png_bytes(), "../../etc/passwd.png")
    assert "/" not in name and ".." not in name, f"unsafe name: {name}"
    assert name.endswith(".png"), name


check("a hostile file name is neutralised", test_stored_name_is_generated)


def test_type_from_bytes():
    fake = b"<html><script>alert(1)</script></html>"
    try:
        dropoff.store(fake, "innocent.png")
    except dropoff.PhotoError as exc:
        assert "JPEG" in str(exc) or "not a" in str(exc), str(exc)
    else:
        raise AssertionError("a non-image was accepted")


check("a renamed HTML file is rejected", test_type_from_bytes)


def test_oversized():
    big = png_bytes() + b"\x00" * (dropoff.MAX_BYTES + 10)
    try:
        dropoff.store(big, "big.png")
    except dropoff.PhotoError as exc:
        assert "limit" in str(exc), str(exc)
    else:
        raise AssertionError("an oversized photo was accepted")


check("an oversized photo is rejected with a reason", test_oversized)


def test_path_escape():
    assert dropoff.path_for("../../../../etc/passwd") is None, "path escape allowed"
    assert dropoff.path_for("nonexistent.png") is None, "missing file resolved"


check("path traversal resolves to nothing", test_path_escape)


def test_limit():
    for index in range(dropoff.MAX_PHOTOS + 4):
        try:
            dropoff.store(png_bytes(width=2, height=2), f"p{index}.png")
        except dropoff.PhotoError:
            break
    assert len(dropoff.list_photos()) <= dropoff.MAX_PHOTOS, \
        f"{len(dropoff.list_photos())} photos stored, limit {dropoff.MAX_PHOTOS}"


check(f"never more than {dropoff.MAX_PHOTOS} photos", test_limit)


def test_data_uri():
    photos = dropoff.list_photos()
    assert photos, "no photo to render"
    uri = dropoff.as_data_uri(photos[0]["name"])
    assert uri.startswith("data:image/"), uri[:40]
    head, payload = uri.split(",", 1)
    assert base64.b64decode(payload)[:4] == b"\x89PNG", "payload is not the PNG"


check("the form gets a usable data URI", test_data_uri)


def test_removal():
    photos = dropoff.list_photos()
    assert photos, "nothing to remove"
    name = photos[0]["name"]
    assert dropoff.remove(name) is True, "removal returned False"
    assert name not in [p["name"] for p in dropoff.list_photos()], "still listed"
    assert not (dropoff.PHOTO_DIR / name).exists(), "file still on disk"


check("removing a photo removes the file", test_removal)

print("\n2. the photos reach the requester's mail")


def test_mail_carries_the_photos():
    """The confirmation mail is built with the photos attached.

    Builds the real message instead of sending it: the question is whether the
    attachment is there, not whether an SMTP server is reachable.
    """
    from notify import mailer, settings as settings_mod, templates
    settings = settings_mod.load_settings()
    ctx = {"code": "12345", "sample_name": "Probe 1", "requester": "Kolja",
           "requester_email": "k@example.org", "notify_requester": True,
           "entry_url": "https://example.org/e", "upload_url": "https://example.org/u",
           "requests_url": "https://example.org/requests",
           "drop_off": "Room MW 2228", "contacts": {}, "consultation": [],
           "parameters": {}, "results": {}, "dropoff_photos": []}

    attachments = [(p["name"], dropoff.read(p["name"])) for p in dropoff.list_photos()]
    assert attachments, "no photo to attach"

    subject, text, html = templates.request_created_user(ctx)
    message = mailer.build_message(subject, text, ["k@example.org"], settings,
                                   html=html, attachments=attachments)
    names = [part.get_filename() for part in message.walk()
             if part.get_content_disposition() == "attachment"]
    assert names, "the mail carries no attachment"
    assert len(names) == len(attachments), f"{len(names)} of {len(attachments)} attached"
    for name in names:
        assert name.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")), name


check("the confirmation mail carries the photos", test_mail_carries_the_photos)


def test_mail_without_photos():
    from notify import mailer as m2, settings as s2, templates as t2
    ctx = {"code": "1", "sample_name": "X", "requester": "Y", "requester_email": "y@e.org",
           "notify_requester": True, "entry_url": "https://e.org/a",
           "upload_url": "https://e.org/a", "requests_url": "https://e.org/r",
           "drop_off": "Room", "contacts": {}, "consultation": [], "parameters": {},
           "results": {}, "dropoff_photos": []}
    subject, text, html = t2.request_created_user(ctx)
    message = m2.build_message(subject, text, ["y@e.org"], s2.load_settings(), html=html)
    assert message["Subject"], "empty subject"
    assert "Room" in text, "drop-off address missing from the body"


check("a mail without photos still works", test_mail_without_photos)

print()
print(f"ERGEBNIS: {len(PASS)} bestanden, {len(FAIL)} fehlgeschlagen")
if FAIL:
    for name, err in FAIL:
        print(f"  - {name}: {err}")
    sys.exit(1)
shutil.rmtree(TMP, ignore_errors=True)
print("ALLE DROPOFF-CHECKS BESTANDEN")
