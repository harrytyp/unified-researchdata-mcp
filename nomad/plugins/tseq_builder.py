"""Build and read TRIOS ``.tseq`` batch files.

A ``.tseq`` lets TRIOS acquire several procedures in one run, imported as one
file - which is what the operator needs for a drop-off series (DIT-206: one
material, several conditions, several samples instead of one big sample).

Format, measured on ``sample.tseq`` from the instrument (820 B, 2 records):

  header   18 B   b'\\x11Instrument Type:1' (one length-prefixed string, constant,
                  carries no record count and no offset table)
  records  N x    each record is a complete ``.tprc`` document WITHOUT its
                  22-byte preamble (b'\\tVERSIONED' + 6 + u32 1 + u32 9)

Each record describes its own length, so records can simply be concatenated:

  lt      = offset of b'\\x0cLengthTagged' inside the record
  payload = u32 at (lt + 13)          - size of the trailing block
  length  = (lt + 13) + 4 + payload + 8   - 8 = zero bytes behind the payload

Checked on both records of the reference file: lt 110 -> payload 278 -> 409 B,
lt 94 -> payload 278 -> 393 B, and 18 + 409 + 393 = 820. Offsets 22..37 of a
record hold a fresh UUIDv4 (.NET ``bytes_le`` order), offset 38 the 1-based
position of the record in the batch.

Building therefore needs nothing but ``tprc_builder.build_tprc``: take its
output, drop the preamble, write a new UUID and the sequence number, recompute
the two length words. Everything else - SGMT blocks, segments, gas, title,
instrument paths - is already correct, because it is the same document the
single-sample export writes.

Honest limit: this module proves the structure matches the instrument file byte
for byte in every region except the identity fields. That TRIOS ACCEPTS a
generated batch could not be tried from here - it needs one import on the
instrument. Do not present a generated batch as verified until that happened.
"""
from __future__ import annotations

import struct
import uuid
from pathlib import Path
from typing import Dict, List, Optional

HEADER = b'\x11Instrument Type:1'
HEADER_LEN = len(HEADER)                      # 18
LENGTH_TAGGED = b'\x0cLengthTagged'
TPRC_PREAMBLE_LEN = 22                        # b'\tVERSIONED' + u32 6 + u32 1 + u32 9
TRAILER_LEN = 4                               # zero bytes behind the payload
# Measured on the loadable device export (Downloads/sample.tseq, 820 B): the
# records run 18..427 and 427..820, i.e. 409 + 393. With ps = lt+13 and
# end = ps + payload + TRAILER_LEN that gives 427 and 820 - so the trailer is
# FOUR bytes. The old value 8 landed 4 bytes inside the next record, which made
# every record-boundary computation wrong (the generated file still had correct
# in-record length fields, which is why the error only showed up in TRIOS).
OFF_UUID = 22                                 # record identity, 16 B, bytes_le
OFF_SEQ = 38                                  # 1-based record position


def record_length(data: bytes, start: int = 0) -> int:
    """Byte length of the record starting at ``start``, or -1 if not a record.

    Measured on the loadable device export (820 B, records 18..427 and
    427..820): ``LENGTH_TAGGED`` includes its own length byte, so the payload
    size sits at lt+13, and the record ends at ps+4+payload+4 - the trailer is
    FOUR bytes. Both numbers were wrong here (lt+12, trailer 8), which put the
    next record boundary in the middle of a record.
    """
    lt = data.find(LENGTH_TAGGED, start)
    if lt < 0:
        return -1
    ps = lt + len(LENGTH_TAGGED)
    if ps + 4 > len(data):
        return -1
    payload = struct.unpack_from('<I', data, ps)[0]
    end = ps + 4 + payload + TRAILER_LEN
    return end - start if end <= len(data) else -1


def _write_lengths(rec: bytearray) -> None:
    """Recompute the container length and the payload size of one record.

    Layout of the first 22 bytes, measured on both records of sample.tseq AND on
    the standalone tprc files:

        +0   09 " VERSIONED"   length-prefixed section tag
        +10  u32 02            constant, NOT a length
        +14  u32 container_len lt - 18: 110 -> 92 and 94 -> 76, measured on both
                              records of sample.tseq
        +18  u32 44            SGMT section length, constant
        +22  uuid, then the 1-based sequence

    Writing a length at +10 (as this function did) overwrote the constant 02 with
    a container length and shifted everything the reader expects. TRIOS then
    refuses the file - measured: the generated batch did not load at all.
    """
    lt = rec.find(LENGTH_TAGGED)
    if lt < 0:
        raise ValueError('record has no LengthTagged section')
    # Container length at +14 counts from the VERSIONED block start: lt - 18.
    # Measured: lt 110 -> 92, lt 94 -> 76.
    struct.pack_into('<I', rec, 14, lt - 18)
    ps = lt + len(LENGTH_TAGGED)
    # Payload field: counts from ps+4 to EOF MINUS the 4-byte trailer. Measured
    # on the loadable device export (record 409 B, ps 123): field = 278 and
    # field + ps + 4 = 405, i.e. exactly 4 bytes short of the 409-byte record.
    # Writing len - ps - 4 (as this did) added those 4 trailer bytes into the
    # length, so TRIOS read a payload that ran past its own record.
    struct.pack_into('<I', rec, ps, len(rec) - ps - 8)


