"""
tprc_builder.py v3 — Build .tprc from an empty TRIOS base + inserted SGMT blocks.

v3 change: instead of patching values into a foreign multi-segment template
(which left the template's own procedure steps in the file), the procedure
is now *built*: an empty .tprc (TRIOS-exported, no SGMT blocks) is used as
the base and exactly one SGMT block is inserted per entered segment, before
the LengthTagged section. Verified byte-identical against real
TRIOS-exported reference files (empty.tprc + 1 Ramp == Procedure.tprc,
and 12-segment output matches the real LBAM file block-for-block).
"""
import logging
import struct, os, json, shutil
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# Base template: a real TRIOS .tprc with *no* procedure segments (434 B,
# exported from TRIOS 6.1). Segment SGMT blocks are inserted into it.
import platform
if platform.system() == 'Windows':
    TEMPLATE_PATH = Path(r"C:\Users\go75bel\Downloads\empty.tprc")
    FALLBACK_TEMPLATE = Path(r"C:\Users\go75bel\Downloads\empty.tprc")
else:
    TEMPLATE_PATH = Path("/app/plugins/sample_files/empty.tprc")
    FALLBACK_TEMPLATE = Path("/app/plugins/sample_files/empty.tprc")

# SGMT block type bytes (verified against real TRIOS-exported files)
T_RAMP = 0x06       # 20 B: SGMT + type + flags + id + end_temp(LE@+12) + rate(LE@+16)
T_ISO = 0x04        # 16 B: duration_min at +12 (LE)
T_MASSFLOW = 0x0E   # 16 B: flow_rate at +12 (LE)
T_BALFLOW = 0x13    # 16 B: flow_rate at +12 (LE)
# Block ids start here in a real instrument program and run up sequentially.
# They are never referenced elsewhere in the file (verified on exp4955.tprc).
FIRST_BLOCK_ID = 903
# Pan types as the TGA550 writes them. Measured on every real export under
# legacy/tprc-testoutputs/ (7 files, all identical header): the payload carries
# ``04 50 54 33 30`` (length 4 + "PT30") right after the operator TLV
# (``02 PB``). "Platinum HT" is the TRIOS name for that same platinum pan.
# There is NO aluminium export among the reference files, so there is no
# measured marker to write for Alumina/Aluminum - those requests leave the
# pan field untouched (see pan_marker_for()).
PAN_MARKERS = {
    'platinum': b'PT30',
    'platinum ht': b'PT30',
}
BLOCK_FLAGS = {
    T_RAMP: b'\x00\x03\x00',
    T_ISO: b'\x00\x03\x00',
    T_MASSFLOW: b'\x00\x03\x00',
    T_BALFLOW: b'\x00\x03\x03',
}


def _patch_be_f32(data: bytearray, offset: int, value: float):
    packed = struct.pack('>f', float(value))
    for i in range(4):
        if offset + i < len(data):
            data[offset + i] = packed[i]


def _patch_le_f32(data: bytearray, offset: int, value: float):
    """Little-endian float write (the format's value encoding)."""
    packed = struct.pack('<f', float(value))
    for i in range(4):
        if offset + i < len(data):
            data[offset + i] = packed[i]


def _patch_tlv_string(data: bytearray, marker: bytes, new_value: str):
    """Find a TLV string starting with marker and replace it."""
    idx = data.find(marker)
    if idx < 0:
        return False
    # Length byte precedes the marker
    len_pos = idx - 1
    if len_pos < 0 or data[len_pos] == 0 or data[len_pos] > 127:
        return False
    old_len = data[len_pos]
    new_bytes = new_value.encode('ascii', errors='replace')[:old_len]
    padded = new_bytes.ljust(old_len, b' ')
    data[idx:idx + old_len] = padded
    return True


def _patch_after_marker(data: bytearray, marker: bytes, new_value: str):
    """Replace TLV string that follows immediately after a marker tag."""
    idx = data.find(marker)
    if idx < 0:
        return False
    name_start = idx + len(marker)
    if name_start >= len(data) or data[name_start] == 0 or data[name_start] > 127:
        return False
    old_len = data[name_start]
    new_bytes = new_value.encode('ascii', errors='replace')[:old_len]
    padded = new_bytes.ljust(old_len, b' ')
    data[name_start + 1:name_start + 1 + old_len] = padded
    return True


def pan_marker_for(crucible_type) -> Optional[bytes]:
    """Instrument marker for a requested crucible, or None when unknown.

    ``Platinum`` and ``Platinum HT`` are the same pan on a TGA550 and both map
    to ``PT30`` - measured at payload+42 in every real export under
    legacy/tprc-testoutputs/ (``04 PT30`` after ``02 PB``).

    ``Alumina``/``Aluminum`` intentionally return None: none of the reference
    files is an aluminium run, so there is no measured marker code. Writing a
    guessed one would put an unverified string into a file TRIOS has to load;
    leaving the template's empty pan field alone is the honest choice.
    """
    if crucible_type is None:
        return None
    key = str(crucible_type).strip().lower()
    if not key:
        return None
    if key in PAN_MARKERS:
        return PAN_MARKERS[key]
    if key.startswith('platinum'):
        return PAN_MARKERS['platinum']
    return None


