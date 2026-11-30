"""Tests for pat_cli - argument handling and the guard rails.

No token is created: `create_pat`, `setup_mongo` and the NOMAD models are
replaced by stubs. A test that mints a real token would leak a credential into a
test log, which is exactly what the CLI is careful about.
"""
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / 'nomad' / 'plugins'))
import pat_cli

fails = []


def check(label, cond, detail=''):
    print(f'  [{"OK  " if cond else "FAIL"}] {label}' + (f' - {detail}' if detail else ''))
    if not cond:
        fails.append(label)


print('== scopes ==')
check('default is the operator set', pat_cli.parse_scopes(None) == pat_cli.DEFAULT_SCOPES)
check('comma separated', pat_cli.parse_scopes('entries:read,info:read') == ['entries:read', 'info:read'])
check('space separated', pat_cli.parse_scopes('entries:read info:read') == ['entries:read', 'info:read'])
check('mixed separators', pat_cli.parse_scopes('entries:read, info:read ') == ['entries:read', 'info:read'])
try:
    pat_cli.parse_scopes('entries:reed')
    check('a typo is rejected', False, 'no exception')
except ValueError as e:
    check('a typo is rejected', 'unknown scope' in str(e), str(e)[:60])
check('the operator set is the default and complete',
      set(pat_cli.DEFAULT_SCOPES) == {
          'uploads:read', 'uploads:write', 'uploads:process', 'entries:read',
          'entries:write', 'schemas:read', 'metainfo:read', 'info:read'})

print('== argument handling ==')
check('minting without --user is refused', pat_cli.main([]) == 2)
check('a bad scope returns 2, not a traceback',
      pat_cli.main(['--user', 'u', '--scopes', 'nonsense']) == 2)


print('== stub NOMAD: minting prints the token once and touches no file ==')
calls = {}


def fake_setup_mongo():
    calls['mongo'] = True


class FakeUser:
    name = 'Martin Schramm'

    @staticmethod
    def get(user_id):
        calls['user_id'] = user_id
        return FakeUser() if user_id == 'known-user' else None


RAW = 'nomad_pat_TESTSECRET_do_not_use'


class FakePat:
    scopes = pat_cli.DEFAULT_SCOPES
    expired_at = '2027-11-30'


class FakeResult:
    def __init__(self):
        self.pat = FakePat()
        self.raw_token = RAW


def fake_create_pat(**kwargs):
    calls['create'] = kwargs
    return FakeResult()


# Minimal module stubs so the lazy imports inside the CLI resolve.
infra = types.ModuleType('nomad.infrastructure')
infra.setup_mongo = fake_setup_mongo
users = types.ModuleType('nomad.datamodel')
users.User = FakeUser
tokens = types.ModuleType('nomad.auth.tokens')
tokens.create_pat = fake_create_pat
tokens.PATMetadata = lambda **kw: types.SimpleNamespace(**kw)
tokens.list_pat = lambda **kw: types.SimpleNamespace(data=[], total=0)
for name, mod in (('nomad', types.ModuleType('nomad')),
                  ('nomad.auth', types.ModuleType('nomad.auth')),
                  ('nomad.infrastructure', infra),
                  ('nomad.datamodel', users),
                  ('nomad.auth.tokens', tokens)):
    sys.modules[name] = mod

import io
from contextlib import redirect_stdout, redirect_stderr

out, err = io.StringIO(), io.StringIO()
with redirect_stdout(out), redirect_stderr(err):
    rc = pat_cli.main(['--user', 'known-user', '--name', 'lab-pc', '--expires-in-days', '30'])
text = out.getvalue()
check('exit code 0', rc == 0, rc)
check('setup_mongo ran before create_pat', calls.get('mongo') is True)
check('the token is printed', RAW in text)
check('printed exactly once', text.count(RAW) == 1, text.count(RAW))
check('the label is passed through', calls['create']['metadata'].name == 'lab-pc', calls.get('create'))
check('the lifetime is passed through', calls['create'].get('expires_in_days') == 30, calls.get('create'))
check('no file was written', not any(p.name.startswith('pat') and p.suffix == '.txt'
                                     for p in Path('.').glob('*')))
check('it says the value is shown once', 'shown once' in text.lower())

print('== unknown user is refused before minting ==')
calls.clear()
out, err = io.StringIO(), io.StringIO()
with redirect_stdout(out), redirect_stderr(err):
    rc = pat_cli.main(['--user', 'ghost'])
check('exit code 2', rc == 2, rc)
check('create_pat was NOT called', 'create' not in calls)
check('the error explains why', 'no NOMAD user' in err.getvalue(), err.getvalue()[:60])

print('== listing prints no token value ==')
calls.clear()
out, err = io.StringIO(), io.StringIO()
with redirect_stdout(out), redirect_stderr(err):
    rc = pat_cli.main(['--list', '--user', 'known-user'])
check('exit code 0 on an empty list', rc == 0, rc)
check('says nothing is there', 'no personal access tokens' in out.getvalue().lower())
check('no secret in list output', 'nomad_pat_' not in out.getvalue())

print()
if fails:
    print(f'ERGEBNIS: {len(fails)} FEHLER: {"; ".join(fails)}')
    sys.exit(1)
print('ERGEBNIS: PAT-CLI GETESTET')
