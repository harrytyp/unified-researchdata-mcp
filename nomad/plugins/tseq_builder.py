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
TRAILER_LEN = 8                               # zero bytes behind the payload
OFF_UUID = 22                                 # record identity, 16 B, bytes_le
OFF_SEQ = 38                                  # 1-based record position


def record_length(data: bytes, start: int = 0) -> int:
    """Byte length of the record starting at ``start``, or -1 if not a record."""
    lt = data.find(LENGTH_TAGGED, start)
    if lt < 0:
        return -1
    ps = lt + len(LENGTH_TAGGED)   # LENGTH_TAGGED already includes its length byte
    if ps + 4 > len(data):
        return -1
    payload = struct.unpack_from('<I', data, ps)[0]
    end = ps + payload + TRAILER_LEN
    return end - start if end <= len(data) else -1


def _write_lengths(rec: bytearray) -> None:
    """Recompute the container length and the payload size of one record."""
    lt = rec.find(LENGTH_TAGGED)
    if lt < 0:
        raise ValueError('record has no LengthTagged section')
    # Container length at +10 counts the bytes from there to LengthTagged.
    struct.pack_into('<I', rec, 10, lt - 18)
    ps = lt + len(LENGTH_TAGGED)
    struct.pack_into('<I', rec, ps, len(rec) - ps - TRAILER_LEN)


def build_record(procedure: Dict, sequence: int = 1,
                 template_path: Optional[Path] = None) -> bytes:
    """One batch record from a procedure dict (same shape as ``build_tprc``)."""
    from tprc_builder import build_tprc

    params = {
        'sample_name': procedure.get('sample_name') or procedure.get('sample') or 'Sample',
        'procedure_name': procedure.get('procedure_name') or '',
        'gas_atmosphere': procedure.get('gas_atmosphere') or 'Nitrogen',
        'slot': procedure.get('slot') or procedure.get('pan_number'),
    }
    segments = procedure.get('segments') or []
    kwargs = {'template_path': template_path} if template_path else {}
    tprc = build_tprc(params, segments, **kwargs)
    if len(tprc) <= TPRC_PREAMBLE_LEN or not tprc.startswith(b'\tVERSIONED'):
        raise ValueError('build_tprc returned an unexpected .tprc')

    rec = bytearray(tprc[TPRC_PREAMBLE_LEN:])
    if len(rec) < OFF_SEQ + 1:
        raise ValueError('record too short to carry its identity')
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
