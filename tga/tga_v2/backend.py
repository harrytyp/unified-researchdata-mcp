"""Backend logic for the TGA operator app — pure Python, no UI imports.

Contains: config, sample status, entry metadata helpers, slot assignment
(filename stage), and the TRIOS export folder watcher.
All state lives in a single Backend instance owned by the UI.
"""
import re
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from nomad_client import NomadApiError, NomadClient

# ─── Config ────────────────────────────────────────────────────

import os as _os

# The config lives in the user's home by default. TGA_CONFIG_DIR overrides it:
# tests use it to stay hermetic, and an installation can point several app
# instances at separate configs (e.g. a demo next to the real instrument).
CONFIG_FILE = (Path(_os.environ['TGA_CONFIG_DIR']) / '.tga_nomad_config.json'
               if _os.environ.get('TGA_CONFIG_DIR')
               else Path.home() / '.tga_nomad_config.json')
DEFAULT_CONFIG = {
    'nomad_url': 'https://researchmcp.duckdns.org/nomad-oasis',
    'nomad_pat': '',
    # Folder naming for the operator (no key rename - saves a migration):
    # trios_import_dir = 'TPRC folder' (the .tprc methods TRIOS writes),
    # trios_export_dir = 'Results folder' (the .tri/.xlsx/.json results).
    'trios_import_dir': str(Path.home() / 'TRIOS' / 'Methods'),   # TPRC folder
    'trios_export_dir': str(Path.home() / 'TRIOS' / 'Data'),      # Results folder
    'auto_download': True,
    'auto_upload': True,
    'poll_interval': 15,
    'verify_ssl': False,
    'sample_status': {},           # upload_id -> {'status': ..., 'ts': iso}
    'auto_mark_measured': True,
    'slot_assignments': {},        # upload_id -> {'slot': '03', 'ts': iso}
    'num_pans': 30,                # Pan-Positionen auf dem Board (Settings -> Instrument)
    # Legacy key name kept for installed configs: the FIRST slots are reserved
    # for the lab's INTERNAL use; pan numbering starts after them.
    'external_slots': 5,
    'measured_last_n': 25,         # wie viele gemessene Einträge die Measured-Spalte zeigt
    # Date order of board and list: 'newest' (request arrival, newest first) or
    # 'oldest'. One value drives both views, so they can never disagree.
    'sort_order': 'newest',
    # Instrumenten-Defaults (Settings -> Instrument). Sie gelten für einen neuen
    # Sample-Auftrag; ein Pro-Sample-Override liegt in 'sample_gas'.
    'gas_default': 'N2',           # 'N2' oder 'Air'
    'sample_flow': 200.0,          # mL/min, Settings-Feld = Spiegel von
                                   # gas_profiles[gas_default]['sample']
    'balance_flow': 80.0,          # mL/min, Spiegel von gas_profiles[...]['balance']
    'reserve_flow': 40.0,          # mL/min, gilt für beide Gase
    'flow_unit': 'mL/min',
    'gas_profiles': {              # je Gas: Sample-/Balance-Fluss als Default
        'N2': {'sample': 200.0, 'balance': 200.0},
        'Air': {'sample': 80.0, 'balance': 80.0},
    },
    'sample_gas': {},              # upload_id -> {'gas','sample','balance','ts'}
    'dark_mode': False,
    'language': 'en',              # 'en' (default) or 'de'
    'debug_mode': False,           # True = demo data (FakeClient), no PAT needed
    'update_url': 'https://researchdata.e-conversion.de/tga-operator/latest.json',
    'update_on_start': True,       # check the release feed once per start
    'operator_comments': {},       # upload_id -> [{'ts': iso, 'text': str}] (Operator, nicht
                                  # der Antragsteller; lokal + Datei im Results-Ordner + NOMAD)
    'uploaded_results': {},        # export-filename -> {'target': '<uploaded-versioned-name>', 'ts': iso}
                                  # PERSISTENT log of what the watcher already uploaded — so a
                                  # restart (EXE started AFTER TRIOS finished) does NOT re-upload
                                  # files that are already in NOMAD, but DOES pick up files that
                                  # were present before the app started and never uploaded.
    # WP-ROBUST: durable work queue. Every intended action (download, upload,
    # process trigger, slot assignment) is written here BEFORE it is attempted
    # and removed only after it succeeded; pending entries are retried on every
    # watcher tick. Additive key with a default, so older configs stay readable.
    'work_queue': [],              # [{'id','action','uid','ts','attempts','last_error',...}]
}

STATUSES = ('pending', 'received', 'assigned', 'measured')

STATUS_LABELS = {
    'pending': '○ Angekommen',
    'received': '● Im Labor',
    'assigned': '◫ Im Pan',
    'measured': '◉ Gemessen',
}

STATUS_LABELS_EN = {
    'pending': '○ Arrived',
    'received': '● In lab',
    'assigned': '◫ In pan',
    'measured': '◉ Measured',
}


def i18n(cfg, status_key: str) -> str:
    """Status label in the configured language."""
    if cfg.get('language') == 'de':
        return STATUS_LABELS[status_key]
    return STATUS_LABELS_EN[status_key]


def load_config():
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE) as f:
                cfg = json.load(f)
            for k, v in DEFAULT_CONFIG.items():
                cfg.setdefault(k, v)
            return cfg
        except Exception:
            return dict(DEFAULT_CONFIG)
    return dict(DEFAULT_CONFIG)


def _json_head(path, head_bytes=262144, tail_bytes=262144):
    """The small top-level fields of a TRIOS result, without parsing Results.

    TRIOS result files reach hundreds of megabytes and almost all of it is the
    ``Results`` block. The watcher needs only ``StartTime`` and ``Sample.Name``,
    yet it parsed the whole document: ~0.65 s per 120 MB file, every 15 s, on
    the event loop's own thread - that is what made switching tabs stall for
    seconds.

    Neither end alone is enough, and this is not obvious: ``Sample`` is near the
    start, but ``StartTime`` sits at 119.9 MB of a 120 MB file, right after the
    measurement data and before the ``Log``. A prefix read therefore returned
    nothing for the real file. So this reads both ends cheaply and takes the
    fields from a regex over them - the fields are short scalars, and a wrong
    answer only means the caller's full parse runs (the fallback is kept).

    Returns {} when nothing usable is found.
    """
    found = {}
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            head = f.read(head_bytes)
            tail = b''
            if size > head_bytes:
                f.seek(max(head_bytes, size - tail_bytes))
                tail = f.read()
        text = head.decode('utf-8', 'replace')
        if tail:
            text += tail.decode('utf-8', 'replace')

        match = re.search(r'"StartTime"\s*:\s*"([^"]{0,40})"', text)
        if match:
            found['StartTime'] = match.group(1)

        # Sample.Name must be anchored to the "Sample" block: "Name" also appears
        # under Procedure and inside unit objects, and a bare search picked the
        # wrong one ("PB" from an operator record) on the real file.
        block = re.search(r'"Sample"\s*:\s*\{(.{0,800}?)\n\s*\}', text, re.S)
        if block:
            name = re.search(r'"Name"\s*:\s*"([^"]{0,200})"', block.group(1))
            if name:
                found['Sample'] = {'Name': name.group(1)}
    except Exception:
        return found
    return found


def save_config(cfg):
    """Write the config atomically (tmp file + replace).

    A crash in the middle of the write leaves the previous config intact
    instead of a half-written JSON file (WP-ROBUST). The lock keeps two
    threads (watcher tick, trigger thread) from interleaving.
    """
    try:
        with _CONFIG_LOCK:
            tmp = CONFIG_FILE.with_name(CONFIG_FILE.name + '.tmp')
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(cfg, f, indent=2)
            os.replace(tmp, CONFIG_FILE)
    except Exception as e:
        raise RuntimeError(f'Could not save config: {e}')


# ─── Entry metadata helpers ────────────────────────────────────

# The schema has no 'segment_type' field: each procedure step is a subclass
# (RampSegment, IsothermalSegment, ...) and its type sits in the item's m_def,
# e.g. 'instrument_data.schema.RampSegment'. Names as TRIOS shows them.
_SEGMENT_KINDS = (
    ('isothermal', 'Isothermal'),
    ('massflow', 'Mass Flow'),
    ('balanceflow', 'Balance Flow'),
    ('ramp', 'Ramp'),
)


def segment_kind(seg) -> str:
    """Display type of one procedure segment: from m_def, else a legacy
    'segment_type' key, else inferred from the fields it carries; '?' if
    nothing identifies it."""
    if not isinstance(seg, dict):
        return '?'
    for raw in (seg.get('m_def'), seg.get('segment_type')):
        key = str(raw or '').rsplit('.', 1)[-1].replace('_', '').replace(' ', '').lower()
        for needle, label in _SEGMENT_KINDS:
            if needle in key:
                return label
    if seg.get('duration_min') not in (None, ''):
        return 'Isothermal'
    if seg.get('end_temp') not in (None, '') or seg.get('rate') not in (None, ''):
        return 'Ramp'
    return '?'


def procedure_label(ed):
    """procedure_name, else derived description from segments, else empty."""
    name = ed.get('procedure_name')
    if name:
        return str(name)[:60]
    segs = ed.get('temperature_segments') or []
    if segs:
        kinds = ', '.join(segment_kind(s) for s in segs if isinstance(s, dict))
        return f'{len(segs)} Seg: {kinds}'
    return ''


def author_name(md, upload, cache):
    """Resolve user_id -> real name from entry_metadata.main_author.name.

    Verified: GET /uploads/{id}/entries returns main_author as an object
    {'user_id': ..., 'name': 'Kolja Knodel'} — no extra API call needed.
    """
    ma = md.get('main_author') or {}
    if isinstance(ma, dict):
        name, user_id = str(ma.get('name') or ''), str(ma.get('user_id') or '')
    else:
        name, user_id = '', str(ma or upload.get('main_author') or '')
    if not name:
        for a in (md.get('authors') or []):
            if isinstance(a, dict) and a.get('name'):
                name, user_id = str(a['name']), str(a.get('user_id') or user_id)
                break
    if not name:
        name = cache.get(user_id, '')
    if not name:
        name = f'unknown ({user_id[:8]}…)' if user_id else 'unknown'
    else:
        cache[user_id] = name
    return name


# ─── Slot helpers ──────────────────────────────────────────────

def slot_guid_for(label):
    """Stable GUID from a slot label — documented placeholder convention."""
    import uuid
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f'tga-slot:{label.strip()}')).upper()


def patch_tprc_slot_guid(data, slot_label):
    """Replace the NULL slot GUID in place (search-based, 36 chars).

    NOT enabled by default — see docs/autosampler-slots.md. Kept here so the
    next stage can flip it on once the TRIOS pan GUID convention is verified.
    """
    null_guid = b'00000000-0000-0000-0000-000000000000'
    raw = bytearray(data)
    idx = raw.find(null_guid)
    if idx < 0:
        raise ValueError('No NULL slot GUID found (slot already assigned?)')
    if idx == 0 or raw[idx - 1] != 0x24:
        raise ValueError(f'Unexpected length prefix {raw[idx - 1]:#04x} before slot GUID')
    guid = slot_guid_for(slot_label)
    raw[idx:idx + 36] = guid.encode('ascii')
    return bytes(raw)