def _encode_tlv_string(value: str) -> bytes:
    """One length-tagged ASCII string, the way TRIOS stores payload strings."""
    raw = str(value).strip().encode('ascii', errors='replace')[:255]
    return bytes([len(raw)]) + raw


def _find_guid_tlv(data: bytearray, ps: int) -> int:
    """Offset of the first ``0x24 + 36-char GUID`` field at/after ``ps``.

    ``0x24`` is the length byte (36) and also happens to be the ASCII '$' that
    the checks search for. The loadable device export (Downloads/sample.tseq)
    has this field at ps+136, and TRIOS reads the operation GUID from there.
    It is a TLV string like the others, so its end is a safe anchor for new
    strings: nothing the reader already parses is moved.
    """
    i = data.find(b'$', ps)                 # '$' == 0x24 == the length byte
    while i >= 0 and i + 37 <= len(data):
        body = bytes(data[i + 1:i + 37])
        if body.count(b'-') == 4 and all(
                c in b'0123456789abcdefABCDEF-' for c in body):
            return i
        i = data.find(b'$', i + 1)
    return -1


def _insert_payload_tlvs(data: bytearray, values: List[str]) -> int:
    """Append length-tagged strings to the payload's TLV list.

    Position: immediately after the ``0x24`` GUID field (ps+136 in the base
    template, i.e. ps+173.. in a built record). That field is a TLV string too;
    the strings sit next to it, before the ``01 01 15 00 00 00 28`` block and
    the data-directory path TLV.

    Why not the instrument's header slot at ps+18? Measured on the reference
    export: title TLV at ps+16 (len 0x16), operator at ps+39 (0x02 "PB"), pan
    at ps+42 (0x04 "PT30"). Writing those bytes into the empty base grows the
    header and pushes the $-GUID from ps+136 to ps+141 - exactly the shift
    that made TRIOS reject a batch with "Guid should contain 32 digits"
    (commit 28bacf9). TRIOS parses the operation GUID at a fixed offset in the
    proven loadable export, so the GUID stays where it is and the new strings
    go behind it. The encoding (one length byte + ASCII) is the instrument's;
    the exact position is our choice, made to preserve that invariant.

    Returns the number of bytes inserted (0 when nothing changed).
    """
    ps = _payload_start(data)
    if ps < 0:
        return 0
    anchor = _find_guid_tlv(data, ps)
    if anchor < 0:
        return 0
    blob = b''
    for value in values:
        tlv = _encode_tlv_string(value)
        if len(tlv) <= 1:
            continue
        # Idempotent: a template (or an earlier pass) that already carries the
        # string must not get a second copy.
        if tlv in data:
            continue
        blob += tlv
    if not blob:
        return 0
    pos = anchor + 37                      # 0x24 + 36 GUID characters
    data[pos:pos] = blob
    struct.pack_into('<I', data, ps,
                     struct.unpack_from('<I', data, ps)[0] + len(blob))
    return len(blob)


def _find_sgmt_block(data: bytearray, type_byte: int, nth: int = 0):
    """Find the nth SGMT block with given type byte."""
    pos = 0
    count = 0
    while True:
        pos = data.find(b'SGMT', pos)
        if pos < 0:
            return -1
        if pos + 5 < len(data) and data[pos + 4] == type_byte:
            if count == nth:
                return pos
            count += 1
        pos += 4


def _count_sgmt_blocks(data: bytearray, type_byte: int) -> int:
    """Count how many SGMT blocks of a given type byte exist in the template."""
    count = 0
    pos = 0
    while True:
        pos = data.find(b'SGMT', pos)
        if pos < 0:
            return count
        if pos + 5 < len(data) and data[pos + 4] == type_byte:
            count += 1
        pos += 4


# A cooling ramp is a Ramp with a negative rate that comes down to about room
# temperature. Measured on the instrument's own programs, the real value is
# around -20 K/min ending at 50 degC; both numbers vary a little between
# programs, so the check tolerates any rate <= -15 and any end_temp <= 60.
# These limits are shared by has_cooling_ramp(), ensure_cooling_ramp() and the
# validator, so a ramp that ensure_cooling_ramp() writes is always accepted by
# build_tprc().
COOLING_RATE_MAX = -15.0        # rate must be at least this negative
COOLING_TEMP_MAX = 60.0         # ... and end at or below this temperature


def _is_cooling_ramp_segment(seg: Dict) -> bool:
    """One Ramp segment that looks like the cooling ramp at the program's end."""
    if (seg.get('type') or 'Ramp').lower() != 'ramp':
        return False
    rate, end_temp = seg.get('rate'), seg.get('end_temp')
    if rate is None or end_temp is None:
        return False
    try:
        return float(rate) <= COOLING_RATE_MAX and float(end_temp) <= COOLING_TEMP_MAX
    except (TypeError, ValueError):
        return False