# The template carries the paths of the machine that produced it. TRIOS reads
# them back as "where the data goes", so a batch for the instrument must name the
# instrument's folders - otherwise the import is refused or the run writes into
# a directory that does not exist there.
# Measured on the real instrument record: H:\16_TRIOS\Data\Data + Default.tri.
OUR_DATA_DIR = b'C:\\ProgramData\\TA Instruments\\TRIOS\\Data'
OUR_TRI_PATH = b'C:\\ProgramData\\TA Instruments\\TRIOS\\Data\\Standard.tri'
DEFAULT_DATA_DIR = b'H:\\16_TRIOS\\Data\\Data'
DEFAULT_TRI_PATH = b'H:\\16_TRIOS\\Data\\Data\\Default.tri'


def _replace_tlv(rec: bytearray, old: bytes, new: bytes) -> bool:
    """Replace one length-prefixed string (its own length byte included).

    The length byte is rewritten to len(new) and the record GROWS or SHRINKS by
    the difference. An in-place splice is only correct while both strings happen
    to be the same length - with a method name in the path they never are, and
    an in-place write would leave the tails of the old string behind.
    """
    marker = bytes([len(old)]) + old
    i = rec.find(marker)
    if i < 0:
        return False
    if len(new) > 255:
        raise ValueError('path longer than 255 bytes')
    rec[i:i + 1 + len(old)] = bytes([len(new)]) + new
    return True


def _tri_path_for(data_dir: bytes, method: bytes) -> bytes:
    """The .tri path TRIOS reads the method name from.

    Measured on a real export (legacy/tprc-testoutputs/exp4955.tprc): the method
    name appears TWICE - once in the title field at payload+16 and once inside
    the .tri path as `<data dir>\\<method name>.tri`. TRIOS lists the path, so
    writing a placeholder such as `Default.tri` there drops the name from the
    list even though the title field carries it. Both have to say the same thing.
    """
    name = (method or b'').strip()
    if not name:
        name = b'Default'
    # The method name is a filename here: strip the characters Windows refuses.
    name = bytes(c for c in name if c not in b'\\/:*?"<>|')
    return data_dir + b'\\' + name + b'.tri'


def _set_paths(rec: bytearray, data_dir: bytes, tri_path: bytes) -> None:
    """Point the record at the instrument's TRIOS folders.

    Order matters: the .tri path contains the data directory as a prefix, so it
    has to be replaced first. Replacing the short one first would break the long
    one and leave a half-rewritten path in the file.
    """
    for value in (data_dir, tri_path):
        if len(value) > 255:
            raise ValueError('instrument path longer than 255 bytes')
    if not _replace_tlv(rec, OUR_TRI_PATH, tri_path):
        # A record whose title already went through TRIOS carries a different
        # .tri path. Rewrite whatever .tri TLV is present instead of failing:
        # the path is what TRIOS shows, so leaving the old one is the bug this
        # exists to fix.
        if not _rewrite_tri_tlv(rec, tri_path):
            raise ValueError('template does not contain a .tri path')
    if not _replace_tlv(rec, OUR_DATA_DIR, data_dir):
        raise ValueError('template does not contain the expected data directory')


def _rewrite_tri_tlv(rec: bytearray, tri_path: bytes) -> bool:
    """Replace the first length-prefixed string that ends in '.tri'."""
    i = 0
    while True:
        i = rec.find(b'.tri', i)
        if i < 0:
            return False
        end = i + 4
        # walk back to the length byte: the string starts right after it
        for start in range(i, max(i - 256, -1), -1):
            ln = rec[start - 1] if start > 0 else 0
            if ln == end - start and start > 0:
                rec[start - 1:end] = bytes([len(tri_path)]) + tri_path
                return True
        i = end



