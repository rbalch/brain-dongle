"""Disposable per-user bridge installation and interruption recovery."""

import hashlib
import json
import time
from types import SimpleNamespace

import pytest

from brain_dongle.console import install
from tests.test_console_bridge import LOGIN


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(install.pwd, 'getpwuid', lambda uid: SimpleNamespace(pw_name=LOGIN['user']))
    folder = tmp_path / '.local/share/brain-dongle/console'
    request = {
        'op': 'install',
        'target': LOGIN,
        'deadline': time.time() + 100,
        'questions': True,
        'updates': False,
        'sources': {'bridge.py': "def exchange(request): return {'status':'ok'}", 'client.py': 'first'},
    }
    assert install.handle(request) == {'status': 'ok'}
    return folder, request


def read(request):
    hashes = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in request['sources'].items()}
    return install.handle(request | {'op': 'clients', 'hashes': hashes})


@pytest.mark.parametrize('key', list(LOGIN))
def test_pin_every_scope_field(setup, key):
    folder, request = setup
    assert read(request)['status'] == 'ok'
    other = request | {'target': LOGIN | {key: 2222 if key == 'port' else 'another'}}
    assert read(other) == {'status': 'changed'}
    assert install.handle(other) == {'status': 'changed'}
    assert install.handle(other | {'op': 'uninstall'}) == {'status': 'changed'}
    assert (folder / 'grant.json').exists()


def test_reviewed_update_and_renewal(setup):
    folder, request = setup
    renewed = request | {'deadline': request['deadline'] + 5}
    assert install.handle(renewed) == {'status': 'ok'}
    assert json.loads((folder / 'grant.json').read_text())['expires'] == renewed['deadline']
    upgrade = renewed | {'sources': request['sources'] | {'client.py': 'later'}}
    assert install.handle(upgrade) == {'status': 'ok'}
    assert (folder / 'client.py').read_text() == 'later'
    assert read(request) == {'status': 'changed'}
    assert read(upgrade) == {'status': 'ok'}
    (folder / 'client.py').write_text('edited')
    assert install.handle(request) == {'status': 'changed'}
    assert install.handle(upgrade | {'op': 'uninstall'}) == {'status': 'changed'}
    assert (folder / 'client.py').read_text() == 'edited'


@pytest.mark.parametrize('step', [1, 2, 3, 4])
def test_interrupt_safe_upgrade(setup, monkeypatch, step):
    folder, request = setup
    upgrade = request | {'sources': {'bridge.py': request['sources']['bridge.py'] + '\n', 'client.py': 'later'}}
    replace = install.os.replace
    calls = []

    def stop(a, b):
        calls.append(b)
        if len(calls) == step:
            raise InterruptedError
        replace(a, b)

    with monkeypatch.context() as patch:
        patch.setattr(install.os, 'replace', stop)
        with pytest.raises(InterruptedError):
            install.handle(upgrade)
    assert read(upgrade) == {'status': 'changed'}
    assert install.handle(upgrade) == {'status': 'ok'}
    assert read(upgrade) == {'status': 'ok'}
    assert (folder / 'client.py').read_text() == 'later'


def test_missing_grant_never_removes_or_overwrites_unrelated_files(setup):
    folder, request = setup
    (folder / 'grant.json').unlink()
    assert install.handle(request | {'op': 'uninstall'}) == {'status': 'changed'}
    assert install.handle(request) == {'status': 'changed'}
    assert (folder / 'client.py').read_text() == 'first'
