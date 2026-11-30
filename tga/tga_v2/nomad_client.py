"""NOMAD Oasis REST client (PAT auth) — extracted from tga_nomad_app.pyw, unchanged."""
from pathlib import Path

import requests
import urllib3

urllib3.disable_warnings()


class NomadApiError(Exception):
    """Raised for HTTP-level API failures (4xx/5xx)."""

    def __init__(self, status, detail=''):
        self.status = status
        self.detail = detail
        super().__init__(f'NOMAD API error {status}: {detail or "unknown"}')


class NomadClient:
    """Minimal NOMAD Oasis REST client (PAT auth)."""

    def __init__(self, base_url, pat, verify=False, timeout=20):
        self.base_url = base_url.rstrip('/')
        self.pat = pat or ''
        self.verify = verify
        self.timeout = timeout
        # requests.Session is NOT thread-safe — refresh() enriches uploads in
        # parallel (ThreadPoolExecutor), so each thread needs its own session.
        import threading
        self._local = threading.local()

    def session(self):
        s = getattr(self._local, 's', None)
        if s is None:
            s = requests.Session()
            s.verify = self.verify
            self._local.s = s
        return s

    def _headers(self):
        if not self.pat:
            raise NomadApiError(401, 'No PAT configured')
        return {'Authorization': f'Bearer {self.pat}'}

    def _request(self, method, path, **kwargs):
        url = f'{self.base_url}/api/v1{path}'
        kwargs.setdefault('headers', self._headers())
        kwargs.setdefault('timeout', self.timeout)
        try:
            resp = self.session().request(method, url, **kwargs)
        except requests.exceptions.Timeout:
            raise NomadApiError(0, f'Timeout after {self.timeout}s: {path}')
        except requests.exceptions.ConnectionError as e:
            raise NomadApiError(0, f'Connection failed: {e}')
        except requests.exceptions.RequestException as e:
            raise NomadApiError(0, f'Request failed: {e}')
        if resp.status_code >= 400:
            detail = ''
            try:
                detail = resp.json().get('detail', '') or ''
            except Exception:
                detail = resp.text[:200]
            raise NomadApiError(resp.status_code, detail)
        return resp

    def list_uploads(self, per_page=100, published=None):
        """All uploads the PAT can see (admin sees everything).

        The API caps page_size at 10 regardless of per_page and paginates
        via page_after_value — so we loop until all pages are fetched.
        """
        params = {'page_size': min(per_page, 100)}
        if published is not None:
            params['published'] = 'true' if published else 'false'
        all_data = []
        page_after = None
        total = None
        while True:
            p = dict(params)
            if page_after:
                p['page_after_value'] = page_after
            resp = self._request('GET', '/uploads', params=p)
            data = resp.json()
            page = data.get('data', data) if isinstance(data, dict) else data
            all_data.extend(page)
            pag = data.get('pagination', {}) if isinstance(data, dict) else {}
            total = pag.get('total')
            page_after = pag.get('next_page_after_value')
            if not page_after or (total is not None and len(all_data) >= total):
                break
        return all_data

    def get_upload(self, upload_id):
        resp = self._request('GET', f'/uploads/{upload_id}')
        data = resp.json()
        return data.get('data', data) if isinstance(data, dict) else data

    def list_raw_files(self, upload_id):
        """List raw files of an upload as flat [{'name','size','is_file'}]."""
        try:
            resp = self._request('GET', f'/uploads/{upload_id}/rawdir/')
            data = resp.json()
        except NomadApiError as e:
            if e.status == 404:
                return []
            raise
        if isinstance(data, dict):
            meta = data.get('directory_metadata') or {}
            content = meta.get('content') or []
            out = []
            for item in content:
                if isinstance(item, dict):
                    out.append({'name': item.get('name', ''),
                                'path': item.get('name', ''),
                                'size': item.get('size', 0),
                                'is_file': item.get('is_file', True)})
                else:
                    out.append({'name': str(item), 'path': str(item),
                                'size': 0, 'is_file': True})
            return out
        return data if isinstance(data, list) else []

    def download_raw(self, upload_id, rel_path, dest_path):
        """Download a raw file to dest_path; returns bytes count."""
        resp = self._request('GET', f'/uploads/{upload_id}/raw/{rel_path}')
        Path(dest_path).write_bytes(resp.content)
        return len(resp.content)

    def download_raw_bytes(self, upload_id, rel_path):
        """Download a raw file and return its bytes (for in-app preview)."""
        resp = self._request('GET', f'/uploads/{upload_id}/raw/{rel_path}')
        return resp.content

    def upload_raw(self, upload_id, rel_path, filepath):
        """PUT a local file into the upload's raw directory.

        NOMAD 1.4.2: the URL path is the target directory and the filename
        is passed as the ``file_name`` query parameter (streaming method 2).
        """
        name = Path(filepath).name
        target_dir = str(Path(rel_path).parent) if Path(rel_path).parent != Path('.') else ''
        url_path = f'/uploads/{upload_id}/raw/{target_dir}'
        if target_dir:
            url_path = url_path.rstrip('/') + '/'
        with open(filepath, 'rb') as f:
            resp = self._request(
                'PUT', url_path,
                params={'file_name': name},
                data=f, headers={**self._headers(), 'Content-Type': 'application/octet-stream'},
            )
        return resp.status_code in (200, 201, 204)

    def trigger_process(self, upload_id):
        """Trigger (re-)processing of the upload (parses the new .tri)."""
        resp = self._request('POST', f'/uploads/{upload_id}/action/process', json={})
        return resp.status_code in (200, 201, 202)

    def get_upload(self, upload_id):
        """Upload detail as dict (process_running, process_status, ...)."""
        resp = self._request('GET', f'/uploads/{upload_id}')
        data = resp.json()
        return data.get('data', data) if isinstance(data, dict) else data

    def wait_until_idle(self, upload_id, timeout=180, poll=3):
        """Block until no process runs and the status is final
        (SUCCESS/FAILED/READY).

        NOMAD rejects a process trigger while another workflow is running
        (``AssertionError: Upload is currently being processed by another
        workflow``) — and a raw-file PUT itself starts a short workflow.
        Callers must wait for idle before calling trigger_process.
        """
        import time as _time
        t0 = _time.time()
        while _time.time() - t0 < timeout:
            d = self.get_upload(upload_id)
            if isinstance(d, dict) and not d.get('process_running') \
                    and d.get('process_status') in ('SUCCESS', 'FAILED', 'READY'):
                return True
            _time.sleep(poll)
        return False

    def list_upload_entries(self, upload_id):
        resp = self._request('GET', f'/uploads/{upload_id}/entries')
        data = resp.json()
        return data.get('data', data) if isinstance(data, dict) else data

    def edit_archive_json(self, upload_id, mainfile, fields: dict):
        """Write schema fields into an entry by re-uploading its archive JSON.

        Why not POST /entries/{id}/edit: that endpoint validates every change
        path against EntryArchive and rejects our own quantities
        ("Property data.operator_comments is not defined in
        nomad.datamodel.datamodel.EntryArchive", measured on 1.4.2). The
        archive JSON of the mainfile is the document the entry was built from,
        so setting the field there and uploading the file again (the same call
        a user makes when editing in the GUI) is the path that works.

        Returns True when the upload of the changed archive succeeded.
        """
        import json as _json
        import tempfile, os
        try:
            raw = self.download_raw_bytes(upload_id, mainfile)
            doc = _json.loads(raw.decode('utf-8'))
        except Exception:
            return False
        data = doc.get('data')
        if not isinstance(data, dict):
            return False
        for key, value in fields.items():
            # operator_comments is append-only: the operator adds a line, the
            # previous lines stay. Everything else is a plain overwrite.
            if key == 'operator_comments' and data.get(key):
                if str(value) not in str(data[key]):
                    data[key] = f'{data[key]}\n{value}'
            else:
                data[key] = value
        tmp_dir = tempfile.mkdtemp(prefix='tga_comment_')
        tmp_path = os.path.join(tmp_dir, os.path.basename(mainfile))
        try:
            with open(tmp_path, 'w', encoding='utf-8') as f:
                _json.dump(doc, f)
            ok = self.upload_raw(upload_id, mainfile, tmp_path)
        finally:
            try:
                os.remove(tmp_path)
                os.rmdir(tmp_dir)
            except OSError:
                pass
        return bool(ok)

    def check_health(self):
        """Verify PAT + connectivity; returns (ok, message)."""
        try:
            self._request('GET', '/info')
            return True, 'Connected to NOMAD'
        except NomadApiError as e:
            return False, str(e)
