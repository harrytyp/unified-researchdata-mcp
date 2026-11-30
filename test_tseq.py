"""Round-trip proof for tseq_builder: build a batch, read it back, parse every record."""
import sys
import tempfile
import os
sys.path.insert(0, 'nomad/plugins')

from tseq_builder import build_tseq, parse_tseq, split_to_tprc, record_length, HEADER_LEN
from tprc_builder import build_tprc, parse_tprc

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
body = build_tprc({'sample_name': 'Sample', 'procedure_name': '', 'gas_atmosphere': 'Nitrogen'},
                  [{'type': 'ramp', 'end_temp': 400.0, 'rate': 10.0}])[22:]
tgt = ref[1]['raw']
diffs = [i for i in range(min(len(body), len(tgt))) if body[i] != tgt[i]]
groups = []
for i in diffs:
    if groups and i - groups[-1][1] <= 2:
        groups[-1][1] = i
    else:
        groups.append([i, i])
print('  lengths: built', len(body), 'target', len(tgt),
      '| differing regions', [(hex(a), hex(b)) for a, b in groups])
checks.append(('only the identity fields and the machine paths differ',
               all((22 <= a and b <= 38) or a >= 0x6b for a, b in groups)))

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
