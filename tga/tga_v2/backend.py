"""Backend logic for the TGA operator app — pure Python, no UI imports.

Contains: config, sample status, entry metadata helpers, slot assignment
(filename stage), and the TRIOS export folder watcher.
All state lives in a single Backend instance owned by the UI.
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from nomad_client import NomadApiError

# ─── Config ────────────────────────────────────────────────────

import os as _os

# The config lives in the user's home by default. TGA_CONFIG_DIR overrides it:
# tests use it to stay hermetic, and an installation can point several app
# instances at separate rosters (e.g. a demo next to the real instrument).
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
    'measured_last_n': 25,         # wie viele gemessene Einträge die Measured-Spalte zeigt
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


def save_config(cfg):
    try:
        with open(CONFIG_FILE, 'w') as f:
            json.dump(cfg, f, indent=2)
    except Exception as e:
        raise RuntimeError(f'Could not save config: {e}')


# ─── Entry metadata helpers ────────────────────────────────────

def procedure_label(ed):
    """procedure_name, else derived description from segments, else empty."""
    name = ed.get('procedure_name')
    if name:
        return str(name)[:60]
    segs = ed.get('temperature_segments') or []
    if segs:
        kinds = ', '.join(str(s.get('segment_type', '?')) for s in segs if isinstance(s, dict))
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

def _hash_pin(pin) -> str:
    """PIN as a sha256 hex digest.

    A local PIN on a shared lab PC is an audit convenience, not a secret worth a
    slow KDF: four digits have no entropy to protect. Hashing keeps the plain
    value out of the config file that the operator can read anyway.
    """
    import hashlib
    return hashlib.sha256(str(pin or '').encode('utf-8')).hexdigest()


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


# Slots 01-05 are the positions the lab keeps for external analyses. The
# numbering continues beyond that (nothing is silently left out), but a sample
# above 05 is one of the lab's own.
EXTERNAL_SLOTS = 5


def by_registration(rows):
    """Sort samples by the date their request arrived, oldest first.

    The crucible number follows the registration order (the first request gets
    slot 01), so the order must come from the upload's creation time - not from
    the order in which cards happened to be selected or dropped.
    """
    return sorted(rows or [],
                  key=lambda r: (str(r.get('upload_create_time') or ''),
                                 str(r.get('upload_id') or '')))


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
        self.on_log = None           # callback(ts, tag, msg) — set by UI

    # ── Logging ────────────────────────────────────────────────

    def log(self, msg, tag='info'):
        entry = (datetime.now().strftime('%H:%M:%S'), tag, msg)
        self.log_lines.append(entry)
        if len(self.log_lines) > 500:
            self.log_lines = self.log_lines[-500:]
        if self.on_log:
            self.on_log(*entry)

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
            procedures.append({
                'sample_name': r.get('sample') or f'exp{uid[:8]}',
                'procedure_name': r.get('procedure') or '',
                'gas_atmosphere': self.config.get('sample_gas', {}).get(uid)
                                  or self.config.get('gas_atmosphere') or 'Nitrogen',
                'slot': self.slot_for(uid),
                'segments': r.get('segments') or [],
            })

        import sys as _sys
        plugin_dir = Path(__file__).resolve().parents[2] / 'nomad' / 'plugins'
        if not plugin_dir.is_dir():
            return {'ok': False, 'reason': f'plugin folder not found: {plugin_dir}'}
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

    def assign_slot(self, uid, slot):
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
    # The measurement PC runs under one shared TUM account, so every upload,
    # status change and comment belongs to that account. NOMAD cannot resolve a
    # name here (its Keycloak points at a foreign realm - see DIT-208), so the
    # acting person is recorded by the app itself: a local roster, a PIN, and
    # the name in every artefact that leaves the app. It is an audit trail, not
    # an authentication of the TUM identity - say so in the UI.

    def operator_roster(self):
        """Known operators: [{'name', 'pin', 'active'}] (PIN stored as sha256)."""
        roster = self.config.get('operators') or []
        return [o for o in roster if isinstance(o, dict) and o.get('name')]

    def add_operator(self, name, pin):
        """Add or re-key one operator. Returns True when something changed."""
        name = (name or '').strip()
        if not name or len(str(pin or '')) < 4:
            return False
        roster = self.operator_roster()
        entry = {'name': name, 'pin': _hash_pin(pin), 'active': True,
                 'created': datetime.now().isoformat(timespec='seconds')}
        for i, o in enumerate(roster):
            if o.get('name', '').lower() == name.lower():
                entry['created'] = o.get('created') or entry['created']
                roster[i] = entry
                break
        else:
            roster.append(entry)
        self.config['operators'] = roster
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not save operators: {e}', 'err')
        return True

    def remove_operator(self, name):
        roster = [o for o in self.operator_roster()
                  if o.get('name', '').lower() != str(name or '').lower()]
        self.config['operators'] = roster
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not save operators: {e}', 'err')

    def check_pin(self, name, pin):
        """True when name exists and the PIN matches."""
        for o in self.operator_roster():
            if o.get('name', '').lower() == str(name or '').lower():
                return bool(o.get('active', True)) and o.get('pin') == _hash_pin(pin)
        return False

    def current_operator(self):
        """The signed-in operator of this app instance, or None."""
        session = self.config.get('operator_session') or {}
        name = str(session.get('name') or '').strip()
        if not name:
            return None
        if not any(o.get('name', '').lower() == name.lower()
                   for o in self.operator_roster()):
            return None
        return name

    def set_operator(self, name):
        self.config['operator_session'] = {
            'name': str(name or '').strip(),
            'since': datetime.now().isoformat(timespec='seconds')}
        try:
            save_config(self.config)
        except Exception as e:
            self.log(f'Could not save operator session: {e}', 'err')
        self.log(f'Operator: {self.current_operator()}', 'ok')

    def sign_out_operator(self):
        self.config.pop('operator_session', None)
        try:
            save_config(self.config)
        except Exception:
            pass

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
            self.uploads = rows
            self.refreshing = False
            self.log(f'Refresh: {len(rows)} TGA upload(s)', 'ok')
            return rows
        except NomadApiError as e:
            self.refreshing = False
            self.log(f'Refresh failed: {e}', 'err')
            return []
        except Exception as e:
            self.refreshing = False
            self.log(f'Refresh error: {e}', 'err')
            return []

    # ── Downloads / uploads ────────────────────────────────────

    def download_tprc(self, uid, import_dir=None):
        """Download all .tprc of one upload; returns list of saved paths.

        If the upload already has a slot assignment, the file is saved as
        ``{Sample}_{Slot}.tprc`` (the slot_filename convention) instead of
        the raw upload name — so TRIOS exports (named after the method file)
        keep the slot in their stem and the watcher can map them back.
        """
        import_dir = Path(import_dir or self.config.get('trios_import_dir', ''))
        import_dir.mkdir(parents=True, exist_ok=True)
        # Gas/Fluss-Satz des Samples gehört in den geloggten Vorgang (die
        # .tprc-Datei bleibt unverändert - siehe gas_log_line()).
        gas_line = self.gas_log_line(uid)
        if gas_line:
            self.log(gas_line, 'info')
        files = self.client.list_raw_files(uid) or []
        row = next((r for r in self.uploads if r['upload_id'] == uid), None)
        slot = self.slot_for(uid)
        saved = []
        for f in files:
            fname = f.get('path', f.get('name', '')) if isinstance(f, dict) else str(f)
            if str(fname).lower().endswith('.tprc'):
                dest_name = Path(fname).name
                if slot and row:
                    dest_name = slot_filename(row.get('sample', ''), slot, uid)
                dest = import_dir / dest_name
                n = self.client.download_raw(uid, fname, str(dest))
                self.file_owner[dest.name] = uid
                self.log(f'Downloaded {Path(fname).name} ({n} B)', 'ok')
                saved.append(str(dest))
        return saved

    def save_slot_files(self, assignments, import_dir=None):
        """Download each .tprc as {Sample}_{Slot}.tprc (filename stage).

        assignments: list of {'upload_id', 'sample'} — slots are assigned HERE
        (atomically with the file work), not by the caller, so a concurrent
        watcher tick cannot hand out the same slot twice.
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
        used = {self.slot_for(r['upload_id'])
                for r in self.uploads if self.slot_for(r['upload_id'])}
        # Anzahl der Pan-Positionen kommt aus den Settings (DEFAULT_CONFIG
        # num_pans), nicht mehr aus der harten 30.
        num_pans = int(self.config.get('num_pans', 30))
        free = [f'{n:02d}' for n in range(1, num_pans + 1) if f'{n:02d}' not in used]
        ok, failed = [], []
        for a in assignments:
            try:
                uid = a['upload_id']
                files = self.client.list_raw_files(uid) or []
                rel = next((str(f.get('path', f.get('name', ''))) for f in files
                            if str(f.get('path', f.get('name', ''))).lower().endswith('.tprc')), None)
                if not rel:
                    raise RuntimeError('no .tprc in this upload')
                # Take the slot ONLY after the .tprc exists — otherwise a
                # failed sample burns a slot number (slots shift: 3-4 statt
                # 1-2 for the samples that DO have a tprc).
                if not free:
                    raise RuntimeError('no free slot left')
                slot = free.pop(0)
                new_name = slot_filename(a.get('sample', ''), slot, uid)
                gas_line = self.gas_log_line(uid)
                if gas_line:
                    self.log(gas_line, 'info')
                tmp = import_dir / f'.tmp_{Path(rel).name}'
                self.client.download_raw(uid, rel, str(tmp))
                dest = import_dir / new_name
                dest.write_bytes(tmp.read_bytes())
                tmp.unlink(missing_ok=True)
                self.file_owner[dest.name] = uid
                self.assign_slot(uid, slot)
                self.log(f'Slot {slot}: {new_name} ready', 'ok')
                ok.append(str(dest))
            except Exception as e:
                self.log(f'Slot assignment failed ({a.get("upload_id", "?")}): {e}', 'err')
                failed.append(str(e))
        return ok, failed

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
            try:
                files = self.client.list_raw_files(uid) or []
            except Exception as e:
                self.log(f'Auto-download {uid[:8]}: {e}', 'warn')
                continue
            for f in files:
                fname = (f.get('path', f.get('name', '')) if isinstance(f, dict) else str(f))
                if not str(fname).lower().endswith('.tprc'):
                    continue
                size = int((f.get('size') or 0) if isinstance(f, dict) else 0)
                dest = folder / self._auto_tprc_name(row, uid, folder, size)
                if dest.exists() and (size <= 0 or dest.stat().st_size == size):
                    # Schon da (z.B. App-Neustart nach dem Download).
                    self.file_owner[dest.name] = uid
                    continue
                try:
                    n = self.client.download_raw(uid, fname, str(dest))
                except Exception as e:
                    self.log(f'Auto-download {dest.name} failed: {e}', 'err')
                    continue
                self.file_owner[dest.name] = uid
                self.log(f'auto-downloaded {dest.name}', 'ok')
                saved += 1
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

    def upload_result(self, uid, filepath, versioned_name=None, trigger=True):
        """Upload a .tri/.xlsx/.json result into an upload + trigger processing.

        versioned_name: optional alternate filename (e.g. a TRIOS JSON gets a
        unique name so re-measurements don't overwrite earlier results).
        trigger: fire the async reprocess now (single-file callers). The
        watcher passes False and triggers ONCE per upload after its tick, so
        .json + .tri of one sample do not start two racing workflows.
        """
        fname = Path(filepath).name
        if versioned_name:
            fname = versioned_name
        self.client.upload_raw(uid, fname, filepath)
        self.log(f'Uploaded {fname} → {uid[:8]}', 'ok')
        if self.manual_status(uid) is None and self.config.get('auto_mark_measured', True):
            self.set_status(uid, 'measured')
        if trigger:
            self._trigger_process_async(uid)

    def _trigger_process_async(self, uid):
        """Trigger (re-)processing in a background thread, but only once the
        upload is idle.

        NOMAD rejects a process trigger while another workflow still runs
        (the raw-file PUT itself starts one → 'Upload is currently being
        processed by another workflow'), which silently swallowed result
        processing in the watcher flow. Waiting here must NOT block the UI
        thread (watcher_tick runs on a ui.timer), hence the daemon thread.
        """
        import threading

        def _run():
            try:
                # Give the PUT-triggered workflow time to register (it is
                # queued asynchronously; an immediate idle check would see
                # the stale SUCCESS and fire into the PUT workflow).
                import time as _time
                _time.sleep(5)
                if not self.client.wait_until_idle(uid, timeout=180):
                    self.log(f'Processing wait timeout for {uid[:8]}', 'warn')
                    return
                for attempt in range(3):
                    try:
                        self.client.trigger_process(uid)
                        self.log('Processing triggered', 'ok')
                        return
                    except NomadApiError as e:
                        busy = 'currently being processed' in str(e).lower()
                        if attempt == 2 or not busy:
                            raise
                        self.log(f'Processing busy, retry {attempt + 1}/3', 'warn')
                        _time.sleep(6)
            except NomadApiError as e:
                self.log(f'Process trigger failed: {e}', 'warn')
            except Exception as e:
                self.log(f'Process trigger error: {e}', 'warn')

        threading.Thread(target=_run, daemon=True).start()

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
                import json as _json
                with open(export_dir / fname, encoding='utf-8-sig') as f:
                    d = _json.load(f)
                sname = ((d.get('Sample') or {}).get('Name') or '').strip()
                if sname:
                    for r in self.uploads:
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
            import json as _json
            with open(export_dir / fname, encoding='utf-8-sig') as f:
                d = _json.load(f)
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
        """
        # DIT-207: zuerst die .tprc der wartenden Proben in den TPRC-Ordner
        # legen (Slot bleibt frei) - auch wenn der Results-Ordner noch fehlt.
        try:
            self.auto_download_tprcs()
        except Exception as e:
            self.log(f'Auto-download error: {e}', 'err')
        export_dir = Path(self.config.get('trios_export_dir', ''))
        if not export_dir.exists():
            return
        current = set(f.name for f in export_dir.glob('*.tri')) | \
                  set(f.name for f in export_dir.glob('*.xlsx')) | \
                  set(f.name for f in export_dir.glob('*.json'))
        self.last_scan = datetime.now().strftime('%H:%M:%S')
        pending_triggers: set = set()

        for fname in sorted(current):
            fpath = export_dir / fname
            # Skip files already uploaded (persistent log survives restart)
            if self._already_uploaded(fname):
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
            # Version JSON names so re-measurements don't overwrite
            vname = self._json_versioned_name(fname, export_dir) \
                if str(fname).lower().endswith('.json') else fname
            # Skip if the versioned target name is already in the target upload
            try:
                existing = {f.get('path', f.get('name', ''))
                            for f in (self.client.list_raw_files(uid) or [])}
                if vname in existing:
                    self._mark_uploaded(fname, vname)
                    continue
            except Exception:
                pass
            self.log(f'New result file: {fname}', 'ok')
            try:
                self.upload_result(uid, str(fpath), versioned_name=vname if vname != fname else None,
                                   trigger=False)
                self._mark_uploaded(fname, vname)
                pending_triggers.add(uid)
            except NomadApiError as e:
                self.log(f'  Upload failed for {fname}: {e}', 'err')
        # One reprocess per affected upload AFTER all files of this tick were
        # uploaded — per-file triggers raced each other (two workflows on the
        # same upload → NOMAD 'currently being processed' failure).
        for uid in pending_triggers:
            self._trigger_process_async(uid)
        self._seen_files = current