def _last_ramp(segments: List[Dict]) -> Optional[Dict]:
    """The last Ramp segment, ignoring isothermal holds / flow steps after it."""
    for seg in reversed(segments or []):
        if (seg.get('type') or 'Ramp').lower() == 'ramp':
            return seg
    return None


def has_cooling_ramp(segments: List[Dict]) -> bool:
    """Does the program already end in a cooling ramp?

    The trailing Ramp decides - not just any Ramp in the list. A cooling ramp
    is a Ramp with a negative rate (about -20) that ends near room temperature
    (about 50 degC). The tolerances are the module constants COOLING_RATE_MAX
    (-15) and COOLING_TEMP_MAX (60), so a real instrument program with a
    slightly different rate or end temperature is still recognised.

    An isothermal hold or a flow step after the cooling ramp is harmless: the
    last Ramp is what matters, so such a program is not cooled a second time.
    """
    ramp = _last_ramp(segments)
    return ramp is not None and _is_cooling_ramp_segment(ramp)


def ensure_cooling_ramp(segments: List[Dict], rate: float = -20.0,
                        end_temp: float = 50.0) -> List[Dict]:
    """Return the segment list with a trailing cooling ramp, if it needs one.

    The ramp is appended only when the program does not already end in one and
    the last programmed temperature is above ``end_temp``. A program that
    already ends at or below the target is left alone: cooling it further is
    not part of the method the user entered.

    ``rate`` is negative on purpose (the instrument writes the direction as a
    negative ramp rate); ensure_cooling_ramp() is idempotent, so calling it
    again on its own output returns the same list without a second ramp.

    Returns a new list; the caller's list is not modified.
    """
    result = list(segments or [])
    if has_cooling_ramp(result):
        return result
    ramp = _last_ramp(result)
    if ramp is None:
        # No temperature in the program at all - there is nothing to cool from.
        return result
    try:
        last_temp = float(ramp.get('end_temp'))
    except (TypeError, ValueError):
        return result
    if last_temp <= float(end_temp):
        return result
    result.append({'type': 'Ramp', 'end_temp': float(end_temp),
                   'rate': float(rate)})
    return result


def _validate_segments(segments: List[Dict]) -> List[str]:
    """Check each segment has the fields it needs. Returns a list of
    human-readable problem descriptions (empty list = all valid).

    A Ramp needs both end_temp and rate. An Isothermal needs duration_min —
    it does NOT need end_temp, since an isothermal segment holds at
    whatever temperature the previous segment ended at; the .tprc format
    has no target-temperature field for this segment type (confirmed by
    inspecting real TRIOS-exported files, see build_tprc's docstring). A
    Mass Flow or Balance Flow segment needs flow_rate.
    A value of 0 is accepted (a user may genuinely want a 0 rate isn't
    physical, but a *missing* field is not the same as an intentional 0 —
    only None is rejected). A *negative* rate/flow_rate/duration is rejected,
    regardless of segment type - this format normally records these as
    positive magnitudes (direction/effect is implied by the segment type and
    its target, not by the sign of the number). The one exception (DIT-292)
    is the cooling ramp at the end: a Ramp with the negative rate and low end
    temperature that ensure_cooling_ramp() writes, which must pass validation.
    """
    def _negative(seg, field):
        value = seg.get(field)
        return value is not None and value < 0

    problems = []
    for i, seg in enumerate(segments):
        seg_type = (seg.get('type') or 'Ramp').lower()
        label = f"Segment {i + 1} ({seg.get('type') or 'Ramp'})"
        if seg_type == 'ramp':
            if seg.get('end_temp') is None:
                problems.append(f"{label} is missing end_temp")
            if seg.get('rate') is None:
                problems.append(f"{label} is missing rate")
            elif _negative(seg, 'rate') and not _is_cooling_ramp_segment(seg):
                problems.append(f"{label} has a negative rate ({seg['rate']}) - enter it as a positive magnitude")
        elif seg_type == 'isothermal':
            if seg.get('duration_min') is None:
                problems.append(f"{label} is missing duration_min")
            elif _negative(seg, 'duration_min'):
                problems.append(f"{label} has a negative duration_min ({seg['duration_min']})")
        elif seg_type in ('mass_flow', 'balance_flow'):
            if seg.get('flow_rate') is None:
                problems.append(f"{label} is missing flow_rate")
            elif _negative(seg, 'flow_rate'):
                problems.append(f"{label} has a negative flow_rate ({seg['flow_rate']})")
        else:
            problems.append(f"{label} has unknown type {seg.get('type')!r}")
        # A target below absolute zero is not a measurement anyone can run, and
        # TRIOS cannot represent it. The form checks the same thing, so a request
        # never reaches the builder with it.
        if seg_type == 'ramp':
            end = seg.get('end_temp')
            if end is not None and end < -273.15:
                problems.append(f"{label} has an end_temp below absolute zero ({end})")
    return problems


