"""Standalone check for the instruction photos (DIT-285).

    python check_instructions.py

Starts nothing. Points ``TGA_CONFIG_DIR`` at a scratch directory and exercises
the storage functions directly: save a real (tiny) PNG, read it back, inspect
the index (caption + order), delete it, and confirm that the file and the index
entry are gone again.
"""
import base64
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRATCH = tempfile.mkdtemp(prefix="tga_instructions_")
# Must be set before importing instructions: the module reads the shared data
# directory from the same variable the form uses in production.
os.environ["TGA_CONFIG_DIR"] = SCRATCH
sys.path.insert(0, HERE)

import instructions  # noqa: E402

fails = []


def check(label, cond, detail=""):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}'
          + (f" - {detail}" if detail else ""))
    if not cond:
        fails.append(label)


# A 1x1 transparent PNG - real image bytes, small enough to keep the check
# readable. The PNG signature is asserted below so a typo cannot pass silently.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII=")
INSTRUCTION = "sample_prep"
CAPTION = "Place the sample in the middle of the pan"

print("== 1. Fresh install: no photos, no index ==")
check("no index file yet", not os.path.exists(instructions.index_path()), instructions.index_path())
check("empty index", instructions.load_index() == {}, instructions.load_index())
check("no photos for the instruction", instructions.list_photos(INSTRUCTION) == [])
check("the PNG is a real PNG", PNG.startswith(b"\x89PNG\r\n\x1a\n"), PNG[:8])

print("== 2. Save a photo ==")
photo = instructions.save_photo(INSTRUCTION, PNG, filename="pan.png",
                                caption=CAPTION)
check("returns an id", bool(photo.get("id")), photo)
check("returns the generated file name", photo.get("file", "").endswith(".png"),
      photo.get("file"))
check("returns the caption", photo.get("caption") == CAPTION, photo.get("caption"))
check("returns the order", photo.get("order") == 0, photo.get("order"))

path = instructions.photo_path(photo)
check("photo file exists", os.path.isfile(path), path)
check("photo is stored under <data>/instructions",
      os.path.dirname(path) == os.path.join(SCRATCH, "instructions"),
      os.path.dirname(path))
check("index file exists", os.path.isfile(instructions.index_path()))
with open(instructions.index_path(), encoding="utf-8") as handle:
    raw_index = json.load(handle)
entry = (raw_index.get(INSTRUCTION) or [{}])[0]
check("index carries the caption", entry.get("caption") == CAPTION,
      entry.get("caption"))
check("index carries the order", entry.get("order") == 0, entry.get("order"))
check("index carries the file name", entry.get("file") == photo.get("file"),
      entry.get("file"))

print("== 3. Read the photo back ==")
check("read_photo returns the bytes", instructions.read_photo(
    INSTRUCTION, photo["id"]) == PNG)
listed = instructions.list_photos(INSTRUCTION)
check("list_photos finds it", len(listed) == 1 and listed[0]["id"] == photo["id"],
      listed)
check("list_photos sorts by order", listed[0]["order"] == 0)

print("== 3b. Upload guard rails ==")
try:
    instructions.save_photo(INSTRUCTION, b"x" * (instructions.MAX_PHOTO_BYTES + 1),
                            filename="too-big.png", caption="too big")
    check("oversized photo is refused", False, "no exception")
except ValueError as exc:
    check("oversized photo is refused", "larger" in str(exc), str(exc))
try:
    instructions.save_photo(INSTRUCTION, PNG, filename="not-an-image.gif",
                            caption="wrong type")
    check("non-image extension is refused", False, "no exception")
except ValueError as exc:
    check("non-image extension is refused", "PNG" in str(exc), str(exc))

print("== 4. Caption and order can be edited ==")
instructions.update_photo(INSTRUCTION, photo["id"], caption="New caption", order=4)
edited = instructions.list_photos(INSTRUCTION)[0]
check("caption updated", edited.get("caption") == "New caption", edited.get("caption"))
check("order updated", edited.get("order") == 4, edited.get("order"))

# Put it back so the final delete is the only remaining change.
instructions.update_photo(INSTRUCTION, photo["id"], caption=CAPTION, order=0)

print("== 5. Delete the photo ==")
check("delete reports True", instructions.delete_photo(INSTRUCTION, photo["id"]))
check("index is empty again", instructions.load_index() == {},
      instructions.load_index())
check("no photos left", instructions.list_photos(INSTRUCTION) == [])
check("photo file is gone", not os.path.exists(path), path)
check("index file is gone again", not os.path.exists(instructions.index_path()),
      instructions.index_path())
check("deleting twice is False",
      not instructions.delete_photo(INSTRUCTION, photo["id"]))

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print("ERGEBNIS: INSTRUCTION-PHOTOS GETESTET")
