"""Beweisen, dass die Flüsse in DIE EINZEL-.tprc kommen (Server-Pfad).

Legt einen echten Antrag an (wie das Formular), wartet auf die Verarbeitung
und zieht die erzeugte .tprc herunter. Geprueft wird die Blockfolge im
Programm: MassFlow -> BalanceFlow -> erster Temperaturschritt.

Der Antrag wird danach wieder geloescht, damit die Uebersicht sauber bleibt.

    python check_tprc_flows.py
"""
import json
import os
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request

HOST = 'https://researchdata.e-conversion.de/nomad-oasis/api/v1'
USER = '41875c3d-785d-4c2f-a7f5-1c81e6290276'
NAMES = {0x06: 'Ramp', 0x04: 'Iso', 0x0e: 'Mass', 0x13: 'Bal'}
fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}'
          + (f' - {str(detail)[:150]}' if detail else ''))
    if not cond:
        fails.append(label)


def mint(seconds=1800):
    remote = ('docker exec nomad_oasis_app python3 -c '
              '"from nomad.auth.tokens import generate_simple_token as g; '
              f"print(g('{USER}', {seconds}))\"")
    out = subprocess.run(['ssh', '-o', 'BatchMode=yes',
                          'debian@researchmcp.duckdns.org', remote],
                         capture_output=True, text=True, timeout=120)
    return out.stdout.strip().splitlines()[-1] if out.stdout.strip() else ''


def api(method, path, token, body=None, raw=False):
    url = HOST + path
    data = None
    headers = {'Authorization': f'Bearer {token}'}
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            payload = r.read()
            return r.status, (payload if raw else json.loads(payload.decode() or 'null'))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode('utf-8', 'replace')[:300]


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


def main():
    tok = mint()
    print(f'Token: {"ja" if tok else "NEIN"}')
    if not tok:
        return 1

    from importlib import util
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'tga', 'tga-forms'))
    import nomad_api
    # Das Archiv MUSS ueber build_archive gehen: es liefert den data-Rahmen
    # ({'data': {...}}) und die kanonischen Einheiten. Ein flach gebautes
    # Archiv wird von NOMAD angenommen, aber nicht verarbeitet - dann entsteht
    # gar keine .tprc.
    form = {
        'sample_name': 'FlowCheck A',
        'procedure_name': 'FlowCheck Ramp 600',
        'crucible_type': 'Platinum',
        'gas_atmosphere': 'N2',
        'gas_flow_rate': 200,
        'balance_flow_rate': 80,
        'segments': [{'type': 'ramp', 'end_temp': 600, 'rate': 10}],
    }
    archive = nomad_api.build_archive(form)
    d = archive.get('data') or {}
    print('  Archiv: gas=%s balance=%s' % (d.get('gas_flow_rate'),
                                           d.get('balance_flow_rate')))
    print('== Antrag anlegen ==')
    # NOMAD nimmt das Archiv als multipart-Datei, nicht als JSON - genau wie
    # das Formular es macht (nomad_api.create_tga_upload).
    import urllib.parse
    boundary = '----tgacheck'
    payload = json.dumps(archive).encode()
    CRLF = chr(13) + chr(10)
    body = (b'--' + boundary.encode() + CRLF.encode()
            + b'Content-Disposition: form-data; name="file"; '
            + b'filename="FlowCheck.archive.json"' + CRLF.encode()
            + b'Content-Type: application/octet-stream' + CRLF.encode()
            + CRLF.encode()
            + payload
            + CRLF.encode() + b'--' + boundary.encode() + b'--' + CRLF.encode())
    url = HOST + '/uploads?upload_name=' + urllib.parse.quote('FlowCheck Ramp 600')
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
        uid = (json.loads(raw).get('data') or {}).get('upload_id') \
            if raw.strip().startswith('{') else None
    except Exception:
        pass
    print('  upload_id:', uid)
    if not uid:
        # Ohne JSON-Antwort den neuesten Upload mit diesem Namen suchen
        st_l, lst = api('GET', '/uploads?per_page=20&order=desc', tok)
        if st_l == 200 and isinstance(lst, dict):
            for item in lst.get('data', []):
                if 'FlowCheck' in str(item.get('upload_name', '')):
                    uid = item.get('upload_id')
                    break
        print('  nachgesehen:', uid)
    if not uid:
        return 1

    print('== Verarbeitung abwarten ==')
    tprc = b''
    for i in range(40):
        time.sleep(6)
        st, files = api('GET', f'/uploads/{uid}/rawdir', tok)
        if st != 200:
            continue
        # rawdir antwortet als Verzeichnisobjekt:
        # {'directory_metadata': {'content': [{'name': ..., 'is_file': True}]}}
        meta = files.get('directory_metadata') if isinstance(files, dict) else None
        entries = (meta or {}).get('content') if isinstance(meta, dict) else None
        entries = entries or (files.get('data') if isinstance(files, dict) else files) or []
        names = [str(e.get('name') or e.get('path') or '') for e in entries
                 if isinstance(e, dict)]
        if i == 1:
            print('  Dateien:', names[:8])
        name = next((n for n in names if n.lower().endswith('.tprc')), None)
        if not name:
            continue
        st2, blob = api('GET', f'/uploads/{uid}/raw/'
                         + urllib.parse.quote(name), tok, raw=True)
        if st2 == 200 and isinstance(blob, bytes) and blob[:1] == b'\x09':
            tprc = blob
            print(f'  .tprc nach {(i + 1) * 6}s: {name} ({len(blob)} B)')
            break
    check('Server hat eine .tprc erzeugt', bool(tprc), len(tprc))

    if tprc:
        print('== Blockfolge im Programm ==')
        seq = blocks(tprc)
        print('  ', ' -> '.join(f'{NAMES.get(t, hex(t))} {v:.0f}' for t, v in seq))
        check('Fluss-Bloecke stehen vorne',
              len(seq) >= 3 and seq[0][0] == 0x0e, [NAMES.get(t) for t, _ in seq[:3]])
        check('MassFlow = 200 (aus dem Antrag)',
              any(t == 0x0e and abs(v - 200) < 0.5 for t, v in seq),
              [v for t, v in seq if t == 0x0e])
        check('BalanceFlow = 80 (aus dem Antrag)',
              any(t == 0x13 and abs(v - 80) < 0.5 for t, v in seq),
              [v for t, v in seq if t == 0x13])
        check('Temperaturschritt danach',
              any(t == 0x06 for t, _ in seq), [NAMES.get(t) for t, _ in seq])

    print('== Aufraeumen ==')
    st, _ = api('DELETE', f'/uploads/{uid}', tok)
    check('Test-Upload geloescht', st in (200, 204), st)

    print()
    if fails:
        print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
        return 1
    print('ERGEBNIS: FLUESSE STEHEN IN DER EINZEL-.tprc')
    return 0


if __name__ == '__main__':
    sys.exit(main())