def _make_sgmt_block(seg_type: int, block_id: int, value1: float,
                     value2: Optional[float] = None) -> bytes:
    """Build one SGMT block in the verified TRIOS layout (LE floats).

    Ramp is 20 bytes (end_temp at +12, rate at +16); all other types are
    16 bytes (single value at +12). The id field is a free-running counter
    that is never referenced elsewhere in the file (verified).
    """
    flags = BLOCK_FLAGS.get(seg_type, b'\x00\x03\x00')
    blk = bytearray(b'SGMT') + bytes([seg_type]) + flags + struct.pack('<I', block_id)
    blk += struct.pack('<f', value1)
    if value2 is not None:
        blk += struct.pack('<f', value2)
    return bytes(blk)


def with_slot(procedure_name: str, slot, sample_name: Optional[str] = None) -> str:
    """Name the method after the SAMPLE, with the pan number in front (DIT-291).

    TRIOS lists this name, and the operator has to recognise which sample is in
    which pan - the procedure ("Ramp 600") says nothing about that. So:

        slot 1  + sample "Probe 1"   -> "Pan 1 - Probe 1"
        slot 12 + sample "Kollidon"  -> "Pan 12 - Kollidon"
        slot 1  + no sample          -> "Pan 1 - Ramp 600"   (procedure fallback)
        no slot                      -> "Ramp 600"           (plain, no prefix)

    The pan number is written without a leading zero (1, not 01). Without a pan
    the existing plain name is kept: there is no pan to put in front, and the
    caller has always used the procedure in that case. ``procedure_name`` stays
    the first argument so existing callers keep working; the sample name is an
    added optional argument, never a repurposed procedure name.

    Idempotent: a name that already starts with the same "Pan N - " prefix is
    returned unchanged, so a re-processed entry cannot stack prefixes.
    """
    procedure = (procedure_name or '').strip()
    if slot in (None, ''):
        return procedure
    label = str(slot).strip()
    if not label:
        return procedure
    try:
        label = str(int(label))   # 01 -> 1, 7 -> 7; drop the leading zero
    except (TypeError, ValueError):
        pass                      # non-numeric pan label (e.g. 'A1') - keep as is
    # The sample is what the operator recognises; procedure only if there is none.
    name = (sample_name or '').strip() or procedure
    prefix = f'Pan {label} - '
    if name.startswith(prefix):
        return name
    return prefix + name if name else prefix.rstrip(' -')


def _payload_start(data: bytearray) -> int:
    """Offset of the LengthTagged payload header (size, version, 13, pad)."""
    lt = data.find(b'\x0cLengthTagged')
    return lt + 13 if lt >= 0 else -1


def _patch_procedure_name(data: bytearray, name: str) -> bool:
    """Write the procedure (method) title into the LengthTagged payload.

    Layout, measured on real files (payload starts right after
    ``LengthTagged`` + its length byte):

      +0  u32  payload size (counts to EOF)
      +4  u32  0
      +8  u32  13
      +16 TLV  procedure title        <- what TRIOS shows in its method list
      then     operator ('PB'), pan type ('PT30'), '<SAMPLENAME>', ...

    A real export (legacy/tprc-testoutputs/exp4955.tprc) carries the title as a
    one-byte-length + ASCII TLV at +16. The empty base template has exactly
    four zero bytes at that position instead, i.e. an empty title field. That
    placeholder is what gets the new title: it is replaced (not shifted), so
    the result has the same shape as a genuine export and the payload size grows
    by the difference. Nothing behind it moves, so the container length at
    offset 36 (which ends at LengthTagged) stays correct.

    Returns True when a title was written.
    """
    if not name:
        return False
    ps = _payload_start(data)
    if ps < 0 or ps + 20 > len(data):
        return False
    encoded = name.encode('ascii', errors='replace')[:120]
    tlv = bytes([len(encoded)]) + encoded
    size_pos = ps
    payload_size = struct.unpack_from('<I', data, size_pos)[0]
    title_pos = ps + 16
    old = bytes(data[title_pos:title_pos + 4])
    if old == b'\x00\x00\x00\x00':
        # MEASURED, and this is the bug TRIOS reported as "Failed to load a
        # corrupted sequence file ... Guid should contain 32 digits":
        #
        # In the loadable device export (Downloads/sample.tseq) those four bytes
        # are an EMPTY title field, and the record is 409 B with the text GUID
        # (the $-GUID of the operation) at +259. Writing a title here grows the
        # record by its length and pushes EVERYTHING behind it - including that
        # GUID field - forward. Measured: ``01 - Ramp 600`` moves the GUID from
        # +259 to +269, and TRIOS then reads 32 digits from a wrong offset and
        # refuses the whole batch.
        #
        # In a full .tprc export (legacy/tprc-testoutputs/exp4955.tprc) a title
        # DOES sit at +16 - but there it is followed by ``02 PB 04 PT30``, i.e.
        # the operator/pan-type fields the template does not carry at all. So
        # the real format has a title only together with those fields; bolting a
        # title onto this template produces a shape no real file has.
        #
        # The method name therefore goes into the .tri PATH only (see
        # _patch_tri_path) - that is what TRIOS lists as the method, it sits
        # behind the GUID, and it does not move anything the reader parses.
        return False
    # A real export already carries a title. Keep the field length (in-place,
    # space padded) so nothing behind it shifts - the same rule the historic
    # marker patch used. A title that does not fit is truncated, never split.
    old_len = data[title_pos]
    if not (1 <= old_len <= 120):
        return False
    data[title_pos + 1:title_pos + 1 + old_len] = encoded.ljust(old_len, b' ')[:old_len]
    return True