# ─── Instrument setup ─────────────────────────────────────────
#
# How many pan positions the autosampler has is a property of the instrument,
# not of the source: the same code runs on a machine with 30 positions and one
# with 40. It lives in the config (Settings -> pan positions) so nothing has to
# be edited here. The value below is only the fallback for a fresh install.

INTERNAL_SLOTS = 5          # fallback only; the lab sets this in Settings
EXTERNAL_SLOTS = INTERNAL_SLOTS   # legacy alias, config key is still 'external_slots'


def num_pans(cfg=None) -> int:
    """Number of pan positions, from the config with a sane floor."""
    cfg = cfg if cfg is not None else {}
    try:
        value = int(cfg.get('num_pans') or 0)
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else 30


def internal_slots(cfg=None) -> int:
    """How many of the first slots the lab reserves for INTERNAL analyses.

    The config key is still 'external_slots' because an installed app already
    carries it; the meaning is the opposite of the old label: these positions
    are kept for the lab's own measurements, and automatic pan numbering starts
    after them.
    """
    cfg = cfg if cfg is not None else {}
    try:
        value = int(cfg.get('external_slots'))
    except (TypeError, ValueError):
        value = INTERNAL_SLOTS
    return max(0, value)


def internal_slot_range(cfg=None) -> str:
    """'01-05' for the reserved internal block, or '' when nothing is reserved."""
    n = internal_slots(cfg)
    if n <= 0:
        return ''
    return '01' if n == 1 else f'01-{n:02d}'


def external_slots(cfg=None) -> int:
    """Legacy alias for internal_slots (existing callers/tests)."""
    return internal_slots(cfg)


def external_slot_range(cfg=None) -> str:
    """Legacy alias for internal_slot_range (existing callers/tests)."""
    return internal_slot_range(cfg)


# ─── Durable work queue ───────────────────────────────────────
#
# WP-ROBUST: nothing may be lost, every step resumes where it stopped.
# An intended action is appended to config['work_queue'] BEFORE it is tried and
# removed only after it succeeded. A failed action stays in the queue with an
# attempt counter; watcher_tick() (and the app start) retries whatever is still
# pending. After MAX_ATTEMPTS the entry turns into state 'failed': it stays in
# the queue for the operator to see (card marker + log) but is not retried.
QUEUE_ACTIONS = ('download_tprc', 'upload_result', 'trigger_process', 'assign_slot')
MAX_ATTEMPTS = 5
_CONFIG_LOCK = threading.RLock()


def queue_id(action, uid, extra=''):
    """Stable id of a queue entry - a retry must find the SAME entry, not add one."""
    return f'{action}:{uid}:{extra}'


def queue_entries(cfg):
    """Queue as list (never trust the raw config type)."""
    q = cfg.get('work_queue')
    if not isinstance(q, list):
        q = cfg['work_queue'] = []
    return q


def queue_entry(cfg, qid):
    return next((e for e in queue_entries(cfg) if isinstance(e, dict)
                 and e.get('id') == qid), None)


def queue_enqueue(cfg, action, uid, extra='', **fields):
    """Write the intent to the queue and persist it. Returns the entry.

    Idempotent: the same (action, uid, extra) twice returns the existing entry
    instead of adding a second one - watcher ticks re-run constantly.
    """
    if action not in QUEUE_ACTIONS:
        raise ValueError(f'unknown queue action {action}')
    qid = queue_id(action, uid, extra)
    e = queue_entry(cfg, qid)
    if e is not None:
        return e
    e = {'id': qid, 'action': action, 'uid': uid,
         'ts': datetime.now().isoformat(timespec='seconds'),
         'attempts': 0, 'state': 'pending', 'last_error': ''}
    if extra:
        e['key'] = extra
    e.update(fields)
    queue_entries(cfg).append(e)
    save_config(cfg)
    return e


def queue_remove(cfg, qid):
    """Drop an entry after it succeeded; persists only when something changed."""
    q = queue_entries(cfg)
    keep = [e for e in q if not (isinstance(e, dict) and e.get('id') == qid)]
    if len(keep) == len(q):
        return False
    cfg['work_queue'] = keep
    save_config(cfg)
    return True


def queue_fail(cfg, qid, error):
    """Count a failed attempt. Returns the entry, or None if it is gone.

    state stays 'pending' below MAX_ATTEMPTS and flips to 'failed' at the
    limit - the entry then stays visible but is no longer retried.
    """
    e = queue_entry(cfg, qid)
    if e is None:
        return None
    e['attempts'] = int(e.get('attempts') or 0) + 1
    e['last_error'] = str(error)[:300]
    e['last_attempt'] = datetime.now().isoformat(timespec='seconds')
    if e['attempts'] >= MAX_ATTEMPTS:
        e['state'] = 'failed'
    save_config(cfg)
    return e


def queue_pending(cfg):
    """Entries that still deserve a retry (not done, not given up)."""
    return [e for e in queue_entries(cfg)
            if isinstance(e, dict) and e.get('state', 'pending') == 'pending']


def queue_for(cfg, uid):
    """Live queue entries of one sample (for the card marker)."""
    return [e for e in queue_entries(cfg)
            if isinstance(e, dict) and e.get('uid') == uid
            and e.get('state') != 'done']


def by_registration(rows):
    """Sort samples by the date their request arrived, oldest first.

    The crucible number follows the registration order (the first request gets
    slot 01), so the order must come from the upload's creation time - not from
    the order in which cards happened to be selected or dropped.
    """
    return sorted(rows or [],
                  key=lambda r: (str(r.get('upload_create_time') or ''),
                                 str(r.get('upload_id') or '')))


DATE_SORT_ORDERS = ('newest', 'oldest')


def sort_rows(rows, order='newest'):
    """Display order by request arrival (DIT-287).

    'Time' is `upload_create_time`, never a status timestamp or a pan slot: a
    sample that is moved around the board or gets a slot keeps its position.
    Newest first is the default; the same rule is used by the board and list.
    """
    reverse = str(order or 'newest').lower() != 'oldest'
    return sorted(rows or [],
                  key=lambda r: (str(r.get('upload_create_time') or ''),
                                 str(r.get('upload_id') or '')),
                  reverse=reverse)


def _flows_applied(flows) -> bool:
    """Traegt das Profil ueberhaupt einen Fluss, den die App einsetzen soll?"""
    return bool(flows) and (flows.get('sample') is not None
                            or flows.get('balance') is not None)


def _stamp_flows(path, flows):
    """Die Purge-Fluesse in eine heruntergeladene .tprc einsetzen.

    Das ist der EINE Ort, an dem die Fluss-Werte ins Methodenfile kommen: die
    App liest sie aus ihren Settings (gas_profiles) und schreibt sie hier in
    beide Wege - Einzel-Download und Batch. Ein Fehler darf den Download nicht
    scheitern lassen; die Datei bleibt dann ohne Vorlauf, wie sie vom Server
    kam, und das Log sagt warum.
    """
    if not _flows_applied(flows):
        return False
    try:
        import sys as _sys
        plugin_dir = next((d for d in (
            Path(__file__).resolve().parent,
            Path(__file__).resolve().parents[2] / 'nomad' / 'plugins',
            Path('/app/plugins')) if (d / 'tprc_builder.py').is_file()), None)
        if plugin_dir is None:
            return False
        if str(plugin_dir) not in _sys.path:
            _sys.path.insert(0, str(plugin_dir))
        from tprc_builder import apply_flows
        with open(path, 'rb') as fh:
            raw = fh.read()
        patched = apply_flows(raw, flows.get('sample'), flows.get('balance'))
        if patched != raw:
            tmp = Path(str(path) + '.flows')
            tmp.write_bytes(patched)
            tmp.replace(path)
        return True
    except Exception:
        return False


def _already_stamped(path, flows) -> bool:
    """Steht das Fluss-Paar schon in der Datei? (dann nicht neu laden)"""
    if not _flows_applied(flows):
        return False
    try:
        import struct as _struct
        raw = Path(path).read_bytes()
        # Die Blockregion beginnt am ersten SGMT; das Laengenfeld steht direkt
        # davor (gemessen am Geraet: Feld 70, Bloecke 74..110, LengthTagged 110).
        first = raw.find(b'SGMT')
        if first < 4:
            return False
        region = _struct.unpack_from('<I', raw, first - 4)[0]
        off, end = first, first + region
        while off + 16 <= end:
            if raw[off + 4] == 0x0E:
                return True
            off += 20 if raw[off + 4] == 0x06 else 16
        return False
    except Exception:
        return False


def slot_filename(sample, slot, uid):
    """Filename convention: {Slot}_{Sample}.tprc.

    The pan number comes FIRST: it is how the operator finds a method again in
    TRIOS and how the files sort in the method folder. This has to match what
    the server writes into the entry (`tprc_filename` = `NN_sample.tprc`), or
    the same sample appears under two names and the watcher stops matching.
    """
    base = sample if sample else f'exp{uid[:8]}'
    try:
        label = f'{int(str(slot).strip()):02d}'
    except (TypeError, ValueError):
        label = str(slot).strip()
    return f'{label}_{base}.tprc'


# ─── Backend ───────────────────────────────────────────────────

