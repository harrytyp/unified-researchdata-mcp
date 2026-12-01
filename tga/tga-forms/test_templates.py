"""Checks for the template module (DIT-196). Plain python, no pytest needed.

    python test_templates.py

Covers what the UI relies on: a template keeps the reusable part of the form and
never the per-sample or confirmation keys, saving under the same name replaces
the entry instead of adding a second one, "often used" order follows the use
count, applying a template leaves the confirmations alone, and a NOMAD entry
converts into a template without inventing values.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import templates  # noqa: E402

fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK " if cond else "FAIL"}] {label}' + (f' - {detail}' if detail else ''))
    if not cond:
        fails.append(label)


tmp = tempfile.mkdtemp(prefix='tga_tpl_')
path = os.path.join(tmp, 'templates.json')
USER = 'user-a'

form = {
    'sample_name': 'Probe 42', 'sample_mass': None,
    'crucible_type': 'Platinum', 'gas_atmosphere': 'N2',
    'gas_flow_rate': 200.0, 'balance_flow_rate': 80.0,
    'procedure_name': 'Ramp 600', 'comments': 'trocknen',
    'mass_unit': 'mg', 'temp_unit': '°C', 'rate_unit': '°C/min',
    'time_unit': 'min', 'flow_unit': 'mL/min',
    'metallic': False, 'ms_coupling': False,
    'rules_ack': True, 'consulted': True,
    'requester_email': 'a@b.de', 'notify_requester': True,
    'last_suggestion': 'Ramp 600',
}
segments = [{'type': 'ramp', 'end_temp': 600, 'rate': 10,
             'duration_min': None, 'flow_rate': None}]

print('== 1. snapshot keeps the reusable part only ==')
snap = templates.snapshot(form, segments)
for kept in ('crucible_type', 'procedure_name', 'comments', 'metallic'):
    check(f'keeps {kept}', kept in snap, snap.get(kept))
for dropped in ('sample_name', 'sample_mass', 'rules_ack', 'consulted',
                'requester_email', 'notify_requester', 'last_suggestion',
                # Die Purge-Fluesse sind die Einstellung des Labors in der
                # Bediener-App - kein Teil eines wiederverwendbaren Antrags.
                'gas_flow_rate', 'balance_flow_rate'):
    check(f'drops {dropped}', dropped not in snap)
check('keeps the segments', len(snap['segments']) == 1, snap['segments'])

print('== 2. save, list, replace by name ==')
first = templates.save_template(USER, 'Standard 600', form, segments, path=path)
check('saved with an id', bool(first.get('id')), first.get('id'))
check('starts unused', first.get('used') == 0, first.get('used'))
templates.save_template(USER, 'Zweite', dict(form, procedure_name='Anders'), segments, path=path)
check('two templates', len(templates.list_templates(USER, path=path)) == 2)
templates.save_template(USER, 'Standard 600', dict(form, procedure_name='Neu 700'), segments, path=path)
lst = templates.list_templates(USER, path=path)
check('same name replaces, no duplicate', len(lst) == 2, [e['name'] for e in lst])
check('replacement took the new value',
      any(e.get('procedure_name') == 'Neu 700' for e in lst))
try:
    templates.save_template(USER, '   ', form, segments, path=path)
    check('empty name rejected', False)
except ValueError:
    check('empty name rejected', True)

print('== 3. per requester isolation ==')
check('other user sees nothing', templates.list_templates('user-b', path=path) == [])

print('== 4. often used order ==')
tid = lst[0]['id']
for _ in range(3):
    templates.mark_used(USER, tid, path=path)
ordered = templates.list_templates(USER, path=path)
check('used template first', ordered[0]['id'] == tid, ordered[0]['name'])
check('use count recorded', ordered[0]['used'] == 3, ordered[0]['used'])

print('== 5. apply keeps the confirmations ==')
current = dict(form, rules_ack=False, consulted=False, sample_name='Neu',
               requester_email='c@d.de')
tpl = next(e for e in ordered if e['id'] == tid)
new_form, new_segs = templates.apply_template(tpl, current, [])
check('rules_ack stays False', new_form['rules_ack'] is False)
check('consulted stays False', new_form['consulted'] is False)
check('sample name untouched', new_form['sample_name'] == 'Neu', new_form['sample_name'])
check('email untouched', new_form['requester_email'] == 'c@d.de')
check('template value applied', new_form['procedure_name'] == tpl['procedure_name'],
      new_form['procedure_name'])
check('segments restored', len(new_segs) == 1 and new_segs[0]['end_temp'] == 600, new_segs)

print('== 6. delete ==')
check('delete works', templates.delete_template(USER, tid, path=path))
check('gone from the list',
      all(e['id'] != tid for e in templates.list_templates(USER, path=path)))
check('deleting twice is False', not templates.delete_template(USER, tid, path=path))

print('== 7. NOMAD entry import ==')
entry = {'data': {
    'crucible_type': 'Alumina', 'gas_atmosphere': 'Air',
    'gas_flow_rate': 80.0, 'balance_flow_rate': 80.0,
    'procedure_name': 'Aus NOMAD',
    'sample': {'sample_name': 'Altprobe'},
    'temperature_segments': [
        {'m_def': 'instrument_data.schema.RampSegment', 'end_temp': 900.0, 'rate': 20.0},
        {'m_def': 'instrument_data.schema.IsothermalSegment', 'duration_min': 30.0},
    ]}}
imported = templates.from_nomad_entry(entry)
check('import produced a template', imported is not None)
check('name from the sample', imported['name'] == 'Altprobe', imported['name'])
check('ramp mapped', imported['segments'][0]['type'] == 'ramp', imported['segments'][0])
check('isothermal mapped', imported['segments'][1]['type'] == 'isothermal',
      imported['segments'][1])
check('missing keys not invented', 'comments' not in imported['form'],
      sorted(imported['form']))
check('empty entry -> None', templates.from_nomad_entry({'data': {}}) is None)

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print('ERGEBNIS: ALLE TEMPLATE-CHECKS BESTANDEN')
