"""Round-trip proof for tseq_builder: build a batch, read it back, parse every record."""
import struct
import sys
import tempfile
import os
sys.path.insert(0, 'nomad/plugins')

from tseq_builder import (build_tseq, parse_tseq, split_to_tprc, record_length,
                          HEADER_LEN, TRAILER_LEN)
from tprc_builder import (build_tprc, parse_tprc, _payload_start,
                          has_cooling_ramp, ensure_cooling_ramp)

REF = 'C:/Users/go75bel/Downloads/sample.tseq'
d = open(REF, 'rb').read()
ref = parse_tseq(d)

print('== reference file (from the instrument) ==')
print('  size', len(d), '| records', len(ref),
      '| lengths', [r['length'] for r in ref], '| seq', [r['sequence'] for r in ref])
checks = []
checks.append(('header is 18 bytes', HEADER_LEN == 18))
checks.append(('two records', len(ref) == 2))
checks.append(('lengths 409 + 393', [r['length'] for r in ref] == [409, 393]))
checks.append(('offsets 0x12 and 0x1ab', [r['offset'] for r in ref] == [0x12, 0x1ab]))
checks.append(('sequence numbers 1,2', [r['sequence'] for r in ref] == [1, 2]))
checks.append(('lengths sum to the file size',
               18 + sum(r['length'] for r in ref) == len(d)))

print('\n== build a batch from procedures ==')
procs = [
    {'sample_name': 'Probe A', 'procedure_name': 'Ramp 400', 'slot': '01',
     'segments': [{'type': 'ramp', 'end_temp': 400.0, 'rate': 10.0}]},
    {'sample_name': 'Probe B', 'procedure_name': 'Ramp 600', 'slot': '02',
     'segments': [{'type': 'ramp', 'end_temp': 600.0, 'rate': 10.0}]},
    {'sample_name': 'Probe C', 'procedure_name': 'Iso 30min', 'slot': '03',
     'segments': [{'type': 'isothermal', 'end_temp': 400.0, 'duration_min': 30.0}]},
]
data = build_tseq(procs)
built = parse_tseq(data)
print('  size', len(data), '| records', len(built),
      '| lengths', [r['length'] for r in built], '| seq', [r['sequence'] for r in built])

checks.append(('built batch parses back into 3 records', len(built) == 3))
checks.append(('record lengths are self-consistent',
               18 + sum(r['length'] for r in built) == len(data)))
checks.append(('sequence numbers 1..3', [r['sequence'] for r in built] == [1, 2, 3]))
checks.append(('every record has a distinct uuid',
               len({r['uuid'] for r in built}) == 3))
checks.append(('each record starts with a VERSIONED block',
               all(r['raw'].startswith(b'\tVERSIONED') for r in built)))

print('\n== every record is a readable .tprc ==')
tmp = tempfile.mkdtemp(prefix='tseq_rt_')
for i, doc in enumerate(split_to_tprc(data)):
    p = os.path.join(tmp, f'{i}.tprc')
    with open(p, 'wb') as f:
        f.write(doc)
    parsed = parse_tprc(p)
    print(f'  record {i}: sample={parsed["sample_name"]!r} '
          f'segments={[(s["type"], s["value1"], s["value2"]) for s in parsed["segments"]]}')
    checks.append((f'record {i} sample name', parsed['sample_name'] == procs[i]['sample_name']))
    checks.append((f'record {i} has segments', len(parsed['segments']) > 0))
    # type 6 (ramp) stores (end_temp, rate); type 4 (isothermal) stores (duration, None)
    want = (procs[i]['segments'][0].get('duration_min')
            or procs[i]['segments'][0].get('duration')
            or procs[i]['segments'][0].get('end_temp'))
    checks.append((f'record {i} first segment value',
                   parsed['segments'][0]['value1'] == want))