def build_tprc(params: Dict, segments: List[Dict], template_path: Optional[Path] = None,
               logger: Optional[logging.Logger] = None) -> bytes:
    """
    Build a .tprc by inserting one SGMT block per segment into an empty base.

    params keys:
      sample_name, procedure_name (strings)
      gas_atmosphere: 'Nitrogen' | 'Air' | etc.
      slot / pan_number: pan (crucible) position, used in the method name
      crucible_type: 'Platinum' | 'Platinum HT' writes the platinum pan marker
        'PT30' into the payload; any other value leaves the pan field untouched
        (no aluminium marker exists in the measured reference files).
      operator_name: optional. When given, it is written as a length-tagged
        string next to the pan type.
      cooling_ramp: optional. When true (or a dict with 'rate'/'end_temp'),
        ensure_cooling_ramp() is applied to the segments first, so the program
        ends in a cooling ramp. Default: leave the caller's segments as they
        are - the reference batch carries no extra ramp, so this must be opt-in.
    segments: ordered list of dicts, one per procedure step:
      {'type': 'Ramp', 'end_temp': <float>, 'rate': <float>}
      {'type': 'Isothermal', 'duration_min': <float>}
      {'type': 'Mass Flow', 'flow_rate': <float>}
      {'type': 'Balance Flow', 'flow_rate': <float>}
    logger: optional logger to report warnings through (e.g. NOMAD's entry
      logger, so warnings show up in the entry's processing log in the GUI
      instead of only the server's own log file).

    Every segment is validated before anything is written: a Ramp needs
    both end_temp and rate, an Isothermal needs duration_min, a Mass Flow
    or Balance Flow needs flow_rate. If any segment is incomplete, this
    raises ValueError instead of silently writing a default of 0.

    Layout (reverse-engineered from real TRIOS-exported files, confirmed by
    byte-comparing empty.tprc against a single-Ramp export of the same
    procedure): the file is a container whose procedure segments live as
    SGMT blocks directly in front of the LengthTagged section. A 4-byte
    length field at lt-4 holds the total byte size of the SGMT region, and
    the container length at offset 36 grows by the same amount. The base
    template (empty.tprc, exported from TRIOS with no segments) therefore
    yields exactly the entered segments and nothing else — no foreign
    template steps remain.

    Encoding (confirmed by comparing real TRIOS-exported .tprc files that
    differed only in one changed value, isolating each field):
      - Ramp: type byte 0x06; end_temp at +12 and rate at +16 from the
        block start, little-endian. Block size 20.
      - Isothermal: type byte 0x04; duration_min at +12, little-endian.
        No target-temperature field — holds at the previous segment's end
        temperature. Block size 16.
      - Mass Flow: type byte 0x0E; flow_rate at +12, little-endian.
        Block size 16, flags 00 03 00.
      - Balance Flow: type byte 0x13; flow_rate at +12, little-endian.
        Block size 16, flags 00 03 03.
    """
    log = logger or globals()['logger']

    # DIT-292: the caller decides whether the program gets the cooling ramp at
    # the end. Applying it unconditionally would add a segment to every built
    # program and break the byte-for-byte comparison with the reference batch,
    # which carries none.
    cooling = params.get('cooling_ramp')
    if cooling:
        options = cooling if isinstance(cooling, dict) else {}
        segments = ensure_cooling_ramp(
            segments,
            rate=float(options.get('rate', -20.0)),
            end_temp=float(options.get('end_temp', 50.0)),
        )

    problems = _validate_segments(segments)
    if problems:
        raise ValueError("Invalid temperature segments: " + "; ".join(problems))

    tmpl = template_path or TEMPLATE_PATH
    if not tmpl.exists():
        tmpl = FALLBACK_TEMPLATE

    data = bytearray(tmpl.read_bytes())

    # ── 1. Patch procedure name ──
    # The name TRIOS shows in its method list (DIT-291): "Pan <n> - <sample>",
    # with the SAMPLE as the part that identifies the run and the procedure only
    # as a fallback when no sample name was given. with_slot() holds that rule;
    # without a pan it keeps the plain procedure name. Older bases without the
    # title field keep the historic marker search so nothing regresses.
    proc_name = params.get('procedure_name', '')
    sample_name = params.get('sample_name') or ''
    slot = params.get('slot') or params.get('pan_number')
    # Needed again at the end for the .tri path, so it lives outside the branch.
    title = with_slot(proc_name or '', slot, sample_name=sample_name)
    if title:
        if not _patch_procedure_name(data, title):
            for marker in [b'LBAM', b'Ramp', b'Char', b'Mass', b'Isothermal']:
                if _patch_tlv_string(data, marker, title):
                    break

    # ── 2. Patch sample name (after <SAMPLENAME>) ──
    _patch_after_marker(data, b'<SAMPLENAME>', sample_name or 'Sample')

    # ── 3. Build one SGMT block per entered segment, in order ──
    lt = data.find(b'\x0cLengthTagged')
    if lt < 0:
        raise ValueError("Template has no LengthTagged section - not a .tprc?")
    # 4-byte length field right before LengthTagged holds the SGMT region size
    len_field_pos = lt - 4

    blocks = bytearray()
    # Block ids are sequential and never referenced (verified against the device
    # export: 903, 904, 905...). Counting them up per EMITTED block matters -
    # reserving a fixed stride per segment shifted the ids by 2 as soon as no
    # flow blocks were written, which broke the byte-for-byte comparison.
    bid = FIRST_BLOCK_ID
    for seg in segments:
        seg_type = (seg.get('type') or 'Ramp').lower()
        if seg_type == 'ramp':
            blocks += _make_sgmt_block(T_RAMP, bid,
                                       float(seg['end_temp']), float(seg['rate']))
        elif seg_type == 'isothermal':
            blocks += _make_sgmt_block(T_ISO, bid, float(seg['duration_min']))
        elif seg_type == 'mass_flow':
            blocks += _make_sgmt_block(T_MASSFLOW, bid, float(seg['flow_rate']))
        elif seg_type == 'balance_flow':
            blocks += _make_sgmt_block(T_BALFLOW, bid, float(seg['flow_rate']))
        bid += 1

    # ── 4. Insert blocks before LengthTagged, fix the two length fields ──
    block_len = len(blocks)
    if block_len:
        data[lt:lt] = blocks
        struct.pack_into('<I', data, len_field_pos, block_len)
        c_len = struct.unpack_from('<I', data, 36)[0]
        struct.pack_into('<I', data, 36, c_len + block_len)
    # ── 5. Patch gas atmosphere in TLV strings ──
    gas = params.get('gas_atmosphere', 'Nitrogen')
    if gas:
        for marker in [b'Nitrogen', b'Air', b'Argon', b'Helium']:
            if _patch_tlv_string(data, marker, gas):
                break

    # ── 6. The .tri path has to name the method, not a placeholder ──
    # Measured on a real TRIOS export (legacy/tprc-testoutputs/exp4955.tprc):
    # the method name appears in the title field AND in the .tri path as
    # "<data dir>\<method>.tri". TRIOS lists the path, so the template's
    # "Standard.tri" kept the pan number out of the list even though the title
    # carried it. Whatever TRIOS shows must be the same in both places.
    # The payload size at +0 counts from ps+4 to a fixed trailer, so replacing
    # the path also changes it by exactly the length difference.
    grew = _patch_tri_path(data, title)
    if grew:
        struct.pack_into('<I', data, _payload_start(data),
                         struct.unpack_from('<I', data, _payload_start(data))[0] + grew)

    # ── 6b. Pan type (and operator, when supplied) as length-tagged strings ──
    # DIT-297: the request's crucible_type must land in the file, not only in
    # the name. The instrument writes the platinum pan as ``04 PT30`` after
    # the operator TLV; the empty base has an empty pan slot instead. The
    # strings go behind the $-GUID here so that GUID stays at ps+136 (see
    # _insert_payload_tlvs for the measured offsets and the reason).
    pan_marker = pan_marker_for(params.get('crucible_type'))
    if params.get('crucible_type') and pan_marker is None:
        log.info("No measured pan marker for crucible_type=%r - leaving the "
                 "pan field untouched", params.get('crucible_type'))
    payload_tlvs = []
    operator_name = params.get('operator_name')
    if operator_name is not None and str(operator_name).strip():
        payload_tlvs.append(str(operator_name))
    if pan_marker:
        payload_tlvs.append(pan_marker.decode('ascii'))
    if payload_tlvs:
        _insert_payload_tlvs(data, payload_tlvs)

    # ── 7. Purge flows, when the caller supplies them ──
    # The operator app owns these values (its Settings), so it usually calls
    # apply_flows() itself after downloading, for the single .tprc and for the
    # batch alike. Passing `flows` here is the shortcut for a builder that
    # builds for the instrument directly.
    flows = params.get('flows') or {}
    if flows.get('sample') is not None or flows.get('balance') is not None:
        return apply_flows(bytes(data), flows.get('sample'), flows.get('balance'))

    return bytes(data)


