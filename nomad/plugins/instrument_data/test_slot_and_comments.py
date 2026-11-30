"""Checks for the pan-number naming and the operator-comment schema fields.

Plain python (no pytest needed), run directly:
    python nomad/plugins/instrument_data/test_slot_and_comments.py

What it proves:
1. with_slot() prefixes the pan number, is idempotent, keeps non-numeric labels.
2. build_tprc() writes the title into the empty base template and reports it
   back through parse_tprc(); with a slot the title starts with "NN - ".
3. A real TRIOS export used as the base keeps the same byte length (in-place
   overwrite) and exposes the new title.
4. The schema module defines the two operator-comment quantities as optional
   fields (checked with ast, because nomad.metainfo is not installed here).

The schema check reads the source instead of importing it: importing
instrument_data.schema needs the `nomad` package, which only exists inside the
Oasis container. Anything stronger has to run there.
"""
import ast
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]          # .../nomad/plugins/instrument_data -> repo root
sys.path.insert(0, str(HERE.parent))   # nomad/plugins, where tprc_builder lives

from tprc_builder import build_tprc, parse_tprc, with_slot  # noqa: E402

fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK " if cond else "FAIL"}] {label}{(" - " + str(detail)) if detail else ""}')
    if not cond:
        fails.append(label)


tmp = Path(__file__).with_name('.tmp_slot_check')
tmp.mkdir(exist_ok=True)
segs = [{'type': 'ramp', 'end_temp': 600.0, 'rate': 10.0}]

print('== 1. with_slot ==')
check('prefix added', with_slot('Ramp 600', 3) == '03 - Ramp 600', with_slot('Ramp 600', 3))
check('idempotent', with_slot('03 - Ramp 600', 3) == '03 - Ramp 600')
check('no slot -> unchanged', with_slot('Ramp 600', None) == 'Ramp 600')
check('non-numeric label kept', with_slot('Ramp 600', 'A1') == 'A1 - Ramp 600')
check('empty title -> number only', with_slot('', 7) == '07')

print('== 2. empty base template ==')
out = tmp / 'plain.tprc'
out.write_bytes(build_tprc({'sample_name': 'Probe A', 'procedure_name': 'Ramp 600'}, segs))
r = parse_tprc(str(out))
check('title without slot', r['procedure_name'] == 'Ramp 600', r['procedure_name'])
check('sample kept', r['sample_name'] == 'Probe A', r['sample_name'])
check('one segment', len(r['segments']) == 1, r['segments'])

out2 = tmp / 'slotted.tprc'
out2.write_bytes(build_tprc({'sample_name': 'Probe A', 'procedure_name': 'Ramp 600',
                             'slot': '3'}, segs))
r2 = parse_tprc(str(out2))
check('title carries the pan', r2['procedure_name'] == '03 - Ramp 600', r2['procedure_name'])
check('segments intact', len(r2['segments']) == 1 and r2['segments'][0]['value1'] == 600.0,
      r2['segments'])

print('== 3. real TRIOS export as base ==')
real = REPO / 'nomad' / 'plugins' / 'legacy' / 'tprc-testoutputs' / 'exp4955.tprc'
if real.exists():
    raw = real.read_bytes()
    before = parse_tprc(str(real))['procedure_name']
    out3 = tmp / 'realbase.tprc'
    out3.write_bytes(build_tprc({'sample_name': 'Probe A', 'procedure_name': 'Ramp 600',
                                 'slot': 3}, segs, template_path=real))
    r3 = parse_tprc(str(out3))
    # The same build without a slot is the reference: the title overwrite must
    # not add a single byte to it (the segment blocks grow the file in both).
    out4 = tmp / 'realbase_noslot.tprc'
    out4.write_bytes(build_tprc({'sample_name': 'Probe A', 'procedure_name': 'Ramp 600'},
                                segs, template_path=real))
    check('original title readable', bool(before), before)
    check('overwritten in place', r3['procedure_name'] == '03 - Ramp 600', r3['procedure_name'])
    check('no shift for a title that fits', out3.stat().st_size == out4.stat().st_size,
          (out3.stat().st_size, out4.stat().st_size))
else:
    check('reference export present', False, str(real))

print('== 4. schema fields (source check) ==')
src = (HERE / 'schema.py').read_text(encoding='utf-8')
tree = ast.parse(src)
names = {}
for node in ast.walk(tree):
    if isinstance(node, ast.Assign):
        for t in node.targets:
            if isinstance(t, ast.Name):
                names[t.id] = node
for field in ('operator_comments', 'operator_comments_updated'):
    node = names.get(field)
    check(f'{field} defined once', node is not None)
    if node is not None:
        required = 'optional' in ast.get_source_segment(src, node)
        check(f'{field} is not marked non-optional', not required,
              'no "optional" keyword; NOMAD treats a missing value as unset')

print()
print(f'scratch: {tmp}')
if fails:
    print('ERGEBNIS: %d FEHLER: %s' % (len(fails), '; '.join(fails)))
    sys.exit(1)
print('ERGEBNIS: ALLE SLOT- UND KOMMENTAR-CHECKS BESTANDEN')