class Backend:
    """All app state + business logic. UI-agnostic; UI calls these methods."""

    def __init__(self, client=None):
        self.refreshing = False
        self.config = load_config()
        self.client = client
        self.uploads = []            # enriched upload dicts (UI rows/cards)
        self.author_cache = {}       # user_id -> name
        self.file_owner = {}         # local filename -> upload_id
        self.log_lines = []          # [(ts, tag, msg)] for the UI log
        self.watcher_running = False
        self.last_scan = None
        # Files seen by the previous watcher pass, used to tell the caller whether
        # anything changed (and a redraw is worth it). It was only ever assigned,
        # never initialised, so the very first compare hit AttributeError and the
        # whole pass died - silently, from a timer.
        self._seen_files: set = set()
        self.on_log = None           # callback(ts, tag, msg) — set by UI
        # Trigger timings. Attributes, not constants, so a test can drive the
        # thread synchronously without waiting 5 real seconds (WP-ROBUST).
        self.trigger_grace = 5.0     # let the PUT workflow register first
        self.trigger_retry_delay = 6.0
        self.trigger_idle_timeout = 180
        self.trigger_attempts = 3    # 'still processing' retries per run
        self._trigger_threads = {}   # uid -> Thread (no double trigger)
        self._trigger_lock = threading.Lock()
        # Marker "already tried in this tick". Must NOT be '' - a failed entry
        # written by an earlier run also carries '' , and comparing equal would
        # skip it forever, so nothing would ever be retried after a restart.
        self._queue_tick = datetime.now().isoformat(timespec='microseconds')
        # DIT-282: mtime of the config file at the last login check. The gate
        # polls for a NOMAD sign-in that was written by a browser tab; the file
        # is only parsed again when its mtime actually changed, so a 1 Hz timer
        # does not re-read (and re-parse) the JSON on every tick.
        self._login_file_stamp = None

    # ── Logging ────────────────────────────────────────────────

    def log(self, msg, tag='info'):
        entry = (datetime.now().strftime('%H:%M:%S'), tag, msg)
        self.log_lines.append(entry)
        if len(self.log_lines) > 500:
            self.log_lines = self.log_lines[-500:]
        if self.on_log:
            self.on_log(*entry)

    # ── Display order (DIT-287) ───────────────────────────────

    def sort_order(self):
        """Persisted date order, with a safe fallback for old/edited configs."""
        order = str(self.config.get('sort_order') or 'newest').lower()
        return order if order in DATE_SORT_ORDERS else 'newest'

    def set_sort_order(self, order):
        """Persist 'newest'/'oldest' so board and list survive a restart."""
        order = str(order or '').lower()
        if order not in DATE_SORT_ORDERS:
            return False
        self.config['sort_order'] = order
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not save sort order: {e}', 'err')
        return True

    def _sort_rows(self, rows):
        """The ONE display rule shared by board and list."""
        return sort_rows(rows, self.sort_order())

    # ── Work queue (WP-ROBUST) ────────────────────────────────

    def queue_for(self, uid):
        """Live queue entries of one sample (card marker, detail panel)."""
        return queue_for(self.config, uid)

    def queue_state(self):
        """Aggregate queue state for the footer/status line."""
        entries = [e for e in queue_entries(self.config) if isinstance(e, dict)]
        pending = [e for e in entries if e.get('state', 'pending') == 'pending']
        return {
            'total': len(entries),
            'pending': len(pending),
            'retrying': len([e for e in pending if int(e.get('attempts') or 0) > 0]),
            'failed': len([e for e in entries if e.get('state') == 'failed']),
        }

    def queue_marker(self, uid):
        """What the card must show for this sample, or None.

        {'level': 'retry'|'failed', 'icon', 'color', 'text', 'tooltip'}
        A permanent failure must be visible where the operator works, not only
        in the log - the card carries 'gave up' instead of silently doing
        nothing every 15 s.
        """
        entries = [e for e in self.queue_for(uid)
                   if e.get('action') in ('upload_result', 'trigger_process', 'download_tprc')]
        if not entries:
            return None
        failed = [e for e in entries if e.get('state') == 'failed']
        if failed:
            e = failed[0]
            return {'level': 'failed', 'icon': 'error', 'color': 'red-6',
                    'text': f'{len(failed)} step(s) gave up',
                    'tooltip': f'{e.get("action")} stopped after {MAX_ATTEMPTS} tries: '
                               f'{e.get("last_error") or "unknown error"}'}
        best = max(entries, key=lambda e: int(e.get('attempts') or 0))
        attempts = int(best.get('attempts') or 0)
        if attempts <= 0:
            return None
        return {'level': 'retry', 'icon': 'sync', 'color': 'orange-7',
                'text': f'retrying ({attempts}/{MAX_ATTEMPTS})',
                'tooltip': f'{best.get("action")} failed: {best.get("last_error") or "?"} '
                           f'- next try on the next watcher tick'}

    def _queue_log_fail(self, entry, error):
        """One log line per failed attempt: 'retrying (2/5)' or 'gave up'."""
        if entry is None:
            return
        label = f'{entry.get("action")} {str(entry.get("uid") or "")[:8]}'
        n = int(entry.get('attempts') or 0)
        if entry.get('state') == 'failed':
            self.log(f'{label}: gave up after {n} tries - {error}', 'err')
        else:
            self.log(f'{label}: retrying ({n}/{MAX_ATTEMPTS}) - {error}', 'warn')

    def _queue_attempt(self, qid, job):
        """Run one queue job; count a failed attempt instead of raising.

        The entry was written BEFORE the attempt (queue_enqueue persisted it),
        so even a hard crash between the two leaves the intent on disk.
        """
        e = queue_entry(self.config, qid)
        if e is None:
            return False
        try:
            job()
        except Exception as ex:
            entry = queue_fail(self.config, qid, ex)
            if entry is not None:
                entry['tick'] = self._queue_tick
                try:
                    save_config(self.config)
                except Exception:
                    pass
            self._queue_log_fail(entry, ex)
            return False
        queue_remove(self.config, qid)
        return True

    def _run_entry(self, e):
        """Run one queue entry once. Returns ('done', result) or ('retry', error).

        Both the manual actions and the tick share this, so a retry follows the
        exact same path as the first attempt.
        """
        if e is None:
            return 'retry', 'queue entry missing'
        qid = e['id']
        before = queue_entry(self.config, qid)
        if before is None:
            return 'retry', 'queue entry missing'
        if before.get('state') == 'failed':
            return 'retry', before.get('last_error') or 'gave up earlier'
        try:
            result = self._dispatch(before)
        except Exception as ex:
            entry = queue_fail(self.config, qid, ex)
            if entry is not None:
                entry['tick'] = self._queue_tick
                try:
                    save_config(self.config)
                except Exception:
                    pass
            self._queue_log_fail(entry, ex)
            return 'retry', str(ex)
        queue_remove(self.config, qid)
        return 'done', result

    def _raw_names(self, uid):
        """Raw file names of an upload (raises - a listing failure is not 'empty')."""
        return {str(f.get('path', f.get('name', '')))
                for f in (self.client.list_raw_files(uid) or [])}

    def _dispatch(self, e):
        """Execute one queue entry by name; returns the job's result."""
        action = e.get('action')
        if action == 'upload_result':
            return self._job_upload(e)
        if action == 'download_tprc':
            return self._job_download(e)
        if action == 'assign_slot':
            return self._job_assign(e)
        if action == 'trigger_process':
            return self._job_trigger(e)
        self.log(f'Queue: dropping unknown action {action!r}', 'warn')
        queue_remove(self.config, e['id'])
        return None

    def process_queue(self):
        """Retry every pending queue entry ONCE. Returns (done, retrying, failed).

        Called on app start and at the end of every watcher tick - so a restart
        and a recovered network both resume where the action stopped. An entry
        already attempted in this tick is skipped (one attempt per tick, so a
        flapping server cannot burn the whole budget in one pass).
        """
        done = retrying = failed = 0
        # Every call is one pass: stamp a fresh marker so entries written by an
        # earlier run (or by a failing attempt) get their chance now.
        self._queue_tick = datetime.now().isoformat(timespec='microseconds')
        for snap in queue_pending(self.config):
            qid = snap.get('id')
            e = queue_entry(self.config, qid)
            if e is None or e.get('tick') == self._queue_tick:
                continue
            # A trigger waits for its upload (restart between PUT and trigger).
            after = e.get('after')
            if after and queue_entry(self.config, after) is not None:
                continue
            # _run_entry (not _dispatch) is what removes a finished entry and
            # counts the attempts - calling _dispatch here left every success
            # in the queue and retried it forever.
            kind, val = self._run_entry(e)
            if kind == 'done':
                done += 1
            else:
                entry = queue_entry(self.config, qid)
                if entry is not None and entry.get('state') == 'failed':
                    failed += 1
                else:
                    retrying += 1
        return done, retrying, failed

    # ── Status ─────────────────────────────────────────────────

    def manual_status(self, uid):
        st = (self.config.get('sample_status') or {}).get(uid)
        if isinstance(st, dict):
            return st.get('status') if st.get('status') in STATUSES else None
        return st if st in STATUSES else None

    def display_status(self, uid, has_result=False):
        manual = self.manual_status(uid)
        # A result on disk wins over a manual 'assigned'/'received': the
        # measurement is done, and leaving the card in the pan column after the
        # result arrived is exactly the "I have to click it myself" complaint.
        # An explicit 'measured' or 'pending' stays the operator's decision.
        if has_result and self.config.get('auto_mark_measured', True) \
                and manual in (None, 'received', 'assigned'):
            return 'measured'
        if manual:
            return manual
        slot = self.slot_for(uid)
        if slot:
            return 'assigned'
        return 'pending'

    def set_status(self, uid, status):
        if not uid or status not in STATUSES:
            return
        self.config.setdefault('sample_status', {})[uid] = {
            'status': status, 'ts': datetime.now().isoformat(timespec='seconds')}
        # Leaving 'assigned' (to ANY other status, incl. measured) means the
        # sample left the pan: clear its slot so it disappears from the grid.
        if status != 'assigned' and uid in self.config.get('slot_assignments', {}):
            del self.config['slot_assignments'][uid]
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not save status: {e}', 'err')
        self.log(f'Status {uid[:8]} → {status}', 'ok')

    def clear_status(self, uid):
        if uid in self.config.get('sample_status', {}):
            del self.config['sample_status'][uid]
            try:
                save_config(self.config)
            except Exception as e:
                self.log(f'Could not save status: {e}', 'err')

    def export_batch_tseq(self, upload_ids):
        """Write one .tseq for several samples - the TRIOS batch import (DIT-206).

        A drop-off series (one material, several conditions) is several samples in
        one run. TRIOS imports a .tseq as a list of procedures, so the operator
        gets one file instead of adding method after method by hand.

        The batch goes next to the single-sample methods in the .tprc folder,
        named after the first and last pan so it sorts with them. Every sample
        needs a slot: without a pan number the record would have no position and
        TRIOS could not place it, so unassigned samples are reported, not guessed.
        """
        rows = [r for r in self.uploads if r['upload_id'] in set(upload_ids)]
        if not rows:
            return {'ok': False, 'reason': 'nothing selected'}
        missing = [r for r in rows if not self.slot_for(r['upload_id'])]
        if missing:
            names = ', '.join((r.get('sample') or r['upload_id'][:8]) for r in missing[:5])
            return {'ok': False,
                    'reason': f'no pan number for: {names}. Assign a slot first.'}

        folder = Path(self.config.get('trios_import_dir', '') or '.')
        if not folder.is_dir():
            return {'ok': False, 'reason': f'.tprc folder not found: {folder}'}

        procedures = []
        for r in sorted(rows, key=lambda x: str(self.slot_for(x['upload_id']))):
            uid = r['upload_id']
            # The purge flows are set in the app's Settings (gas_profiles per
            # gas, plus the reserve flow). Without handing them to the builder
            # the .tseq carried ONLY temperature steps: TRIOS then shows no
            # pre-flow for the run. DIT-292: apply_flows writes the
            # MassFlow/BalanceFlow pair ONCE, at the start of the program -
            # not in front of every step. The values were correct in the
            # Settings all along - they just never reached the file.
            flows = self.flows_for(uid)
            procedures.append({
                'sample_name': r.get('sample') or f'exp{uid[:8]}',
                'procedure_name': r.get('procedure') or '',
                'gas_atmosphere': flows.get('gas') or 'Nitrogen',
                'slot': self.slot_for(uid),
                # DIT-297: the pan type and the signed-in operator go into the
                # record itself. The row defaults the pan to Platinum HT (the
                # lab standard); an Alumina request is passed through and the
                # builder leaves the pan field untouched (no measured marker).
                'crucible_type': r.get('crucible_type') or 'Platinum HT',
                'operator_name': self.current_operator() or '',
                'segments': r.get('segments') or [],
                'flows': flows,
            })

        import sys as _sys
        # The builder lives next to this file in a checkout, in the plugin folder
        # on the server, and flat beside the EXE (PyInstaller unpacks there). Look
        # in all three - the old single path made the batch export silently
        # unavailable in the packaged app.
        candidates = [Path(__file__).resolve().parent]
        try:
            candidates.append(Path(__file__).resolve().parents[2] / 'nomad' / 'plugins')
        except IndexError:
            pass
        candidates.append(Path('/app/plugins'))
        plugin_dir = next((d for d in candidates if (d / 'tseq_builder.py').is_file()), None)
        if plugin_dir is None:
            return {'ok': False,
                    'reason': 'tseq_builder.py not found next to the app - '
                              'this build is missing the batch module'}
        # Keep the folder on sys.path: tseq_builder imports tprc_builder lazily,
        # so removing it right after the import breaks the second import.
        added = str(plugin_dir) not in _sys.path
        if added:
            _sys.path.insert(0, str(plugin_dir))
        try:
            from tseq_builder import build_tseq
            data = build_tseq(procedures)
        except ImportError as e:
            return {'ok': False, 'reason': f'tseq_builder not available: {e}'}
        except Exception as e:
            self.log(f'Batch build failed: {e}', 'err')
            return {'ok': False, 'reason': str(e)}

        first = str(procedures[0]['slot']).zfill(2)
        last = str(procedures[-1]['slot']).zfill(2)
        target = folder / f'Batch_{first}-{last}_{len(procedures)}samples.tseq'
        try:
            tmp = target.with_suffix('.tseq.tmp')
            tmp.write_bytes(data)
            tmp.replace(target)
        except OSError as e:
            return {'ok': False, 'reason': f'could not write {target.name}: {e}'}
        self.log(f'Batch {target.name}: {len(procedures)} procedures, {len(data)} B', 'ok')
        return {'ok': True, 'file': str(target), 'count': len(procedures),
                'bytes': len(data)}

    def slot_for(self, uid):
        a = (self.config.get('slot_assignments') or {}).get(uid)
        return a.get('slot') if isinstance(a, dict) else None

    def pan_upload_ids(self):
        """Upload ids currently in the pan, ordered by pan number.

        "The pan" is exactly the set of samples with a slot - that is what is
        physically in the instrument, and it is the unit the operator works in:
        one pan, one run. Derived from the assignments, not from a status, so
        dragging a card between columns does not change what is loaded.
        """
        pairs = []
        for uid, entry in (self.config.get('slot_assignments') or {}).items():
            if isinstance(entry, dict) and entry.get('slot'):
                pairs.append((str(entry['slot']), uid))
        # '01' sorts before '10'; pad so a 3-digit label cannot jump ahead.
        pairs.sort(key=lambda p: p[0].zfill(4))
        return [uid for _slot, uid in pairs]

    def export_pan_tseq(self):
        """One .tseq for everything in the pan, named after the pan span.

        The operator does not think in selections, he thinks in "what is on the
        pan right now" - and that is one TRIOS run. Requiring him to select the
        right cards first made the batch a test of the selection, not a tool.
        """
        return self.export_batch_tseq(self.pan_upload_ids())

    def prune_orphan_slots(self, live_ids):
        """Forget slot assignments whose upload is not in `live_ids`.

        Such an entry blocks a pan position forever: the slot reports as taken,
        and the card on which one could release it does not exist any more, so
        the operator sees "slot 01 is taken" for an empty position with no way
        out. Called from refresh, so it needs no user action.
        """
        assignments = self.config.get('slot_assignments') or {}
        orphans = [uid for uid in assignments if uid not in live_ids]
        if not orphans:
            return []
        for uid in orphans:
            assignments.pop(uid, None)
            (self.config.get('sample_status') or {}).pop(uid, None)
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not prune orphan slots: {e}', 'err')
        freed = ', '.join(assignments and [str(o[:8]) for o in orphans] or orphans)
        self.log(f'Freed {len(orphans)} pan slot(s) whose upload is gone: {freed}', 'ok')
        return orphans


    def assign_slot(self, uid, slot, force=False):
        """Put a sample in a pan position.

        A position can only hold one sample: assigning 01 while another upload
        holds 01 would leave two cards pointing at the same place in the
        instrument, and TRIOS would load whichever came last. So a collision is
        refused unless the caller explicitly forces it - and then the previous
        owner is released in the same write, never left behind as a phantom
        that keeps the slot looking occupied.
        """
        slot = str(slot).zfill(2) if str(slot).isdigit() else str(slot)
        # A manual placement INSIDE the reserved block is allowed, but the UI
        # gets a flag so it can tell the operator that this position is kept
        # for the lab's own measurements.
        reserved = False
        try:
            n = int(str(slot).strip())
            reserved = 0 < n <= internal_slots(self.config)
        except (TypeError, ValueError):
            pass
        owner = self.slot_owner(slot)
        if owner and owner != uid and not force:
            return {'ok': False, 'reason': 'taken', 'owner': owner,
                    'owner_sample': self.sample_of(owner)}
        if owner and owner != uid and force:
            self.config.get('slot_assignments', {}).pop(owner, None)
        self.config.setdefault('slot_assignments', {})[uid] = {
            'slot': slot, 'ts': datetime.now().isoformat(timespec='seconds')}
        # Placing a sample in the pan means it is 'assigned' — this overrides
        # any manual 'received'/'pending' status.
        self.config.setdefault('sample_status', {})[uid] = {
            'status': 'assigned', 'ts': datetime.now().isoformat(timespec='seconds')}
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not save slot: {e}', 'err')
        self.log(f'Slot {slot} → {uid[:8]}', 'ok')
        # Rename the method file the auto-download left under its old name.
        # Without this the folder keeps "<sample>.tprc" AND "<slot>_<sample>.tprc"
        # for the same sample, and TRIOS shows the method twice.
        self._rename_tprc_for_slot(uid, slot)
        return {'ok': True, 'reserved': reserved}

    def _rename_tprc_for_slot(self, uid, slot):
        """Rename the downloaded .tprc to `<slot>_<sample>.tprc` in place.

        The auto-download cannot know the slot (it stays unassigned on purpose),
        so the file arrives as `<sample>.tprc`. Assigning the slot must move it
        to the pan name instead of downloading a second copy - two files for one
        sample make TRIOS list the method twice and leave a stale one behind.
        """
        folder = Path(self.config.get('trios_import_dir', '') or '.')
        if not folder.is_dir():
            return
        row = next((r for r in self.uploads if r['upload_id'] == uid), None)
        sample = str((row or {}).get('sample') or f'exp{uid[:8]}')
        for ch in '\\/:*?"<>|':
            sample = sample.replace(ch, '_')
        target = folder / slot_filename(sample, slot, uid)
        if target.exists():
            self.file_owner[target.name] = uid
            return
        for candidate in (folder / f'{sample}.tprc',
                          folder / f'{sample}_{uid[:5]}.tprc'):
            if not candidate.exists():
                continue
            try:
                candidate.replace(target)
                self.file_owner.pop(candidate.name, None)
                self.file_owner[target.name] = uid
                self.log(f'Renamed {candidate.name} -> {target.name}', 'ok')
            except OSError as e:
                self.log(f'Could not rename {candidate.name}: {e}', 'warn')
            return

    def clear_slot(self, uid):
        if uid in self.config.get('slot_assignments', {}):
            del self.config['slot_assignments'][uid]
            try:
                save_config(self.config)
            except Exception as e:
                self.log(f'Could not clear slot: {e}', 'err')

    def slot_owner(self, slot):
        """upload_id holding this slot label, else None.

        Das Zahlenfeld auf der Karte darf einen belegten Slot nicht still
        ueberschreiben: der Handler fragt hier nach dem Besitzer und bricht mit
        dem Sample-Namen ab.
        """
        for uid, a in (self.config.get('slot_assignments') or {}).items():
            if isinstance(a, dict) and str(a.get('slot') or '') == str(slot):
                return uid
        return None

    def sample_of(self, uid):
        """Display name of a sample (for messages like 'slot taken by X')."""
        for r in self.uploads:
            if r.get('upload_id') == uid:
                return r.get('sample') or uid[:8]
        return (uid or '')[:8]

    # ── Operator-Kommentare ────────────────────────────────────

    def operator_comments(self, uid):
        """Gespeicherte Operator-Kommentare eines Samples (aelteste zuerst)."""
        entries = (self.config.get('operator_comments') or {}).get(uid) or []
        return [e for e in entries if isinstance(e, dict) and e.get('text')]

    # ── Operator identity ─────────────────────────────────────
    #
    # The acting person comes from a NOMAD sign-in, not from the app. A local
    # roster with a PIN was tried and removed: anyone could pick a name from a
    # list, so it labelled a comment without identifying anybody.
    #
    # What makes it work: the TGA form sits on NOMAD's origin, so it can read the
    # login cookie, mint a token for exactly that user and hand it to the app
    # (tga-forms/operator_login.py). The token is verified here, and from then on
    # it IS the operator: uploads and comments run as that account. See
    # operator_identity.py for the storage side.

    def current_operator(self):
        """The operator signed in through NOMAD, or None.

        The name is backed by an account and the token that proves it - not by a
        name somebody selected.
        """
        import operator_identity
        return operator_identity.name(self.config)

    def operator_signed_in(self) -> bool:
        """True when an account AND the matching token are present."""
        import operator_identity
        return operator_identity.signed_in(self.config)

    # ── Picking up a sign-in that happened while the app was running ──

    def _config_file_stamp(self):
        """Cheap change marker for the config file (no JSON parsing)."""
        try:
            return CONFIG_FILE.stat().st_mtime_ns
        except OSError:
            return None

    def pick_up_operator_login(self) -> bool:
        """Adopt a NOMAD sign-in that was written into the config file.

        DIT-282: the sign-in runs in a browser tab. The landing page POSTs the
        token to /api/operator-login, which updates this process's Backend - but
        when the app runs in a separate process (packaged EXE) or the page was
        built before the request arrived, an already open page still shows the
        gate. This method is the one place that re-reads the account and token
        from the config file and replaces the client with one bound to the new
        PAT.

        It is safe to call from a ~1 Hz timer: the file's mtime is compared
        first, so the JSON is only parsed when something actually changed.
        Returns True once an operator (with a usable client) is available.
        """
        import operator_identity

        adopted = False
        if not self.operator_signed_in():
            stamp = self._config_file_stamp()
            if stamp != self._login_file_stamp:
                self._login_file_stamp = stamp
                try:
                    fresh = load_config()
                except Exception:
                    fresh = None
                if fresh and operator_identity.signed_in(fresh):
                    # Only the two identity keys are taken over. Other config
                    # changes belong to this process and must not be clobbered
                    # by an older file snapshot.
                    self.config['operator_account'] = fresh.get('operator_account')
                    self.config['nomad_pat'] = operator_identity.pat(fresh)
                    adopted = True
                    self.log(
                        f'Operator signed in through NOMAD: '
                        f'{operator_identity.name(self.config)}', 'ok')

        if not self.operator_signed_in():
            return False

        if adopted or self.client is None:
            # A sign-in without a client would leave the board unable to talk to
            # NOMAD; build the same client the first render would have created.
            # On adoption a stale client is replaced: it is bound to the old PAT.
            self.client = NomadClient(
                self.config.get('nomad_url', ''),
                operator_identity.pat(self.config),
                verify=self.config.get('verify_ssl', False))
        return True

    def save_operator_comment(self, uid, text):
        """Operator-Kommentar speichern: lokal, Datei im Results-Ordner, dann NOMAD.

        Reihenfolge ist Absicht (DIT-199): die lokale Kopie und die Datei
        entstehen IMMER, der NOMAD-Schreibvorgang ist best effort. Ein Fehler
        dort darf den Kommentar nicht verlieren.

        Rueckgabe: (gespeichert, nomad_ok) - der Aufrufer meldet den
        NOMAD-Fehler als negative Notification, ohne die lokale Speicherung zu
        verschweigen.
        """
        text = (text or '').strip()
        if not uid or not text:
            return False, False
        ts = datetime.now().isoformat(timespec='seconds')
        store = self.config.setdefault('operator_comments', {})
        entries = store.get(uid)
        if not isinstance(entries, list):
            entries = store[uid] = []
        entries.append({'ts': ts, 'text': text, 'by': self.current_operator()})
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not save comment: {e}', 'err')
        self.log(f'Comment {uid[:8]}: {text[:40]}', 'ok')
        # 2. Spiegeldatei im Results-Ordner ({slot}_{sample}_comments.txt).
        # Der Operator sucht den Kommentar dort, wo auch die Messergebnisse
        # liegen - ein Tooltip oder der NOMAD-Entry hilft ihm am Messplatz nicht.
        try:
            row = next((r for r in self.uploads if r['upload_id'] == uid), None)
            sample = str((row or {}).get('sample') or uid[:8])
            for ch in '\\/:*?"<>|':
                sample = sample.replace(ch, '_')
            base = Path(self.config.get('trios_export_dir', '') or '.')
            base.mkdir(parents=True, exist_ok=True)
            cfile = base / f'{self.slot_for(uid) or "00"}_{sample}_comments.txt'
            with open(cfile, 'a', encoding='utf-8') as f:
                # The name goes into the file too: this copy is what sits next
                # to the measurement and what someone reads months later.
                who = self.current_operator()
                f.write(f'[{ts}]' + (f' {who}:' if who else '') + f' {text}\n')
            self.log(f'Comment file {cfile.name}', 'ok')
        except Exception as e:
            self.log(f'Could not write comment file: {e}', 'err')
        # 3. NOMAD-Entry (best effort).
        nomad_ok = self._push_operator_comment(uid, text, ts)
        return True, nomad_ok

    def _push_operator_comment(self, uid, text, ts):
        """Kommentar in den NOMAD-Entry schreiben (best effort, nie werfend).

        NOMAD 1.4.2 hat zwei Schreibwege und nur einer davon traegt unsere
        Felder: POST /entries/{id}/edit validiert jeden Pfad gegen
        EntryArchive und lehnt ``data.operator_comments`` mit 400 ab (gemessen:
        "Property ... is not defined in nomad.datamodel.datamodel.EntryArchive").
        Der Weg, der funktioniert, ist das Archive-JSON selbst: herunterladen,
        das Feld setzen, als neue Version des Mainfiles hochladen. Das ist
        genau das, was die GUI beim Bearbeiten tut.

        Rueckgabe: True, wenn der Eintrag danach den Kommentar traegt.
        """
        row = next((r for r in self.uploads if r['upload_id'] == uid), None)
        entry_id = (row or {}).get('entry_id')
        mainfile = (row or {}).get('mainfile')
        if not entry_id or not mainfile:
            self.log(f'Comment {uid[:8]}: no entry/mainfile - NOMAD not updated', 'warn')
            return False
        stamp = f'[{ts}]' + (f' {self.current_operator()}:' if self.current_operator() else '') + f' {text}'
        client = self.client
        for attr in ('append_operator_comment', 'edit_archive_json'):
            if hasattr(client, attr):
                try:
                    ok = getattr(client, attr)(uid, mainfile, {
                        'operator_comments': stamp,
                        'operator_comments_updated': ts,
                    })
                    if ok:
                        self.log(f'Comment {uid[:8]} -> NOMAD entry', 'ok')
                        return True
                except Exception as e:
                    self.log(f'Comment {uid[:8]} -> NOMAD failed: {e}', 'err')
        if row is not None:
            prev = row.get('operator_comments') or ''
            row['operator_comments'] = (prev + '\n' + stamp) if prev else stamp
        self.log(f'Comment {uid[:8]}: local only, client cannot edit the archive', 'warn')
        return False

    # ── Purge gas + flows (per sample) ─────────────────────────

    def _gas_profiles(self):
        """Gas-Profile aus den Settings (Defaults aus DEFAULT_CONFIG)."""
        prof = self.config.get('gas_profiles') or {}
        if not isinstance(prof, dict) or not prof:
            prof = dict(DEFAULT_CONFIG['gas_profiles'])
        return prof

    def default_gas(self):
        gas = str(self.config.get('gas_default') or DEFAULT_CONFIG['gas_default'])
        return gas if gas in self._gas_profiles() else DEFAULT_CONFIG['gas_default']

    def default_flows(self, gas=None):
        """Sample-/Balance-Fluss des Gas-Profils aus den Settings.

        Die Profile (gas_profiles) sind die eine Quelle: die Settings-Felder
        sample_flow / balance_flow spiegeln nur das Profil des aktuellen
        Default-Gases (save_flows in der UI schreibt beide).
        """
        gas = str(gas or self.default_gas())
        entry = self._gas_profiles().get(gas) or {}
        return {'gas': gas,
                'sample': float(entry.get('sample', 200.0)),
                'balance': float(entry.get('balance', 80.0)),
                'reserve': float(self.config.get('reserve_flow', 40.0)),
                'unit': str(self.config.get('flow_unit', 'mL/min'))}

    def gas_for(self, uid):
        """Purge-Gas eines Samples; ohne Override das Gas aus den Settings."""
        e = (self.config.get('sample_gas') or {}).get(uid)
        if isinstance(e, dict) and e.get('gas'):
            return str(e['gas'])
        return self.default_gas()

    def flows_for(self, uid):
        """{'gas','sample','balance','reserve','unit'} für ein Sample.

        Ohne Override liefert das Profil aus den Settings (Gas gas_default),
        mit Override den gespeicherten Satz.
        """
        e = (self.config.get('sample_gas') or {}).get(uid)
        if isinstance(e, dict) and e:
            base = self.default_flows(e.get('gas'))
            return {'gas': str(e.get('gas') or base['gas']),
                    'sample': float(e.get('sample', base['sample'])),
                    'balance': float(e.get('balance', base['balance'])),
                    'reserve': float(e.get('reserve', base['reserve'])),
                    'unit': str(e.get('unit') or base['unit'])}
        return self.default_flows()

    def set_gas(self, uid, gas):
        """Purge-Gas pro Sample setzen (Gaswechsel setzt die Profil-Flüsse,
        ein bereits gespeicherter Fluss bleibt sonst erhalten)."""
        if not uid or not gas:
            return
        gas = str(gas)
        if gas not in self._gas_profiles():
            self.log(f'Unknown purge gas {gas} - keeping {self.default_gas()}', 'warn')
            return
        flows = self.default_flows(gas)
        profiles = self._gas_profiles()
        prof = profiles.get(gas) or {}
        entries = self.config.setdefault('sample_gas', {})
        prev = entries.get(uid) if isinstance(entries.get(uid), dict) else {}
        # Gaswechsel: das Profil des NEUEN Gases gilt. Ein manuell geänderter
        # Fluss desselben Gases wird nicht überschrieben.
        same_gas = prev.get('gas') == gas
        entries[uid] = {
            'gas': gas,
            'sample': float(prev.get('sample', prof.get('sample', flows['sample'])))
            if same_gas else float(prof.get('sample', flows['sample'])),
            'balance': float(prev.get('balance', prof.get('balance', flows['balance'])))
            if same_gas else float(prof.get('balance', flows['balance'])),
            'reserve': float(prev.get('reserve', flows['reserve'])),
            'unit': str(prev.get('unit') or flows['unit']),
            'ts': datetime.now().isoformat(timespec='seconds'),
        }
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not save gas: {e}', 'err')
        self.log(f'Gas {gas} for {uid[:8]}', 'ok')

    def set_flows(self, uid, sample=None, balance=None, reserve=None):
        """Sample-/Balance-/Reserve-Fluss pro Sample setzen (mL/min)."""
        if not uid:
            return
        entries = self.config.setdefault('sample_gas', {})
        cur = entries.get(uid) if isinstance(entries.get(uid), dict) else {}
        base = self.flows_for(uid)
        entries[uid] = {
            'gas': str(cur.get('gas') or base['gas']),
            'sample': float(sample) if sample is not None else float(base['sample']),
            'balance': float(balance) if balance is not None else float(base['balance']),
            'reserve': float(reserve) if reserve is not None else float(base['reserve']),
            'unit': str(cur.get('unit') or base['unit']),
            'ts': datetime.now().isoformat(timespec='seconds'),
        }
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not save flows: {e}', 'err')
        e = entries[uid]
        self.log(f'Flows {e["gas"]} {e["sample"]:.1f}/{e["balance"]:.1f} {e["unit"]} '
                 f'for {uid[:8]}', 'ok')

    def set_default_flows(self, sample=None, balance=None, reserve=None):
        """Instrument-Defaults fuer neue Proben setzen (Settings -> Instrument).

        Schreibt das Profil des aktuellen Default-Gases UND das Settings-Feld
        (beide bleiben so in sync), dann save_config.
        """
        gas = self.default_gas()
        profiles = self.config.setdefault('gas_profiles',
                                          dict(DEFAULT_CONFIG['gas_profiles']))
        prof = profiles.setdefault(gas, dict(DEFAULT_CONFIG['gas_profiles'].get(gas) or {}))
        if sample is not None:
            prof['sample'] = round(float(sample), 1)
            self.config['sample_flow'] = prof['sample']
        if balance is not None:
            prof['balance'] = round(float(balance), 1)
            self.config['balance_flow'] = prof['balance']
        if reserve is not None:
            self.config['reserve_flow'] = round(float(reserve), 1)
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not save flows: {e}', 'err')
        f = self.default_flows()
        self.log(f'Default flows {f["gas"]} {f["sample"]:.1f}/{f["balance"]:.1f} '
                 f'reserve {f["reserve"]:.1f} {f["unit"]}', 'ok')

    def gas_log_line(self, uid):
        """Log-Zeile für einen geloggten Vorgang ('' ohne Gas-Satz).

        Die .tprc-Datei selbst wird hier NICHT angefasst - TRIOS misst weiter
        mit dem Labor-Default.
        """
        if uid not in (self.config.get('sample_gas') or {}):
            return ''
        f = self.flows_for(uid)
        return (f'Gas {f["gas"]} {f["sample"]:.1f}/{f["balance"]:.1f} {f["unit"]} '
                f'- gas recorded in the entry, TRIOS method keeps the lab default')

    # ── Data loading ────────────────────────────────────────────

    def _enrich_upload(self, up):
        uid = up.get('upload_id', up.get('id', ''))
        if not uid:
            return None
        name = up.get('upload_name') or f'Upload {uid[:8]}'
        created = (up.get('upload_create_time', '') or '')[:16]
        entries = []
        try:
            entries = self.client.list_upload_entries(uid) or []
        except NomadApiError as e:
            self.log(f'  entries {uid[:8]}: {e}', 'warn')
        tga = []
        entry_ids = []
        entry_names = []
        for e in entries:
            md = e.get('entry_metadata') or {} if isinstance(e, dict) else {}
            if 'TgaMeasurement' in str(md.get('entry_type', '')):
                tga.append(md)
                eid = e.get('entry_id') if isinstance(e, dict) else None
                if eid:
                    entry_ids.append(str(eid))
                ename = e.get('entry_name') if isinstance(e, dict) else None
                if ename:
                    entry_names.append(str(ename))
        if not tga:
            return None
        files = []
        try:
            files = self.client.list_raw_files(uid) or []
        except NomadApiError as e:
            self.log(f'  rawdir {uid[:8]}: {e}', 'warn')
        fnames = []
        for f in files:
            if isinstance(f, dict):
                fnames.append(f.get('path', f.get('name', '')))
            else:
                fnames.append(str(f))
        has_tprc = any(str(f).lower().endswith('.tprc') for f in fnames)
        has_tri = any(str(f).lower().endswith(('.tri', '.xlsx')) for f in fnames)
        # NOMAD stores each entry's mainfile as '*.archive.json' in the upload
        # — that is NOT a TRIOS result. Counting it made every fresh upload
        # (entry + generated .tprc) show 'measured' immediately, before any
        # measurement existed (same .archive.json bug as the server plugin).
        has_json = any(str(f).lower().endswith('.json')
                       and not str(f).lower().endswith('.archive.json')
                       for f in fnames)
        md0 = tga[0] if tga else {}
        ed = md0.get('data') or {}
        # Display name: prefer the ELN sample_name; fall back to the
        # .tprc filename stem (Sample.tprc -> Sample), the entry name,
        # or the entry id. NEVER "Upload {random-id}" as the title —
        # that made the board unusable when users left the sample
        # field empty.
        sample_name = str((ed.get('sample') or {}).get('sample_name', '')).strip()
        if not sample_name:
            # Prefer the tprc_filename the ELN wrote (may or may not
            # carry a .tprc extension), then the raw .tprc stem, then
            # the entry name stem, then the entry id.
            tprc_file = str(ed.get('tprc_filename') or '').strip()
            if tprc_file:
                sample_name = Path(tprc_file).stem
            else:
                raw_stem = next((Path(str(f)).stem for f in fnames
                                 if str(f).lower().endswith('.tprc')), '')
                entry_stem = Path(str(entry_names[0] if entry_names else '')).stem
                sample_name = (raw_stem or entry_stem
                               or str(entry_ids[0] or uid))[:60]
        row = {
            'upload_id': uid,
            'name': name,
            'sample': sample_name[:60],
            'entry_type': str(md0.get('entry_type') or 'TgaMeasurement'),
            'procedure': procedure_label(ed),
            'author': author_name(md0, up, self.author_cache),
            'segments': ed.get('temperature_segments') or [],
            'entry_id': entry_ids[0] if entry_ids else None,
            # Mainfile of the first TGA entry (the archive JSON). The operator
            # comment is written by re-uploading this file with the field set
            # (see nomad_client.edit_archive_json); /entries/{id}/edit rejects
            # our own quantities.
            'mainfile': next((str(n) for n in entry_names
                              if str(n).endswith('.archive.json')), None),
            'has_tprc': has_tprc,
            'has_tri': has_tri,
            'has_json': has_json,
            'has_result': has_tri or has_json,
            'entries': len(tga),
            'created': created,
            # The request arrival itself - the ONE time display sorting uses.
            # Without it the enriched rows only had the formatted 'created'
            # string and the date sort fell back to the upload id (DIT-287).
            'upload_create_time': str(up.get('upload_create_time') or ''),
            'files': fnames,
            # Antragsteller-Kommentar aus dem Entry (read-only im Detail-Panel).
            'comments': str(ed.get('comments') or ''),
            # The two flags the form sets and the operator has to act on: a
            # metallic sample needs the alumina crucible (possibly ordered), a
            # mass-spectrometer run needs the coupling prepared by hand. Both
            # were only in the request mail and the entry text before, i.e.
            # nowhere the operator actually looks while working.
            'metallic': bool(ed.get('metallic')),
            'ms_coupling': bool(ed.get('ms_coupling')),
            # DIT-297: the pan type the request asks for. Platinum HT is the
            # lab's standard pan; the form writes Alumina for metallic samples.
            # Carried in the row so export_batch_tseq can put it in the record.
            'crucible_type': str(ed.get('crucible_type') or 'Platinum HT'),
            'operator_name': self.current_operator() or '',
        }
        if (has_tri or has_json) and self.manual_status(uid) is None \
                and self.config.get('auto_mark_measured', True):
            self.config.setdefault('sample_status', {})[uid] = {
                'status': 'measured',
                'ts': datetime.now().isoformat(timespec='seconds')}
        for f in fnames:
            if str(f).lower().endswith('.tprc'):
                self.file_owner[str(f)] = uid
        return row
    def refresh(self):
        """Fetch all TGA uploads and enrich them. Returns list of dicts."""
        if not self.client:
            self.log('Not connected — set NOMAD URL + PAT first', 'err')
            return []
        self.refreshing = True
        try:
            uploads = self.client.list_uploads(per_page=100)
            # Enrich uploads IN PARALLEL: each upload needs 2 HTTP calls
            # (entries + rawdir); sequential = 2*N roundtrips and the main
            # reason the app felt slow to start (~3s for 17 -> ~0.5s).
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(self._enrich_upload, uploads))
            rows = [r for r in results if r]
            # self.uploads is the display order: newest request first unless the
            # operator chose oldest. Keeping it sorted here also makes the raw
            # backend state (not just the widgets) follow one rule.
            self.uploads = self._sort_rows(rows)
            # Drop slot assignments whose upload no longer exists. They are left
            # behind by deleted uploads, failed test runs or a different server,
            # and they are invisible: there is no card to release the slot on, so
            # the pan reports "slot 01 is taken" for a position that is empty and
            # nobody can clear it from the UI. Pruning here keeps the pan honest
            # without the operator having to know the app's config file.
            self.prune_orphan_slots({r['upload_id'] for r in rows})
            self.refreshing = False
            self.log(f'Refresh: {len(rows)} TGA upload(s)', 'ok')
            return self.uploads
        except NomadApiError as e:
            self.refreshing = False
            self.log(f'Refresh failed: {e}', 'err')
            return []
        except Exception as e:
            self.refreshing = False
            self.log(f'Refresh error: {e}', 'err')
            return []

    # ── Downloads / uploads ────────────────────────────────────

    def tprc_files_in_folder(self, uid):
        """Names of this upload's .tprc files already in the TPRC folder.

        download_tprc() returns only what it wrote, so for a file that
        auto-download had already placed it returns nothing - the detail
        panel uses this to say where the file is instead.
        """
        folder = Path(self.config.get('trios_import_dir', '') or '.')
        return sorted(name for name, owner in self.file_owner.items()
                      if owner == uid and name.lower().endswith('.tprc')
                      and (folder / name).exists())

    def save_raw_copy(self, uid, fname, folder=None):
        """Fetch one raw file of an upload into a folder; returns its path.

        For the detail panel's download button on non-.tprc files (results).
        Default folder is the user's Downloads - never the Results folder,
        which the watcher would upload again. An existing file is kept: the
        copy gets " (1)", " (2)", ... like a browser download.
        """
        folder = Path(folder or (Path.home() / 'Downloads'))
        folder.mkdir(parents=True, exist_ok=True)
        name = Path(fname).name
        dest = folder / name
        n = 1
        while dest.exists():
            dest = folder / f'{Path(name).stem} ({n}){Path(name).suffix}'
            n += 1
        data = self.client.download_raw_bytes(uid, fname)
        tmp = folder / f'.tmp_{dest.name}'
        try:
            tmp.write_bytes(bytes(data))
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        self.log(f'Saved {name} to {dest}', 'ok')
        return str(dest)

    def download_tprc(self, uid, import_dir=None):
        """Download all .tprc of one upload; returns list of saved paths.

        If the upload already has a slot assignment, the file is saved as
        ``{Sample}_{Slot}.tprc`` (the slot_filename convention) instead of
        the raw upload name — so TRIOS exports (named after the method file)
        keep the slot in their stem and the watcher can map them back.

        WP-ROBUST: the intent is written to the work queue FIRST and removed
        only after the file is on disk. A failed download therefore stays
        queued and is retried on the next watcher tick instead of vanishing.
        """
        e = queue_enqueue(self.config, 'download_tprc', uid,
                          extra=f'plain:{Path(import_dir).name if import_dir else ""}',
                          mode='plain', import_dir=str(import_dir or ''))
        kind, val = self._run_entry(e)
        if kind != 'done':
            raise RuntimeError(str(val))
        return val or []

    def _job_download(self, e):
        """Queue job: fetch the .tprc files of one upload into the TPRC folder.

        Writes to ``.tmp_<name>`` and renames only after a complete download, so
        a dropped connection never leaves a half .tprc for TRIOS to pick up.
        """
        uid = e['uid']
        mode = e.get('mode', 'plain')
        folder = Path(e.get('import_dir') or self.config.get('trios_import_dir', '') or '.')
        folder.mkdir(parents=True, exist_ok=True)
        row = next((r for r in self.uploads if r.get('upload_id') == uid), None)
        gas_line = self.gas_log_line(uid)
        if gas_line and mode == 'plain':
            self.log(gas_line, 'info')
        files = self.client.list_raw_files(uid) or []   # raises -> attempt counts
        # Die Purge-Fluesse sind die Einstellung des Labors und stehen an genau
        # einer Stelle: den Settings dieser App. Das Archiv im Antrag traegt sie
        # nicht mehr, und der Server schreibt sie nicht in die .tprc - also
        # setzt sie die App hier ein, auf dem Weg in den TRIOS-Ordner. Fuer den
        # Einzel-Download und fuer den Batch (der denselben Weg nimmt) gilt
        # damit dieselbe Zahl.
        flow_row = row or {'upload_id': uid}
        _flows = self.flows_for(uid)
        saved = []
        for f in files:
            fname = f.get('path', f.get('name', '')) if isinstance(f, dict) else str(f)
            if not str(fname).lower().endswith('.tprc'):
                continue
            size = int((f.get('size') or 0) if isinstance(f, dict) else 0)
            if mode == 'auto':
                dest_name = (self._auto_tprc_name(row or {'upload_id': uid}, uid, folder, size)
                             if row else Path(fname).name)
            else:
                slot = self.slot_for(uid)
                dest_name = (slot_filename(row.get('sample', ''), slot, uid)
                             if (slot and row) else Path(fname).name)
            dest = folder / dest_name
            if dest.exists() and size <= 0:
                # Already there (restart after a successful download).
                self.file_owner[dest.name] = uid
                continue
            if dest.exists() and _already_stamped(dest, _flows):
                # The local copy is the server file PLUS the flow pair, so its
                # size legitimately differs from the server's. Presence is the
                # signal here, not equality - otherwise every refresh would
                # download and rewrite the file again.
                self.file_owner[dest.name] = uid
                continue
            if dest.exists() and (size <= 0 or dest.stat().st_size == size):
                self.file_owner[dest.name] = uid
                continue
            tmp = folder / f'.tmp_{dest_name}'
            try:
                self.client.download_raw(uid, fname, str(tmp))
                got = tmp.stat().st_size
                if got <= 0:
                    raise RuntimeError(f'empty download {dest_name}')
                _stamp_flows(tmp, _flows)
                got = tmp.stat().st_size
                os.replace(tmp, folder / dest_name)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            self.file_owner[dest.name] = uid
            if mode == 'auto':
                self.log(f'auto-downloaded {dest.name}', 'ok')
            else:
                self.log(f'Downloaded {Path(fname).name} ({got} B)', 'ok')
            saved.append(str(folder / dest_name))
        return saved

    def _auto_tprc_name(self, row, uid, folder, size=0):
        """Dateiname fuer den Auto-Download (Slot-Konvention wie slot_filename).

        Ohne Slot: `<sample>.tprc`. Liegt unter dem Namen schon eine andere
        Datei (anderer Inhalt), kommt die kurze Sample-ID dazu, damit zwei
        gleichnamige Proben sich nicht gegenseitig ueberschreiben.
        """
        sample = str(row.get('sample') or f'exp{uid[:8]}')
        for ch in '\\/:*?"<>|':
            sample = sample.replace(ch, '_')
        slot = self.slot_for(uid)
        if slot:
            return slot_filename(sample, slot, uid)
        name = f'{sample}.tprc'
        dest = Path(folder) / name
        if dest.exists() and size > 0 and dest.stat().st_size != size:
            name = f'{sample}_{uid[:5]}.tprc'
        return name

    def save_slot_files(self, assignments, import_dir=None):
        """Download each .tprc as {Sample}_{Slot}.tprc (filename stage).

        assignments: list of {'upload_id', 'sample'} — slots are assigned HERE
        (atomically with the file work), not by the caller, so a concurrent
        watcher tick cannot hand out the same slot twice.

        WP-ROBUST: every assignment is a queued 'assign_slot' entry, written
        before the download. The chosen slot is stored IN the entry, so a retry
        after a crash uses the same number instead of handing out a new one.
        """
        import_dir = Path(import_dir or self.config.get('trios_import_dir', ''))
        import_dir.mkdir(parents=True, exist_ok=True)
        # Hand out the slots in registration order, whatever order the caller
        # passed: the lowest free slot goes to the request that arrived first.
        times = {r['upload_id']: str(r.get('upload_create_time') or '')
                 for r in self.uploads}
        assignments = sorted(assignments,
                             key=lambda a: (times.get(a.get('upload_id'), ''),
                                            str(a.get('upload_id') or '')))
        ok, failed = [], []
        for a in assignments:
            uid = a.get('upload_id') or '?'
            try:
                e = queue_enqueue(self.config, 'assign_slot', uid, sample=a.get('sample') or '',
                                  import_dir=str(import_dir))
                kind, val = self._run_entry(e)
                if kind == 'done' and isinstance(val, dict):
                    ok.append(val.get('dest') or '')
                else:
                    failed.append(str(val))
            except Exception as e:
                self.log(f'Slot assignment failed ({uid}): {e}', 'err')
                failed.append(str(e))
        return ok, failed

    def used_slots(self):
        """Slot labels currently taken (from the persisted assignments)."""
        out = set()
        for _uid, a in (self.config.get('slot_assignments') or {}).items():
            if isinstance(a, dict) and a.get('slot'):
                out.add(str(a['slot']))
        return out

    def next_free_slot(self, qid=None):
        """Lowest free slot label after the reserved internal block, else None.

        The first `internal_slots` positions are kept for the lab's own
        measurements, so automatic numbering starts at X+1 (with X=5 the first
        sample lands on 06). Slots held by other PENDING 'assign_slot' entries
        count as taken too - otherwise two queued assignments that wait for the
        same tick would both be written as ..._06.tprc (WP-ROBUST).
        """
        used = self.used_slots()
        for other in queue_entries(self.config):
            if (isinstance(other, dict) and other.get('id') != qid
                    and other.get('action') == 'assign_slot' and other.get('slot')
                    and other.get('state', 'pending') == 'pending'):
                used.add(str(other['slot']))
        pans = num_pans(self.config)
        for n in range(internal_slots(self.config) + 1, pans + 1):
            if f'{n:02d}' not in used:
                return f'{n:02d}'
        return None

    def _job_assign(self, e):
        """Queue job: give a sample its slot and write {Sample}_{Slot}.tprc."""
        uid = e['uid']
        folder = Path(e.get('import_dir') or self.config.get('trios_import_dir', ''))
        folder.mkdir(parents=True, exist_ok=True)
        row = next((r for r in self.uploads if r.get('upload_id') == uid), None)
        sample = str(e.get('sample') or (row or {}).get('sample') or '')
        slot = e.get('slot')
        if not slot:
            # Take the number only once the .tprc is known to exist, and store
            # it in the entry before the download so a retry keeps the number.
            files = self.client.list_raw_files(uid) or []
            rel = next((str(f.get('path', f.get('name', ''))) for f in files
                        if str(f.get('path', f.get('name', ''))).lower().endswith('.tprc')),
                       None)
            if not rel:
                raise RuntimeError('no .tprc in this upload')
            slot = self.next_free_slot(e.get('id'))
            if not slot:
                raise RuntimeError('no free slot left')
            e['slot'] = slot
            e['sample'] = sample
            save_config(self.config)
        else:
            files = self.client.list_raw_files(uid) or []
            rel = next((str(f.get('path', f.get('name', ''))) for f in files
                        if str(f.get('path', f.get('name', ''))).lower().endswith('.tprc')),
                       None)
            if not rel:
                raise RuntimeError('no .tprc in this upload')
        new_name = slot_filename(sample, slot, uid)
        dest = folder / new_name
        gas_line = self.gas_log_line(uid)
        if gas_line:
            self.log(gas_line, 'info')
        if dest.exists() and self.slot_for(uid) == slot:
            # Already written in an earlier run, only the assignment was lost.
            self.file_owner[dest.name] = uid
            return {'slot': slot, 'dest': str(dest)}
        tmp = folder / f'.tmp_{Path(rel).name}'
        try:
            self.client.download_raw(uid, rel, str(tmp))
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        self.file_owner[dest.name] = uid
        if self.slot_for(uid) != slot:
            self.assign_slot(uid, slot)
        self.log(f'Slot {slot}: {new_name} ready', 'ok')
        return {'slot': slot, 'dest': str(dest)}

    def auto_download_tprcs(self, import_dir=None):
        """Load the .tprc of every waiting sample into the TPRC folder.

        DIT-207: `auto_download` war bisher tote Konfiguration. Die Datei landet
        im TPRC-Ordner, damit TRIOS sie als Methode findet - der Slot bleibt
        UNVERGEBEN, weil die Tiegel-Nummer eine bewusste Handlung des Operators
        ist (bewusst KEIN auto_assign_slots). Der Name folgt der Konvention
        `sample` bzw. `slot_filename`, letzteres sobald ein Slot vergeben ist.

        Idempotent: eine vorhandene Datei mit gleichem Namen und gleicher
        Groesse wird nicht erneut geladen, die Log-Zeile erscheint einmal pro
        Datei. Rueckgabe: Anzahl der wirklich geladenen Dateien.

        WP-ROBUST: jeder Download ist ein Queue-Eintrag und wird auf einem
        spaeteren Tick erneut versucht, wenn NOMAD gerade nicht antwortet.
        """
        if not self.config.get('auto_download', True) or not self.client:
            return 0
        targets = [r for r in (self.uploads or [])
                   if not r.get('has_result')
                   and self.display_status(r['upload_id'], r.get('has_result'))
                   in ('pending', 'received')]
        if not targets:
            return 0
        folder = Path(import_dir or self.config.get('trios_import_dir', '') or '.')
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            self.log(f'Auto-download: TPRC folder unusable: {e}', 'err')
            return 0
        saved = 0
        for row in targets:
            uid = row['upload_id']
            if not row.get('has_tprc'):
                continue
            e = queue_enqueue(self.config, 'download_tprc', uid, extra='auto',
                              mode='auto', import_dir=str(folder))
            if e.get('state', 'pending') != 'pending':
                continue        # gave up earlier - the card carries the marker
            kind, val = self._run_entry(e)
            if kind == 'done' and isinstance(val, list):
                saved += len(val)
        return saved

    def _enqueue_upload(self, uid, filepath, fname, target):
        """Persist an upload intent (+ the trigger that must follow it).

        The trigger entry is written together with the upload and declares
        ``after`` -> the upload entry, so a restart in the middle of an upload
        notices the file is already in the upload and only triggers processing.
        """
        e = queue_enqueue(self.config, 'upload_result', uid, extra=target,
                          src=str(filepath), fname=fname, target=target)
        queue_enqueue(self.config, 'trigger_process', uid, extra='upload',
                      after=e['id'])
        return e

    def _job_upload(self, e):
        """Queue job: PUT one result file, then remember it was uploaded.

        Idempotent on both levels: the persistent uploaded_results log and the
        raw directory of the upload itself. Re-running a succeeded upload never
        puts a second copy into NOMAD.
        """
        uid = e['uid']
        fname = e.get('fname') or Path(e.get('src') or '').name
        target = e.get('target') or fname
        if self._already_uploaded(fname, target):
            return {'uploaded': False, 'target': target, 'reason': 'already uploaded'}
        src = Path(e.get('src') or '')
        if not src.is_file():
            raise RuntimeError(f'result file is gone: {src.name}')
        if target in self._raw_names(uid):
            # The PUT landed before the app died - do not send it twice.
            if not self._already_uploaded(fname, target):
                self._mark_uploaded(fname, target)
            self.log(f'{target} already in {uid[:8]} - only triggering processing', 'ok')
            return {'uploaded': False, 'target': target, 'reason': 'already in upload'}
        self.client.upload_raw(uid, target, str(src))
        self._mark_uploaded(fname, target)
        self.log(f'Uploaded {target} → {uid[:8]}', 'ok')
        if self.manual_status(uid) is None and self.config.get('auto_mark_measured', True):
            self.set_status(uid, 'measured')
        return {'uploaded': True, 'target': target}

    def upload_result(self, uid, filepath, versioned_name=None, trigger=True):
        """Upload a .tri/.xlsx/.json result into an upload + trigger processing.

        versioned_name: optional alternate filename (e.g. a TRIOS JSON gets a
        unique name so re-measurements don't overwrite earlier results).
        trigger: fire the async reprocess now (single-file callers). The
        watcher passes False and triggers ONCE per upload after its tick, so
        .json + .tri of one sample do not start two racing workflows.

        WP-ROBUST: the upload (and, if trigger is set, the process trigger) is
        queued before it is attempted; a failure raises AND stays queued.
        """
        fname = Path(filepath).name
        target = versioned_name or fname
        e = self._enqueue_upload(uid, filepath, fname, target)
        kind, val = self._run_entry(e)
        if kind != 'done':
            if trigger:
                self._trigger_process_async(uid, after_key=target)
            raise RuntimeError(str(val))
        if trigger:
            self._trigger_process_async(uid, after_key=target)

    def _trigger_process_async(self, uid, after_key=None):
        """Trigger (re-)processing in a background thread, but only once the
        upload is idle.

        NOMAD rejects a process trigger while another workflow still runs
        (the raw-file PUT itself starts one → 'Upload is currently being
        processed by another workflow'), which silently swallowed result
        processing in the watcher flow. Waiting here must NOT block the UI
        thread (watcher_tick runs on a ui.timer), hence the daemon thread.

        WP-ROBUST: the trigger is a queued entry, not just a thread. If the app
        dies before or during the trigger, the next start finds it and fires it.
        """
        if not uid or not self.client:
            return
        qid = queue_id('trigger_process', uid, 'upload')
        e = queue_entry(self.config, qid)
        if e is None:
            e = queue_enqueue(self.config, 'trigger_process', uid, extra='upload',
                              after=queue_id('upload_result', uid, after_key))
        elif e.get('state', 'pending') != 'pending':
            return
        else:
            # An older trigger entry may point at an upload that already
            # finished (or was dropped). Re-point it at THIS upload instead of
            # returning early, otherwise one stale entry silently blocks every
            # later result for the same sample.
            prev = e.get('after')
            if prev and queue_entry(self.config, prev) is None:
                e['after'] = queue_id('upload_result', uid, after_key)
                try:
                    save_config(self.config)
                except Exception:
                    pass
        after = e.get('after')
        if after and queue_entry(self.config, after) is not None:
            return          # the upload it belongs to has not landed yet
        with self._trigger_lock:
            t = self._trigger_threads.get(uid)
            if t is not None and t.is_alive():
                return
            t = threading.Thread(target=self._trigger_worker, args=(uid,), daemon=True)
            self._trigger_threads[uid] = t
            t.start()

    def _trigger_worker(self, uid):
        """Thread body: fire the queued trigger once, count a failure."""
        try:
            e = queue_entry(self.config, queue_id('trigger_process', uid, 'upload'))
            if e is not None:
                self._run_entry(e)
        finally:
            with self._trigger_lock:
                self._trigger_threads.pop(uid, None)

    def _job_trigger(self, e):
        """Queue job: wait for idle, then POST the process action."""
        uid = e['uid']
        if self.trigger_grace:
            # Give the PUT-triggered workflow time to register (it is queued
            # asynchronously; an immediate idle check would see the stale
            # SUCCESS and fire into the PUT workflow).
            time.sleep(self.trigger_grace)
        if not self.client.wait_until_idle(uid, timeout=self.trigger_idle_timeout):
            raise RuntimeError(f'Processing wait timeout for {uid[:8]}')
        for attempt in range(max(1, self.trigger_attempts)):
            try:
                self.client.trigger_process(uid)
            except NomadApiError as ex:
                busy = 'currently being processed' in str(ex).lower()
                if not busy or attempt + 1 >= self.trigger_attempts:
                    raise
                self.log(f'Processing busy, retry {attempt + 1}/{self.trigger_attempts}', 'warn')
                if self.trigger_retry_delay:
                    time.sleep(self.trigger_retry_delay)
                continue
            self.log('Processing triggered', 'ok')
            return True
        raise RuntimeError('Process trigger failed')

    def _map_result_to_upload(self, fname, export_dir):
        """Map a result file (.json/.tri) to an upload_id.

        Priority:
          1. exact filename -> owner (file_owner maps downloaded .tprc names)
          2. stem + '.tprc' -> owner (e.g. 'Probe A_03.json' -> 'Probe A_03.tprc')
          3. For JSON: sample name inside the file against upload samples
        Returns upload_id or None.
        """
        stem = Path(fname).stem
        uid = self.file_owner.get(fname) or self.file_owner.get(f'{stem}.tprc')
        if uid:
            return uid
        if str(fname).lower().endswith('.json'):
            # Sample-name fallback: read Sample.Name from the JSON header
            try:
                d = _json_head(export_dir / fname)
                if not isinstance(d.get('Sample'), dict):
                    with open(export_dir / fname, encoding='utf-8-sig') as f:
                        d = json.load(f)
                sname = ((d.get('Sample') or {}).get('Name') or '').strip()
                if sname:
                    # Registration order, not display order: a sample-name
                    # match must not depend on the board's newest/oldest sort.
                    for r in by_registration(self.uploads):
                        if r.get('sample') and sname.lower() in str(r['sample']).lower():
                            return r['upload_id']
            except Exception:
                pass
        return None

    def _json_versioned_name(self, fname, export_dir):
        """Version a TRIOS JSON upload name with its StartTime (if available),
        so re-measurements of the same sample don't overwrite each other.
        Falls back to the plain filename."""
        try:
            # Header first: parsing the whole file costs seconds on a large
            # result and this runs every watcher tick.
            d = _json_head(export_dir / fname)
            if 'StartTime' not in d:
                with open(export_dir / fname, encoding='utf-8-sig') as f:
                    d = json.load(f)
            start = (d.get('StartTime') or '').replace(':', '').replace('T', '_')
            start = start[:15]
            if start:
                base = Path(fname).stem
                return f'{base}_{start}.json'
        except Exception:
            pass
        return fname

    def _already_uploaded(self, fname, target_name=None):
        """Check the persistent uploaded_results log (by export filename OR
        by the versioned target name it was uploaded as).

        A ':nomatch' entry means the file had no matching upload on a previous
        tick (e.g. the app had not refreshed yet) — that is NOT 'uploaded',
        so it is retried on later ticks.
        """
        log = self.config.get('uploaded_results') or {}
        entry = log.get(fname)
        if entry:
            if isinstance(entry, dict) and str(entry.get('target', '')).endswith(':nomatch'):
                return False  # retry later
            return True
        if target_name:
            for v in log.values():
                if isinstance(v, dict) and v.get('target') == target_name:
                    return True
        return False

    def _mark_uploaded(self, fname, target_name):
        """Persist that an export file was uploaded (survives restart)."""
        self.config.setdefault('uploaded_results', {})[fname] = {
            'target': target_name,
            'ts': datetime.now().isoformat(timespec='seconds'),
        }
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not save upload log: {e}', 'err')

    def watcher_tick(self):
        """One watcher pass: scan export dir for .json/.tri/.xlsx results and
        upload files that have NOT been uploaded yet.

        Restart-safe: the app may be started AFTER TRIOS already exported the
        result files (operator starts the EXE when the measurement is done).
        Two guards prevent duplicate uploads:
          - ``uploaded_results`` (persistent config log) records every file
            the watcher uploaded, keyed by export filename AND by the
            versioned target name.
          - A file already present in the target upload (checked against the
            upload's raw files) is skipped even if the log was cleared.

        WP-ROBUST: the tick ends with process_queue(), so every action that
        failed on an earlier pass (or before a restart) is retried here.
        """
        # A new tick may give every pending entry one new attempt (the marker
        # 'attempted in this tick' is per-tick state, not persisted).
        self._queue_tick = datetime.now().isoformat(timespec='seconds')
        # DIT-207: zuerst die .tprc der wartenden Proben in den TPRC-Ordner
        # legen (Slot bleibt frei) - auch wenn der Results-Ordner noch fehlt.
        try:
            self.auto_download_tprcs()
        except Exception as e:
            self.log(f'Auto-download error: {e}', 'err')
        export_dir = Path(self.config.get('trios_export_dir', ''))
        if not export_dir.exists():
            # Explicit False: the caller uses the value to decide whether the board
            # needs a redraw. A bare `return` gave None, which read as "same as
            # before" only by accident.
            return False
        current = set(f.name for f in export_dir.glob('*.tri')) | \
                  set(f.name for f in export_dir.glob('*.xlsx')) | \
                  set(f.name for f in export_dir.glob('*.json'))
        self.last_scan = datetime.now().strftime('%H:%M:%S')
        queued = set()          # uploads queued in this tick (trigger once each)

        for fname in sorted(current):
            fpath = export_dir / fname
            # Version JSON names so re-measurements don't overwrite
            vname = self._json_versioned_name(fname, export_dir) \
                if str(fname).lower().endswith('.json') else fname
            # Skip files already uploaded (persistent log survives restart)
            if self._already_uploaded(fname, vname):
                continue
            if not self.config.get('auto_upload', True):
                # remember we saw it so we don't warn every tick, but still
                # allow it to be picked up if auto_upload is enabled later
                continue
            uid = self._map_result_to_upload(fname, export_dir)
            if not uid:
                # Warn once per run (not every tick) — but keep retrying the
                # mapping on later ticks (the upload may appear after refresh).
                if not hasattr(self, '_nomatch_warned') or fname not in self._nomatch_warned:
                    self.log(f'  No matching upload for {fname} — use Upload manually', 'warn')
                    if not hasattr(self, '_nomatch_warned'):
                        self._nomatch_warned = set()
                    self._nomatch_warned.add(fname)
                continue
            # Skip if the versioned target name is already in the target upload
            try:
                if vname in self._raw_names(uid):
                    self._mark_uploaded(fname, vname)
                    continue
            except Exception:
                pass
            qid = queue_id('upload_result', uid, vname)
            known = queue_entry(self.config, qid)
            if known is not None and known.get('state') == 'failed':
                # Already gave up on this one - the card carries the marker,
                # do not restart the whole budget on every tick.
                continue
            if known is None:
                self.log(f'New result file: {fname}', 'ok')
                self._enqueue_upload(uid, fpath, fname, vname)
            queued.add(uid)
        # One reprocess per affected upload AFTER all files of this tick were
        # uploaded — per-file triggers raced each other (two workflows on the
        # same upload → NOMAD 'currently being processed' failure).
        for uid in queued:
            self._trigger_process_async(uid)
        # Retry everything that is still waiting (this tick's failures included).
        try:
            done, retrying, failed = self.process_queue()
            if done or retrying or failed:
                self.log(f'Queue: {done} done, {retrying} waiting, {failed} gave up', 'info')
        except Exception as e:
            self.log(f'Queue retry error: {e}', 'err')
        # Did this pass change anything the board shows? The caller uses this to
        # decide whether a full redraw is needed - rebuilding every card on every
        # idle tick was what stalled the event loop for seconds.
        changed = bool(queued) or (current != self._seen_files)
        self._seen_files = current
        return changed