def apply_flows(tprc: bytes, sample_flow: Optional[float] = None,
                balance_flow: Optional[float] = None) -> bytes:
    """Put the purge flow pair once, at the beginning of the program.

    A .tprc that arrives from the server carries only the temperature program.
    The purge flows are the LAB's instrument setup, and they live in exactly one
    place: the operator app's Settings. So the app applies them here, on the way
    to the TRIOS folder - for the batch export and for a single download alike.

    DIT-292: the pair is written ONCE, before the first step - not before every
    step. On the instrument a MassFlow + BalanceFlow pair appears only where a
    flow step was programmed; the standard method says it once at the start
    (legacy/tprc-testoutputs/exp4955.tprc: Mass 200, Bal 200, Iso 15, ...,
    Mass 40, Bal 40, Ramp ...). Writing it in front of every temperature step
    added flow steps the method never had.

    Returning the input unchanged when no flow is given keeps the byte-for-byte
    layout of a program without flows intact (that is the shape the known-good
    device file has). A file that already carries a MassFlow block is also
    returned unchanged, so a re-download or retry cannot stack a second pair.

    Block ids run sequentially from 903 over the emitted blocks and are never
    referenced elsewhere in the file.
    """
    if sample_flow is None and balance_flow is None:
        return tprc

    data = bytearray(tprc)
    lt = data.find(b'\x0cLengthTagged')
    if lt < 0:
        return tprc

    # The region length field sits directly in front of the FIRST block, not in
    # front of LengthTagged - measured on a device record: field at 70, blocks
    # 74..110, LengthTagged at 110. Reading it at lt-4 landed in the middle of
    # the last block and produced a nonsense length.
    first = data.find(b'SGMT')
    if 0 <= first < lt:
        len_field_pos, start = first - 4, first
        region = struct.unpack_from('<I', data, len_field_pos)[0]
        end = min(start + region, lt)
    else:
        # No blocks yet: the pair goes in right before LengthTagged.
        len_field_pos, region = lt - 4, 0
        start = end = lt

    # Read the existing blocks as-is (their bytes are already correct).
    blocks, off = [], start
    while off + 16 <= end:
        seg_type = data[off + 4]
        size = 20 if seg_type == T_RAMP else 16
        if off + size > end:
            break
        blocks.append((seg_type, bytes(data[off:off + size])))
        off += size

    # Idempotent: a file that already carries a MassFlow block gets nothing
    # added. Without this a second call (a re-download, a retry) would stack a
    # second pair in front of every step.
    if any(seg_type == T_MASSFLOW for seg_type, _ in blocks):
        return tprc

    # Renumber sequentially and put the flow pair ONCE, at the start (DIT-292).
    # Every existing block follows unchanged, in its original order.
    out = bytearray()
    bid = FIRST_BLOCK_ID
    if sample_flow is not None:
        out += _make_sgmt_block(T_MASSFLOW, bid, float(sample_flow))
        bid += 1
    if balance_flow is not None:
        out += _make_sgmt_block(T_BALFLOW, bid, float(balance_flow))
        bid += 1
    for _seg_type, block in blocks:
        block = bytearray(block)
        struct.pack_into('<I', block, 8, bid)
        bid += 1
        out += block

    data[start:end] = out
    new_region = len(out)
    struct.pack_into('<I', data, len_field_pos, new_region)
    struct.pack_into('<I', data, 36,  # container length in the record header
                     struct.unpack_from('<I', data, 36)[0] - region + new_region)
    return bytes(data)


