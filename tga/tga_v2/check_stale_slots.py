"""Raeumt Slot-Zuweisungen auf, die zu keinem Upload mehr gehoeren.

Ein Slot ist eine Position im Teller, also eine Zuweisung von upload_id -> NN.
Bleibt die Zuweisung stehen, nachdem der Upload verschwunden ist (geloescht,
Testlauf, anderer Server), ist die Position dauerhaft belegt: das Geraet
meldet "Slot 01 ist schon belegt" fuer einen Slot, der leer ist, und niemand
kann das in der Oberflaeche sehen oder loesen - die Karte, auf der man den Slot
freigeben muesste, existiert nicht mehr.

Das Skript arbeitet auf der Config, die es bekommt, und schreibt nur, wenn es
etwas geaendert hat. Standard ist ein Probelauf; --apply schreibt.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def config_path(explicit: str = '') -> Path:
    if explicit:
        return Path(explicit)
    import os
    env_dir = os.environ.get('TGA_CONFIG_DIR')
    if env_dir:
        return Path(env_dir) / '.tga_nomad_config.json'
    return Path.home() / '.tga_nomad_config.json'


def stale_assignments(cfg: dict, live_ids: set[str]) -> dict:
    """Slot assignments whose upload is not in `live_ids`."""
    out = {}
    for uid, entry in (cfg.get('slot_assignments') or {}).items():
        if uid not in live_ids:
            out[uid] = entry
    return out


def stale_statuses(cfg: dict, live_ids: set[str]) -> dict:
    out = {}
    for uid, entry in (cfg.get('sample_status') or {}).items():
        if uid not in live_ids:
            out[uid] = entry
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Remove slot assignments for uploads '
                                             'that no longer exist.')
    ap.add_argument('--config', default='', help='path to .tga_nomad_config.json')
    ap.add_argument('--live', default='', help='comma separated upload ids that exist; '
                                             'omit to ask NOMAD')
    ap.add_argument('--apply', action='store_true', help='write the change (default: dry run)')
    args = ap.parse_args(argv)

    path = config_path(args.config)
    if not path.exists():
        print(f'No config at {path}')
        return 1
    cfg = json.loads(path.read_text(encoding='utf-8'))

    if args.live:
        live = {x.strip() for x in args.live.split(',') if x.strip()}
        source = 'argument'
    else:
        # The app's own client, so the ids are the ones it would load.
        from backend import Backend
        b = Backend()
        rows = b.refresh()
        if not rows:
            print('Could not read the upload list (no connection?). Pass --live '
                  'explicitly if you know the ids.')
            return 2
        live = {r['upload_id'] for r in rows}
        source = f'NOMAD ({len(live)} TGA uploads)'

    slots = stale_assignments(cfg, live)
    statuses = stale_statuses(cfg, live)

    print(f'Config: {path}')
    print(f'Live ids from {source}: {len(live)}')
    print(f'Slot assignments total: {len(cfg.get("slot_assignments") or {})}')
    print(f'  stale: {len(slots)}')
    for uid, entry in slots.items():
        print(f'    {uid[:14]:14} slot {entry.get("slot")}  (upload gone)')
    print(f'Statuses total: {len(cfg.get("sample_status") or {})}')
    print(f'  stale: {len(statuses)}')
    for uid in statuses:
        print(f'    {uid[:14]:14} {statuses[uid]}  (upload gone)')

    if not slots and not statuses:
        print('Nothing to clean.')
        return 0

    if not args.apply:
        print('\nDry run. Re-run with --apply to remove these entries.')
        return 0

    backup = path.with_suffix('.json.bak')
    shutil.copy2(path, backup)
    for uid in slots:
        cfg['slot_assignments'].pop(uid, None)
    for uid in statuses:
        cfg['sample_status'].pop(uid, None)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(cfg, indent=1), encoding='utf-8')
    tmp.replace(path)
    print(f'\nRemoved. Backup: {backup}')
    print(f'Slots left: {len(cfg.get("slot_assignments") or {})}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