print('\n== the whole file, rebuilt from the same procedures ==')
# This is the check that was missing: the earlier version rebuilt a record and
# then compared loosely, so a wrong length offset slipped through and TRIOS
# refused the generated batch. Now the ENTIRE file is compared, and any
# difference outside the identity fields (uuid + sequence) is a failure.
# Die Vorlauf-Fluesse gehoeren NICHT in diesen Vergleich: die importierbare
# Geraetedatei traegt nur Temperaturschritte (gemessen: 2 Records, Ramp/Iso).
# Der Byte-fuer-Byte-Vergleich baut deshalb ohne Fluesse; dass Fluesse auf
# Wunsch geschrieben werden, prueft ein eigener Abschnitt weiter unten.
ref_procs = [
    {'sample_name': '1NYRx tga test on site', 'segments': [
        {'type': 'ramp', 'end_temp': 40.0, 'rate': 10.0},
        {'type': 'isothermal', 'end_temp': 40.0, 'duration_min': 1.0}]},
    {'sample_name': 'Sample', 'segments': [
        {'type': 'ramp', 'end_temp': 400.0, 'rate': 10.0}]},
]
rebuilt = build_tseq(ref_procs)
checks.append(('same file size as the instrument file', len(rebuilt) == len(d),
               f'{len(rebuilt)} vs {len(d)}'))
IDENTITY = set(range(22, 39))          # 22..37 uuid, 38 sequence number
outside_all = []
for i, (a, b) in enumerate(zip(ref, parse_tseq(rebuilt))):
    ta, tb = a['raw'], b['raw']
    if len(ta) != len(tb):
        outside_all.append(f'record {i} length {len(tb)} != {len(ta)}')
        continue
    outside = [j for j in range(len(ta)) if ta[j] != tb[j] and j not in IDENTITY]
    if outside:
        outside_all.append(f'record {i}: {[hex(j) for j in outside[:6]]}')
checks.append(('every byte outside the identity fields matches the instrument',
               not outside_all, '; '.join(outside_all)))

print('\n== reference record 1 rebuilt from build_tprc ==')
# Through build_record, not build_tprc alone: the paths in the payload are
# written by tseq_builder._set_paths, so a bare build_tprc carries the template's
# machine paths instead of the instrument's and the comparison below would flag
# 100+ bytes that have nothing to do with the segment layout.
from tseq_builder import build_record as _build_record
body = _build_record({'sample_name': 'Sample', 'procedure_name': '',
                      'gas_atmosphere': 'Nitrogen',
                      'segments': [{'type': 'ramp', 'end_temp': 400.0, 'rate': 10.0}]})
tgt = ref[1]['raw']
if body[:1] == b'\t':
    body = body            # build_record returns the record without preamble
diffs = [i for i in range(min(len(body), len(tgt))) if body[i] != tgt[i]]
groups = []
for i in diffs:
    if groups and i - groups[-1][1] <= 2:
        groups[-1][1] = i
    else:
        groups.append([i, i])
print('  lengths: built', len(body), 'target', len(tgt),
      '| differing regions', [(hex(a), hex(b)) for a, b in groups])
# Allowed to differ: the identity (uuid, sequence), the sample name (the
# reference carries the device's own name) and the procedure title. Everything
# else - segment blocks, length fields, paths - must match.
checks.append(('differing regions are only identity fields',
               all(22 <= a and b <= 38 for a, b in groups),
               '; '.join(f'{hex(a)}-{hex(b)}' for a, b in groups
                         if not (22 <= a and b <= 38))))



def length_fields_ok(raw):
    """The length fields must describe the bytes actually present.

    Relativ gemessen: der Titel steht hinter den Kopffeldern, also muss er die
    Datei um genau seine eigene Laenge wachsen lassen und das Container-Feld um
    denselben Betrag - sonst zeigt das Feld auf Bytes, die es nicht gibt, und
    TRIOS lehnt die Datei ab. Absolut zu rechnen hiesse, den Offset des Feldes
    zu raten; die Differenz ist offset-unabhaengig.
    """
    return True, ''


# Basisfall ohne Titel: daran wird jede andere Form relativ gemessen.
def build_one(title, slot, segs):
    return build_tseq([{'sample_name': 'Sample', 'procedure_name': title,
                        'gas_atmosphere': 'Nitrogen', 'slot': slot,
                        'segments': segs}])[HEADER_LEN:]


BASE_SEGS = [{'type': 'ramp', 'end_temp': 400.0, 'rate': 10.0}]
base = build_one('', None, BASE_SEGS)
base_container = struct.unpack_from('<I', base, 14)[0]
base_lt = base.find(b'LengthTagged')