def _patch_tri_path(data: bytearray, title: str) -> int:
    """Rewrite the .tri path so it ends in "<title>.tri".

    Keeps the data directory the template names (the instrument's own folder) and
    only replaces the file name. Returns how many bytes the record grew, so the
    payload size can follow - 0 when nothing was changed.
    """
    name = (title or '').strip()
    if not name:
        return 0
    keep = bytes(c for c in name.encode('ascii', errors='replace')
                 if c not in b'\\/:*?"<>|')
    pos = data.find(b'.tri')
    while pos >= 0:
        end = pos + 4
        for start in range(pos, max(pos - 260, -1), -1):
            if start <= 0:
                continue
            ln = data[start - 1]
            if ln == end - start:
                old = bytes(data[start:end])
                cut = old.rfind(b'\\')
                prefix = old[:cut + 1] if cut >= 0 else b''
                new = prefix + keep + b'.tri'
                if len(new) > 255:
                    return 0
                data[start - 1:end] = bytes([len(new)]) + new
                return len(new) - len(old)
        pos = data.find(b'.tri', end)
    return 0


def parse_tprc(path: str) -> Dict:
    """Parse .tprc and return readable info (values little-endian, matching
    how build_tprc writes them)."""
    with open(path, 'rb') as f:
        data = bytearray(f.read())

    result = {
        'filename': Path(path).name,
        'size': len(data),
        'procedure_name': '',
        'sample_name': '',
        'segments': [],
    }

    # Extract sample name
    for m in [b'<SAMPLENAME>', b'SampleName', b'SAMPLE']:
        pos = data.find(m)
        if pos >= 0:
            ns = pos + len(m)
            if ns < len(data) and 1 <= data[ns] <= 100 and ns + 1 + data[ns] < len(data):
                result['sample_name'] = data[ns+1:ns+1+data[ns]].decode('ascii', errors='replace').strip()
                break

    # Extract procedure name. The title is the TLV at payload+16 (see
    # _patch_procedure_name); the marker search is the historic fallback for
    # bases that carry no title field.
    result['procedure_name'] = ''
    ps = _payload_start(data)
    if ps >= 0 and ps + 18 <= len(data):
        title_pos = ps + 16
        ln = data[title_pos]
        if 1 <= ln <= 120 and title_pos + 1 + ln <= len(data):
            candidate = data[title_pos + 1:title_pos + 1 + ln].decode('ascii', errors='replace').strip()
            if candidate and all(32 <= c < 127 for c in candidate.encode('ascii', errors='replace')):
                result['procedure_name'] = candidate
    if not result['procedure_name']:
        for marker in [b'LBAM', b'Procedure']:
            pos = data.find(marker)
            if pos >= 0:
                lp = pos - 1
                if lp > 0 and 1 <= data[lp] <= 100:
                    result['procedure_name'] = data[pos:pos+data[lp]].decode('ascii', errors='replace').strip()
                    break

    # SGMT blocks: the SGMT region begins right after a 4-byte length field
    # (which holds the region's total byte size) and ends at the
    # LengthTagged marker. Locate the region via the first 'SGMT' after the
    # header area (~offset 88+), read the length field before it, and take
    # every procedure-type SGMT block inside [start, start+region_len).
    lt = data.find(b'\x0cLengthTagged')
    # first SGMT block: it starts right after the 4-byte region length, and the
    # region ends at LengthTagged. Do NOT start the search at a fixed offset - the
    # first block sits at 74 in a record the app builds (the historic 88 assumed a
    # longer header), so a search from 88 skipped block 1 entirely and reported
    # one segment less than the file carries: a 1-segment file parsed as 0, a
    # 2-segment file as 1.
    bound = lt if lt >= 0 else len(data)
    first, pos = -1, 0
    while True:
        pos = data.find(b'SGMT', pos)
        if pos < 0 or pos >= bound:
            break
        first = pos
        break
    if first >= 0 and first >= 4:
        region_len = struct.unpack_from('<I', data, first - 4)[0]
        region_start = first
        region_end = min(first + region_len, lt if lt >= 0 else len(data))
        pos = region_start
        while pos + 4 <= region_end:
            if data[pos:pos + 4] != b'SGMT':
                pos += 1
                continue
            typ = data[pos + 4]
            if typ in (T_RAMP, T_ISO, T_MASSFLOW, T_BALFLOW):
                try:
                    v1 = struct.unpack('<f', data[pos+12:pos+16])[0]
                except Exception:
                    v1 = 0.0
                v2 = None
                if typ == T_RAMP and pos + 20 <= len(data):
                    try:
                        v2 = struct.unpack('<f', data[pos+16:pos+20])[0]
                    except Exception:
                        v2 = 0.0
                block_len = 20 if typ == T_RAMP else 16
                result['segments'].append({
                    'offset': pos,
                    'type': typ,
                    'length': block_len,
                    'value1': round(v1, 4),
                    'value2': round(v2, 4) if v2 is not None else None,
                })
                pos += block_len
            else:
                pos += 4

    return result


if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1:
        r = parse_tprc(sys.argv[1])
        print(json.dumps(r, indent=2, default=str))
        sys.exit(0)

    # Build and self-check
    params = {
        'sample_name': 'Test Kollidon',
        'procedure_name': 'Ramp 10Kmin 400C N2',
        'gas_atmosphere': 'Nitrogen',
    }
    segments = [
        {'type': 'Ramp', 'end_temp': 400, 'rate': 10},
        {'type': 'Isothermal', 'duration_min': 30},
    ]
    tprc = build_tprc(params, segments)
    out = Path(__file__).parent / 'test_output.tprc'
    out.write_bytes(tprc)
    print(f"Built: {out} ({len(tprc)} bytes)")
    r = parse_tprc(str(out))
    print(f"Parsed: sample={r['sample_name']!r}")
    for s in r['segments']:
        tn = {0x0E: 'MassFlow', 0x06: 'Ramp', 0x04: 'Iso', 0x13: 'BalFlow'}.get(s['type'], hex(s['type']))
        print(f"  [{tn}] v1={s['value1']} v2={s['value2']}")
