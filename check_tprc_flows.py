"""Beweisen, woher die Purge-Fluesse kommen - und dass sie in JEDER .tprc landen.

Die Fluss-Werte haben genau einen Ort: die Settings der Bediener-App. Geprueft
wird die ganze Kette:

    1. Der Antrag traegt KEINE Fluesse mehr (das Formular bietet sie nicht an,
       und build_archive schreibt sie nicht).
    2. Die .tprc, die der Server erzeugt, traegt nur Temperaturschritte.
    3. tprc_builder.apply_flows setzt mit den Werten aus den Settings EIN
       MassFlow/BalanceFlow-Paar an den Programmanfang - das ist der Weg, den
       die App fuer Einzel-Download UND Batch nimmt.

Am Ende wird der Test-Antrag geloescht.

    env NOMAD_API_INTERNAL=https://.../api/v1 python check_tprc_flows.py
"""
import json
import os
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.environ.get('NOMAD_API_INTERNAL',
                      'https://researchdata.e-conversion.de/nomad-oasis/api/v1')
# nomad_api liest API_INTERNAL beim Import - also VOR dem Import setzen, sonst
# landet der Test gegen den Container-internen Host (app:8000) und scheitert.
os.environ['NOMAD_API_INTERNAL'] = HOST
sys.path.insert(0, os.path.join(HERE, 'nomad', 'plugins'))
sys.path.insert(0, os.path.join(HERE, 'tga', 'tga-forms'))
import nomad_api  # noqa: E402
from tprc_builder import apply_flows  # noqa: E402

USER = '41875c3d-785d-4c2f-a7f5-1c81e6290276'
NAMES = {0x06: 'Ramp', 0x04: 'Iso', 0x0e: 'Mass', 0x13: 'Bal'}
fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}'
          + (f' - {str(detail)[:160]}' if detail else ''))
    if not cond:
        fails.append(label)


def mint(seconds=1800):
    remote = ('docker exec nomad_oasis_app python3 -c '
              '"from nomad.auth.tokens import generate_simple_token as g; '
              f"print(g('{USER}', {seconds}))\"")
    out = subprocess.run(['ssh', '-o', 'BatchMode=yes',
                          'debian@researchmcp.duckdns.org', remote],
                         capture_output=True, text=True, timeout=180)
    lines = [l for l in out.stdout.strip().splitlines() if l.startswith('eyJ')]
    return lines[-1] if lines else ''


def blocks(tprc):
    rec = tprc[tprc.find(b'\x09VERSIONED'):]
    first = rec.find(b'SGMT')
    if first < 0:
        return []
    n = struct.unpack_from('<I', rec, first - 4)[0]
    off, out = first, []
    while off + 16 <= first + n:
        typ = rec[off + 4]
        size = 20 if typ == 0x06 else 16
        out.append((typ, struct.unpack_from('<f', rec, off + 12)[0]))
        off += size
    return out


def region_len(tprc):
    first = tprc.find(b'SGMT')
    return struct.unpack_from('<I', tprc, first - 4)[0] if first > 0 else 0


def api(method, path, token, raw=False):
    req = urllib.request.Request(HOST + path, method=method,
                                 headers={'Authorization': f'Bearer {token}'})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            payload = r.read()
            return r.status, (payload if raw else json.loads(payload.decode() or 'null'))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')[:300]