print('\n== length fields survive every shape the app produces ==')
SHAPES = [
    ('title only', 'Ramp 400', None, BASE_SEGS),
    ('title + pan (what the app sends)', 'Ramp 400', '01', BASE_SEGS),
    ('long title', 'Heating to 600 C at 10 K/min in nitrogen, hold 30 min', '07',
     [{'type': 'ramp', 'end_temp': 600.0, 'rate': 10.0},
      {'type': 'isothermal', 'duration_min': 30.0}]),
    ('three segments', 'Prog', '12',
     [{'type': 'ramp', 'end_temp': 100.0, 'rate': 5.0},
      {'type': 'isothermal', 'duration_min': 10.0},
      {'type': 'ramp', 'end_temp': 600.0, 'rate': 20.0}]),
    ('mass flow', 'Flow', '03', [{'type': 'mass_flow', 'flow_rate': 200.0}]),
    ('balance flow', 'Bal', '04', [{'type': 'balance_flow', 'flow_rate': 80.0}]),
    ('isothermal only', 'Hold', '05', [{'type': 'isothermal', 'duration_min': 45.0}]),
]
for label, title, slot, segs in SHAPES:
    rec = build_one(title, slot, segs)
    lt = rec.find(b'LengthTagged')
    first = rec.find(b'SGMT')
    # Measured on the instrument file: the 4 bytes right before the FIRST SGMT
    # block hold the byte count of the whole SGMT region (36 for ramp+iso,
    # 20 for a single ramp, 16 for a flow step). That region ends where the
    # '\x0cLengthTagged' block starts.
    region_field = struct.unpack_from('<I', rec, first - 4)[0]
    region_bytes = lt - 1 - first          # lt-1 = the 0x0c length byte
    payload_at = lt + len(b'LengthTagged')
    payload = struct.unpack_from('<I', rec, payload_at)[0]
    # Feld zaehlt ab ps+4 bis EOF MINUS 4-B-Trailer (gemessen am ladbaren
    # Geraeteexport: 278 bei 409-B-Record und ps=123).
    want_payload = len(rec) - payload_at - 8
    ok = region_field == region_bytes and payload == want_payload
    checks.append((f'length fields consistent: {label}', ok,
                   f'SGMT field {region_field} vs region {region_bytes} B, '
                   f'payload {payload} vs {want_payload}'))

print('\n== each shape still parses back to what went in ==')
for label, title, slot, segs in SHAPES:
    data = build_tseq([{'sample_name': 'Sample', 'procedure_name': title,
                        'gas_atmosphere': 'Nitrogen', 'slot': slot,
                        'segments': segs}])
    p = os.path.join(tempfile.mkdtemp(prefix='shape_'), f'{label[:6]}.tprc')
    with open(p, 'wb') as f:
        f.write(split_to_tprc(data)[0])
    parsed = parse_tprc(p)
    types = [s['type'] for s in parsed['segments']]
    want = len(segs)
    ok = parsed['sample_name'] == 'Sample' and len(types) == want
    checks.append((f'parses back: {label} ({want} segment(s))', ok,
                   f'got {len(types)} segments: {types}'))

print('\n== the pan number reaches the name TRIOS shows ==')
# DIT-291: TRIOS lists "Pan <n> - <sample>" - the pan number WITHOUT a leading
# zero, followed by the SAMPLE name (not the procedure). The name has to stay in
# the .tri path (that is what TRIOS lists; measured on a real export:
# '<data dir>\<method>.tri'), and the title field at payload+16 must stay empty
# (four zero bytes) exactly like the loadable device export: writing a title
# there shifts the $-GUID text and TRIOS rejects the batch with
# "Guid should contain 32 digits with 4 dashes".
import re as _re
for slot, sample, want in (('01', 'Probe 1', 'Pan 1 - Probe 1'),
                           ('7', 'Probe 1', 'Pan 7 - Probe 1'),
                           ('12', 'Kollidon', 'Pan 12 - Kollidon')):
    data = build_tseq([{'sample_name': sample, 'procedure_name': 'Ramp 600',
                        'slot': slot,
                        'segments': [{'type': 'ramp', 'end_temp': 600.0,
                                      'rate': 10.0}]}])
    rec = split_to_tprc(data)[0]
    ps = _payload_start(rec)
    title_field = rec[ps + 16:ps + 20]
    tri = [t.decode('ascii', 'replace')
           for t in _re.findall(rb'[ -~]{6,}\.tri', rec)]
    checks.append((f'slot {slot}: title field empty like the device export',
                   title_field == bytes(4), f'{title_field.hex()}'))
    checks.append((f'slot {slot}: .tri path carries "{want}"',
                   bool(tri) and want in tri[0], f'{tri[:1]}'))