def build_record(procedure: Dict, sequence: int = 1,
                 template_path: Optional[Path] = None,
                 data_dir: Optional[bytes] = None,
                 tri_path: Optional[bytes] = None) -> bytes:
    """One batch record from a procedure dict (same shape as ``build_tprc``)."""
    from tprc_builder import build_tprc

    # Keep the raw sample name: the method name is built from it (DIT-291), and
    # an absent sample has to fall back to the procedure name - not to the
    # placeholder 'Sample'. build_tprc still writes 'Sample' into the
    # <SAMPLENAME> field when none was supplied.
    sample_name = procedure.get('sample_name') or procedure.get('sample') or ''
    params = {
        'sample_name': sample_name,
        'procedure_name': procedure.get('procedure_name') or '',
        'gas_atmosphere': procedure.get('gas_atmosphere') or 'Nitrogen',
        'slot': procedure.get('slot') or procedure.get('pan_number'),
        # DIT-297: the crucible/pan type and the operator have to reach the
        # record. Both are optional here: the reference batch this module is
        # checked against carries neither, so an omitted key keeps the exact
        # byte-for-byte layout of that file.
        'crucible_type': procedure.get('crucible_type') or procedure.get('crucible'),
        'operator_name': procedure.get('operator_name') or procedure.get('operator'),
        # Purge flows, set in the app's Settings. A run without them carries
        # only temperature steps and TRIOS shows no pre-flow.
        'flows': procedure.get('flows') or {},
    }
    segments = procedure.get('segments') or []
    kwargs = {'template_path': template_path} if template_path else {}
    tprc = build_tprc(params, segments, **kwargs)
    if len(tprc) <= TPRC_PREAMBLE_LEN or not tprc.startswith(b'\tVERSIONED'):
        raise ValueError('build_tprc returned an unexpected .tprc')

    rec = bytearray(tprc[TPRC_PREAMBLE_LEN:])
    if len(rec) < OFF_SEQ + 1:
        raise ValueError('record too short to carry its identity')

    # The name TRIOS shows lives in TWO places: the title field (written by
    # build_tprc) and the .tri path. Both must name the same method - writing a
    # placeholder path there is why the pan number never appeared in the list.
    # DIT-291: the name is "Pan <n> - <sample>", so the sample name has to go
    # through the same with_slot() call as it did in build_tprc.
    from tprc_builder import with_slot
    title = with_slot(params['procedure_name'], params.get('slot'),
                      sample_name=sample_name).strip()
    data_dir = (procedure.get('data_dir') or data_dir or DEFAULT_DATA_DIR)
    tri_path = (procedure.get('tri_path') or tri_path
                or _tri_path_for(data_dir, title.encode('ascii', errors='replace')))
    _set_paths(rec, data_dir, tri_path)

    rec[OFF_UUID:OFF_UUID + 16] = uuid.uuid4().bytes_le
    rec[OFF_SEQ] = sequence & 0xFF
    _write_lengths(rec)
    return bytes(rec)


def build_tseq(procedures: List[Dict], template_path: Optional[Path] = None) -> bytes:
    """A complete ``.tseq`` for the given procedures, in order."""
    if not procedures:
        raise ValueError('a .tseq batch needs at least one procedure')
    out = bytearray(HEADER)
    for seq, procedure in enumerate(procedures, start=1):
        out += build_record(procedure, seq, template_path)
    return bytes(out)


def parse_tseq(data: bytes) -> List[Dict]:
    """Split a ``.tseq`` into its records.

    Each entry: ``{'index', 'offset', 'length', 'uuid', 'sequence', 'raw'}``.
    """
    if not data.startswith(HEADER):
        raise ValueError('not a .tseq file: header missing')
    records: List[Dict] = []
    pos = HEADER_LEN
    index = 0
    while pos < len(data):
        length = record_length(data, pos)
        if length <= 0:
            raise ValueError(f'truncated or malformed record at offset {pos}')
        raw = data[pos:pos + length]
        records.append({
            'index': index,
            'offset': pos,
            'length': length,
            'uuid': str(uuid.UUID(bytes_le=bytes(raw[OFF_UUID:OFF_UUID + 16]))),
            'sequence': raw[OFF_SEQ] if len(raw) > OFF_SEQ else 0,
            'raw': raw,
        })
        pos += length
        index += 1
    return records


def split_to_tprc(data: bytes,
                  preamble_source: Optional[Path] = None) -> List[bytes]:
    """One full ``.tprc`` document per record (preamble restored).

    The preamble is constant in every file we have, so it is taken from the
    bundled ``empty.tprc`` - that makes each record readable with the existing
    ``parse_tprc`` without a second parser.
    """
    src = preamble_source or (Path(__file__).parent / 'sample_files' / 'empty.tprc')
    if not src.exists():
        raise FileNotFoundError(f'{src} is needed for the .tprc preamble')
    preamble = src.read_bytes()[:TPRC_PREAMBLE_LEN]
    return [preamble + r['raw'] for r in parse_tseq(data)]
