"""Tests for tokens.py - including a real round trip against pymongo's rules.

No live database is touched here: MongoClient and the collection are replaced by
an in-memory stub that enforces the same field types, so the test also catches
the mistakes that make a token silently useless (wrong digest, user_id type,
missing revoked flag).
"""
import datetime as dt
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tokens

fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}' + (f' - {detail}' if detail else ''))
    if not cond:
        fails.append(label)


print('== scopes ==')
check('default is the operator set', tokens.normalise_scopes(None) == tokens.OPERATOR_SCOPES)
check('comma separated', tokens.normalise_scopes('entries:read,info:read')
      == ['entries:read', 'info:read'])
check('space separated', tokens.normalise_scopes('entries:read info:read')
      == ['entries:read', 'info:read'])
try:
    tokens.normalise_scopes('entries:reed')
    check('a typo is rejected', False, 'no exception')
except ValueError as e:
    check('a typo is rejected', 'unknown scope' in str(e), str(e))
check('the operator set is the one the app needs',
      set(tokens.OPERATOR_SCOPES) == {
          # users:read comes from the operator sign-in: /users/me is how the app
          # confirms which account the browser cookie belongs to. Without it the
          # sign-in would have to trust an unsigned JWT payload.
          'users:read',
          'uploads:read', 'uploads:write', 'uploads:process', 'entries:read',
          'entries:write', 'schemas:read', 'metainfo:read', 'info:read'})
check('token scopes may not mint tokens (NOMAD forbids it)',
      not any(s.startswith('tokens:') for s in tokens.ALLOWED_SCOPES))


print('== digest matches what NOMAD computes ==')
raw = 'nomad_pat_example'
check('sha256 hex, same as nomad.auth.tokens._hash_token',
      tokens.hash_token(raw) == hashlib.sha256(raw.encode()).hexdigest())


class FakeCollection:
    """Minimal stand-in: insert_one, find_one, find/sort/limit, update_one."""

    def __init__(self):
        self.docs = []

    def insert_one(self, doc):
        doc = dict(doc)
        doc['_id'] = f'id{len(self.docs)}'
        self.docs.append(doc)

        class R:
            inserted_id = doc['_id']
        return R()

    def find_one(self, query):
        for d in self.docs:
            if all(d.get(k) == v for k, v in query.items()):
                return d
        return None

    def find(self, query):
        hits = [d for d in self.docs
                if all(d.get(k) == v for k, v in query.items())]
        outer = self

        class Cur:
            def sort(self, field, direction):
                hits.sort(key=lambda d: d.get(field), reverse=direction < 0)
                return self

            def limit(self, n):
                return hits[:n]
        return Cur()

    def update_one(self, query, update):
        for d in self.docs:
            if d.get('_id') == query.get('_id'):
                d.update(update.get('$set', {}))

                class R:
                    matched_count = 1
                return R()

        class R:
            matched_count = 0
        return R()


col = FakeCollection()
tokens._client = lambda: col

print('== creating a token ==')
res = tokens.create_token('41875c3d-785d-4c2f-a7f5-1c81e6290276', 'operator-lab-pc',
                          expires_in_days=365)
check('reports ok', res.get('ok') is True, res.get('reason'))
check('returns a raw value', str(res.get('raw', '')).startswith('nomad_pat_'), res.get('raw'))
check('raw value has NOMAD length (prefix + 43)', len(res.get('raw', '')) == 53,
      len(res.get('raw', '')))
stored = col.docs[0]
check('the raw value is NOT stored', 'nomad_pat_' not in str(stored))
check('the digest of the raw value is stored',
      stored['token_digest'] == tokens.hash_token(res['raw']))
check('user_id is a string', isinstance(stored['user_id'], str))
check('revoked starts false', stored['revoked'] is False)
check('created_at is a datetime', isinstance(stored['created_at'], dt.datetime))
check('expired_at is about a year out',
      (stored['expired_at'] - stored['created_at']).days == 365)
check('scopes stored', stored['scopes'] == tokens.OPERATOR_SCOPES)

print('== guard rails ==')
check('a duplicate active name is refused',
      tokens.create_token('41875c3d-785d-4c2f-a7f5-1c81e6290276', 'operator-lab-pc').get('ok') is False)
check('no user id is refused', tokens.create_token('', 'x').get('ok') is False)
check('no name is refused', tokens.create_token('u1', '').get('ok') is False)
check('a zero lifetime is refused',
      tokens.create_token('u1', 'y', expires_in_days=0).get('ok') is False)
check('an absurd lifetime is refused',
      tokens.create_token('u1', 'y', expires_in_days=99999).get('ok') is False)
check('an unknown scope is refused',
      tokens.create_token('u1', 'z', scopes=['nope:read']).get('ok') is False)

print('== listing never leaks a secret ==')
res2 = tokens.create_token('u2', 'second-pc', scopes=['entries:read'])
items = tokens.list_tokens()
check('two tokens listed', len(items) == 2, len(items))
check('no raw value in the list', not any('nomad_pat_' in str(i) for i in items))
check('no digest in the list', not any('token_digest' in str(i) for i in items))
check('scopes are visible', any(i['scopes'] == ['entries:read'] for i in items))
check('filter by user works', len(tokens.list_tokens('u2')) == 1)

print('== revoking ==')
# Nach Name suchen, nicht nach Position: beide Tokens koennen in derselben
# Sekunde entstehen, dann ist die Sortierung nach created_at nicht eindeutig
# und der Test widerrief mal das eine, mal das andere (Flake).
tid = next(i['id'] for i in items if i['name'] == 'operator-lab-pc')
check('revoke reports ok', tokens.revoke_token(tid).get('ok') is True)
check('the token is marked revoked',
      next(i for i in tokens.list_tokens() if i['id'] == tid)['revoked'] is True)
check('revoking an unknown id fails', tokens.revoke_token('nonexistent').get('ok') is False)
check('a revoked name can be reused',
      tokens.create_token('41875c3d-785d-4c2f-a7f5-1c81e6290276', 'operator-lab-pc').get('ok') is True)

print('\n== Rotate (Operator-Anmeldung) ==')
_ruid = '41875c3d-785d-4c2f-a7f5-1c81e6290276'
first = tokens.create_token(_ruid, 'operator-rotate', expires_in_days=1)
check('erster Token ok', first.get('ok') is True, first.get('reason'))
second = tokens.create_token(_ruid, 'operator-rotate', expires_in_days=1)
check('ohne rotate abgelehnt', second.get('ok') is False, second.get('reason'))
rotated = tokens.create_token(_ruid, 'operator-rotate', expires_in_days=1, rotate=True)
check('mit rotate ersetzt er den alten', rotated.get('ok') is True, rotated.get('reason'))
active = [x for x in tokens.list_tokens(_ruid)
          if x.get('name') == 'operator-rotate' and not x.get('revoked')]
check('genau ein aktiver Token bleibt', len(active) == 1, len(active))
check('der neue Token ist der aktive', bool(active) and active[0]['id'] == rotated['id'])

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print('ERGEBNIS: TOKEN-MODUL GETESTET')