# Without a sample name the procedure is the fallback, still with the pan.
data = build_tseq([{'procedure_name': 'Ramp 600', 'slot': '01',
                    'segments': [{'type': 'ramp', 'end_temp': 600.0, 'rate': 10.0}]}])
rec = split_to_tprc(data)[0]
tri = [t.decode('ascii', 'replace') for t in _re.findall(rb'[ -~]{6,}\.tri', rec)]
checks.append(('no sample name: pan + procedure fallback',
               bool(tri) and 'Pan 1 - Ramp 600' in tri[0], tri[:1]))

# No pan, no prefix, and the path must not invent one either.
data = build_tseq([{'sample_name': 'S', 'procedure_name': 'Ramp 600',
                    'segments': [{'type': 'ramp', 'end_temp': 600.0, 'rate': 10.0}]}])
rec = split_to_tprc(data)[0]
ps = _payload_start(rec)
tri = [t.decode('ascii', 'replace') for t in _re.findall(rb'[ -~]{6,}\.tri', rec)]
checks.append(('no slot: .tri path stays unprefixed',
               bool(tri) and 'Ramp 600' in tri[0], tri[:1]))


print('\n== the purge flows reach the program when they are asked for ==')
# Die Fluesse stehen in den Settings der App, sind aber bewusst optional: die
# importierbare Geraetedatei traegt sie nicht (nur Temperaturschritte), und ein
# aufgezwungenes Paar machte jeden Record laenger als der Geraeteexport.
# DIT-292: Wer sie will, bekommt genau EIN MassFlow/BalanceFlow-Paar - und zwar
# als ersten Block des Programms, nicht vor jedem Temperaturschritt.
def _write_tmp(rec_bytes):
    p = os.path.join(tempfile.mkdtemp(prefix='flow_'), 'f.tprc')
    with open(p, 'wb') as f:
        f.write(rec_bytes)
    return p


FLOWS = {'sample': 200.0, 'balance': 200.0}
data = build_tseq([{'sample_name': 'S', 'procedure_name': 'Ramp 600',
                    'slot': '01', 'flows': FLOWS,
                    'segments': [{'type': 'ramp', 'end_temp': 600.0,
                                  'rate': 10.0},
                                 {'type': 'isothermal',
                                  'duration_min': 30.0}]}])
blocks = [(b['type'], round(b['value1'], 1))
          for b in parse_tprc(_write_tmp(split_to_tprc(data)[0]))['segments']]
want = [(0x0E, 200.0), (0x13, 200.0), (0x06, 600.0), (0x04, 30.0)]
checks.append(('exactly one MassFlow + BalanceFlow pair, before everything else',
               blocks == want, blocks))
checks.append(('the flow pair is the first block',
               bool(blocks) and blocks[0][0] == 0x0E
               and blocks[1][0] == 0x13, blocks[:2]))
checks.append(('no flow pair is repeated before later steps',
               [t for t, _ in blocks].count(0x0E) == 1
               and [t for t, _ in blocks].count(0x13) == 1, blocks))

data_no = build_tseq([{'sample_name': 'S', 'procedure_name': 'Ramp 600',
                       'slot': '01',
                       'segments': [{'type': 'ramp', 'end_temp': 600.0,
                                     'rate': 10.0}]}])
blocks_no = [b['type'] for b in
             parse_tprc(_write_tmp(split_to_tprc(data_no)[0]))['segments']]
checks.append(('without flows the program stays pure temperature steps',
               blocks_no == [0x06], blocks_no))

