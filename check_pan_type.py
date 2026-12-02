"""DIT-297 proof: the requested crucible lands in the .tprc/.tseq payload.

Measured facts this check pins down:
  - a real TGA550 export (legacy/tprc-testoutputs/exp4955.tprc) carries the
    platinum pan as the length-tagged string 04 "PT30" (payload+42 there),
  - the empty base template carries no pan string at all,
  - the loadable device export keeps the operation GUID at payload+136, and
    the builder must not move it.

Run from the repository root:  python check_pan_type.py
"""
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'nomad' / 'plugins'))

from tprc_builder import build_tprc, _payload_start, pan_marker_for  # noqa: E402
from tseq_builder import build_tseq, split_to_tprc  # noqa: E402

SEGS = [{'type': 'Ramp', 'end_temp': 600.0, 'rate': 10.0}]
PARAMS = {
    'sample_name': 'Probe A',
    'procedure_name': 'Ramp 600',
    'slot': '01',
    'gas_atmosphere': 'Nitrogen',
    'crucible_type': 'Platinum HT',
    'operator_name': 'Kolja Knodel',
}

checks = []


def check(label, cond, detail=''):
    checks.append((label, bool(cond), detail))


def payload_end_ok(data):
    """The payload field plus ps+4 and the 4-byte trailer is exactly EOF."""
    ps = _payload_start(data)
    size = struct.unpack_from('<I', data, ps)[0]
    return ps + 4 + size + 4 == len(data)


def guid_rel(data):
    ps = _payload_start(data)
    return data.find(b'$', ps) - ps


def pan_tlv(data):
    """(offset, length-prefix) of the single PT30 marker, or (-1, -1)."""
    i = data.find(b'PT30')
    return i, data[i - 1] if i > 0 else -1


# ── a built .tprc with crucible_type='Platinum HT' ──
data = build_tprc(PARAMS, SEGS)
ps = _payload_start(data)
pos, prefix = pan_tlv(data)
check('exactly one PT30 in the .tprc', data.count(b'PT30') == 1,
      data.count(b'PT30'))
check('PT30 is a length-tagged string (04 "PT30")', prefix == 4, hex(prefix))
check('PT30 is inside the LengthTagged payload', ps < pos < len(data), pos - ps)
check('$-GUID still at payload+136', guid_rel(data) == 136, guid_rel(data))
check('payload ends 4 bytes before EOF', payload_end_ok(data),
      f'{len(data)} B')
check('title field at payload+16 is still empty',
      data[ps + 16:ps + 20] == bytes(4), data[ps + 16:ps + 20].hex())
op = data.find(b'Kolja Knodel')
check('operator name is a length-tagged string',
      op > ps and data[op - 1] == len(b'Kolja Knodel'),
      hex(data[op - 1]) if op > ps else 'missing')
check('operator sits next to the pan type',
      op > ps and 0 < pos - op < 40, pos - op)

# ── the other platinum spelling writes the same marker ──
plain = build_tprc({**PARAMS, 'crucible_type': 'Platinum'}, SEGS)
check("'Platinum' maps to PT30 too", plain.count(b'PT30') == 1,
      plain.count(b'PT30'))
check("'Platinum HT' and 'Platinum' map to the same marker",
      pan_marker_for('Platinum HT') == pan_marker_for('Platinum') == b'PT30')

# ── no measured aluminium marker: leave the file untouched ──
alumina = build_tprc({'sample_name': 'Probe A', 'procedure_name': 'Ramp 600',
                      'slot': '01', 'gas_atmosphere': 'Nitrogen',
                      'crucible_type': 'Alumina'}, SEGS)
check('Alumina leaves the pan field untouched (no measured marker)',
      b'PT30' not in alumina, 'PT30 written for Alumina')
check('Alumina file still has the GUID at payload+136',
      guid_rel(alumina) == 136, guid_rel(alumina))

# ── the .tseq path carries the same marker ──
tseq = build_tseq([{**PARAMS, 'segments': SEGS}])
rec = split_to_tprc(tseq)[0]
check('the .tseq record carries exactly one PT30', rec.count(b'PT30') == 1,
      rec.count(b'PT30'))
check('the .tseq record keeps the $-GUID at payload+136',
      guid_rel(rec) == 136, guid_rel(rec))
check('the .tseq record ends 4 bytes after its payload', payload_end_ok(rec))

fails = [c for c in checks if not c[1]]
for label, ok, detail in checks:
    extra = f' - {detail}' if detail and not ok else ''
    print(f'  [{"OK  " if ok else "FAIL"}] {label}{extra}')
print(f'\n{len(checks) - len(fails)}/{len(checks)} checks passed')
if fails:
    print('FAILED:', '; '.join(c[0] for c in fails))
    sys.exit(1)