def main():
    tok = mint()
    check('Token', bool(tok))
    if not tok:
        return 1

    print('== 1. Der Antrag traegt keine Fluesse ==')
    form = {
        'sample_name': 'FlowCheck A',
        'procedure_name': 'FlowCheck Ramp 600',
        'crucible_type': 'Platinum',
        'gas_atmosphere': 'N2',
        'segments': [{'type': 'ramp', 'end_temp': 600, 'rate': 10}],
    }
    arch = nomad_api.build_archive(form)
    data = arch.get('data') or {}
    check('build_archive schreibt keinen gas_flow_rate',
          'gas_flow_rate' not in data, data.get('gas_flow_rate'))
    check('build_archive schreibt keinen balance_flow_rate',
          'balance_flow_rate' not in data, data.get('balance_flow_rate'))

    print('== 2. Antrag anlegen und Server-.tprc holen ==')
    boundary = '----tgacheck'
    crlf = chr(13) + chr(10)
    body = (b'--' + boundary.encode() + crlf.encode()
            + b'Content-Disposition: form-data; name="file"; '
            + b'filename="FlowCheck.archive.json"' + crlf.encode()
            + b'Content-Type: application/octet-stream' + crlf.encode()
            + crlf.encode()
            + json.dumps(arch).encode()
            + crlf.encode() + b'--' + boundary.encode() + b'--' + crlf.encode())
    url = HOST + '/uploads?upload_name=' + urllib.parse.quote(
        'FlowCheck Ramp 600 (automatischer Test)')
    req = urllib.request.Request(
        url, data=body, method='POST',
        headers={'Authorization': f'Bearer {tok}',
                 'Content-Type': f'multipart/form-data; boundary={boundary}',
                 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            st, raw = r.status, r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        st, raw = e.code, e.read().decode('utf-8', 'replace')
    check('Upload angelegt', st in (200, 201), f'{st} {raw[:120]}')
    uid = None
    try:
        uid = (json.loads(raw).get('data') or {}).get('upload_id')
    except Exception:
        pass
    if not uid:
        print(raw[:300])
        return 1
    print('  upload_id:', uid)

    nomad_api.wait_until_idle(tok, uid, timeout=300)
    tprc = b''
    for _ in range(30):
        st, files = api('GET', f'/uploads/{uid}/rawdir', tok)
        meta = files.get('directory_metadata') if isinstance(files, dict) else None
        entries = (meta or {}).get('content') if isinstance(meta, dict) else []
        names = [str(e.get('name') or '') for e in (entries or [])]
        name = next((n for n in names if n.lower().endswith('.tprc')), None)
        if name:
            st2, blob = api('GET', f'/uploads/{uid}/raw/'
                            + urllib.parse.quote(name), tok, raw=True)
            if st2 == 200 and isinstance(blob, bytes) and blob[:1] == b'\x09':
                tprc = blob
                print(f'  {name} ({len(blob)} B)')
                break
        time.sleep(6)
    check('Server hat eine .tprc erzeugt', bool(tprc))
    if not tprc:
        api('DELETE', f'/uploads/{uid}', tok)
        return 1

    print('== 3. Die Server-.tprc hat keinen Vorlauf ==')
    seq = blocks(tprc)
    print('  ', ' -> '.join(f'{NAMES.get(t, hex(t))} {v:.0f}' for t, v in seq))
    check('nur Temperaturschritte, kein MassFlow vom Server',
          bool(seq) and all(t != 0x0e for t, _ in seq),
          [NAMES.get(t) for t, _ in seq])

    print('== 4. Die App setzt die Fluesse aus ihren Settings ein ==')
    # Die Werte, die in den Settings der EXE stehen (N2-Profil).
    SETTINGS_SAMPLE, SETTINGS_BALANCE = 200.0, 80.0
    stamped = apply_flows(tprc, SETTINGS_SAMPLE, SETTINGS_BALANCE)
    got = blocks(stamped)
    print('  ', ' -> '.join(f'{NAMES.get(t, hex(t))} {v:.0f}' for t, v in got))
    check('MassFlow steht vor dem Schritt', bool(got) and got[0][0] == 0x0e,
          [NAMES.get(t) for t, _ in got[:3]])
    check('MassFlow = 200 (Settings)',
          any(t == 0x0e and abs(v - 200) < 0.5 for t, v in got),
          [round(v, 1) for t, v in got if t == 0x0e])
    check('BalanceFlow = 80 (Settings)',
          any(t == 0x13 and abs(v - 80) < 0.5 for t, v in got),
          [round(v, 1) for t, v in got if t == 0x13])
    check('Temperaturschritt bleibt erhalten',
          any(t == 0x06 and abs(v - 600) < 0.5 for t, v in got),
          [round(v, 1) for t, v in got if t == 0x06])

    print('== 5. Die Datei bleibt strukturell heil ==')
    lt = stamped.find(b'\x0cLengthTagged')
    first = stamped.find(b'SGMT')
    region = region_len(stamped)
    check('Blockregion endet an LengthTagged', first + region == lt,
          f'{first}+{region} vs {lt}')
    check('Region wuchs um 32 B (Mass + Balance)',
          region - region_len(tprc) == 32, region - region_len(tprc))
    check('MassFlow nur einmal eingefuegt (kein Doppel-Stempel)',
          len([1 for t, _ in got if t == 0x0e]) == 1,
          len([1 for t, _ in got if t == 0x0e]))
    check('zweimal anwenden aendert nichts mehr',
          blocks(apply_flows(stamped, SETTINGS_SAMPLE, SETTINGS_BALANCE)) == got,
          '')

    print('== Aufraeumen ==')
    st, _ = api('DELETE', f'/uploads/{uid}', tok)
    check('Test-Upload geloescht', st in (200, 204), st)

    print()
    if fails:
        print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
        return 1
    print('ERGEBNIS: Fluesse kommen aus den Settings und landen in der Einzel-.tprc')
    return 0


if __name__ == '__main__':
    sys.exit(main())