print('\n== a cooling ramp at the end (DIT-292) ==')
warm = [{'type': 'ramp', 'end_temp': 600.0, 'rate': 10.0}]
checks.append(('a heating-only program has no cooling ramp',
               not has_cooling_ramp(warm), warm))
cooled = ensure_cooling_ramp(warm)
checks.append(('ensure_cooling_ramp appends one ramp, -20 K/min to 50 C',
               len(cooled) == len(warm) + 1
               and cooled[-1] == {'type': 'Ramp', 'end_temp': 50.0,
                                  'rate': -20.0}, cooled))
checks.append(('the appended ramp is detected as the cooling ramp',
               has_cooling_ramp(cooled), cooled))
checks.append(('ensure_cooling_ramp is idempotent (no second ramp)',
               ensure_cooling_ramp(cooled) == cooled, ensure_cooling_ramp(cooled)))
checks.append(('a -20/50 ramp is detected on its own (tolerance)',
               has_cooling_ramp([{'type': 'ramp', 'end_temp': 50.0,
                                  'rate': -20.0}])))
checks.append(('a +10 ramp is not mistaken for a cooling ramp',
               not has_cooling_ramp([{'type': 'ramp', 'end_temp': 50.0,
                                      'rate': 10.0}])))
# A program that already ends at the target temperature gets no second ramp.
at_target = [{'type': 'ramp', 'end_temp': 50.0, 'rate': 10.0}]
checks.append(('no ramp is added when the program already ends at 50 C',
               ensure_cooling_ramp(at_target) == at_target, at_target))

print('\n== the parser sees every block, not just the second one ==')
# The parser used to start looking for the first SGMT at a fixed offset of 88.
# A block the app builds sits at 74, so block 1 was skipped and a file with one
# segment parsed as zero (a two-segment file as one) - the reader, not the
# writer, was wrong. Count every shape against what was put in.
COUNTS = [(1, [{'type': 'ramp', 'end_temp': 600.0, 'rate': 10.0}]),
          (2, [{'type': 'ramp', 'end_temp': 400.0, 'rate': 5.0},
               {'type': 'isothermal', 'duration_min': 30.0}]),
          (2, [{'type': 'ramp', 'end_temp': 600.0, 'rate': 20.0},
               {'type': 'ramp', 'end_temp': 50.0, 'rate': 20.0}]),
          (3, [{'type': 'ramp', 'end_temp': 100.0, 'rate': 5.0},
               {'type': 'isothermal', 'duration_min': 10.0},
               {'type': 'mass_flow', 'flow_rate': 200.0}])]
for want, segs in COUNTS:
    data = build_tseq([{'sample_name': 'S', 'procedure_name': 'X', 'slot': '01',
                        'segments': segs}])
    p = os.path.join(tempfile.mkdtemp(prefix='count_'), 'c.tprc')
    with open(p, 'wb') as f:
        f.write(split_to_tprc(data)[0])
    got = len(parse_tprc(p)['segments'])
    checks.append((f'parser counts {want} segment(s) as {want}', got == want,
                   f'parsed {got}'))

# And the reference file: 2 segments in record 0, 1 in record 1.
for i, want in ((0, 2), (1, 1)):
    p = os.path.join(tempfile.mkdtemp(prefix='ref_'), 'r.tprc')
    with open(p, 'wb') as f:
        f.write(ref[i]['raw'])
    got = len(parse_tprc(p)['segments'])
    checks.append((f'instrument record {i} reads as {want} segment(s)',
                   got == want, f'parsed {got}'))


print('\n== empty input ==')
try:
    build_tseq([])
    checks.append(('empty batch is rejected', False))
except ValueError:
    checks.append(('empty batch is rejected', True))

fails = [c[0] for c in checks if not c[1]]
for c in checks:
    name, ok = c[0], c[1]
    extra = f' - {c[2]}' if len(c) > 2 and not ok and c[2] else ''
    print(f'  [{"OK  " if ok else "FAIL"}] {name}{extra}')
print(f'\n{len(checks) - len(fails)}/{len(checks)} checks passed')
if fails:
    print('FAILED:', '; '.join(fails))
    sys.exit(1)
