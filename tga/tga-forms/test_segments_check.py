"""Die beiden Prüfpfade muessen dasselbe sagen.

Die Form nutzt die Validierung des .tprc-Builders, wenn er importierbar ist, und
sonst eine Kopie. Diese Kopie darf nicht auseinanderlaufen - sonst nimmt die
Form einen Antrag an, den der Server danach ablehnt.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import segments_check as sc

fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}' + (f' - {detail}' if detail else ''))
    if not cond:
        fails.append(label)


CASES = [
    [],
    [{'type': 'ramp', 'end_temp': 400, 'rate': 10}],
    [{'type': 'ramp', 'end_temp': 400}],
    [{'type': 'ramp', 'rate': 10}],
    [{'type': 'ramp', 'end_temp': 400, 'rate': -5}],
    [{'type': 'ramp', 'end_temp': -10, 'rate': 10}],
    [{'type': 'isothermal', 'duration_min': 30}],
    [{'type': 'isothermal'}],
    [{'type': 'isothermal', 'duration_min': -1}],
    [{'type': 'mass_flow', 'flow_rate': 20}],
    [{'type': 'mass_flow'}],
    [{'type': 'balance_flow', 'flow_rate': 40}],
    [{'type': 'ramp', 'end_temp': 400, 'rate': 10},
     {'type': 'isothermal', 'duration_min': 10},
     {'type': 'ramp', 'end_temp': 600, 'rate': 5}],
    [{'type': 'ramp', 'end_temp': 400, 'rate': 10}, {'type': 'isothermal'}],
]

print('== beide Wege vergleichen ==')
for i, segs in enumerate(CASES):
    via_builder = sc.preflight_segments(segs)
    via_copy = sc._fallback(segs)
    same = via_builder == via_copy
    check(f'case {i}: {segs if len(str(segs)) < 60 else str(segs)[:57] + "..."}',
          same, f'builder={via_builder} kopie={via_copy}')

print('\n== die Kopie meldet die richtigen Faelle ==')
check('gueltiges Programm ist fehlerfrei',
      not sc._fallback([{'type': 'ramp', 'end_temp': 400, 'rate': 10}]))
check('fehlende rate wird gemeldet',
      bool(sc._fallback([{'type': 'ramp', 'end_temp': 400}])))
check('negativer Wert wird gemeldet',
      bool(sc._fallback([{'type': 'ramp', 'end_temp': 400, 'rate': -1}])))
check('isotherm ohne Dauer wird gemeldet',
      bool(sc._fallback([{'type': 'isothermal'}])))
check('mass_flow ohne Fluss wird gemeldet', bool(sc._fallback([{'type': 'mass_flow'}])))
check('mass_flow mit Fluss ist fehlerfrei',
      not sc._fallback([{'type': 'mass_flow', 'flow_rate': 20}]))
check('mehrere Segmente werden einzeln geprueft',
      len(sc._fallback([{'type': 'ramp', 'end_temp': 400},
                        {'type': 'isothermal'}])) == 2)

print(f'\nbuilder importierbar: {sc.BUILDER_PRESENT}')
if not sc.BUILDER_PRESENT:
    print('  (Form-Container: nur die Kopie, deshalb dieser Vergleich)')

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print(f'ERGEBNIS: {len(CASES)} Faelle, beide Wege gleich')
