from datetime import UTC, datetime, timedelta

import pytest

from brain_dongle.console import ConsoleService

NOW = datetime(2026, 12, 28, tzinfo=UTC)
TARGET = {
    'company': 'demo',
    'host': 'box',
    'host_id': 'pin',
    'account': 'demo-dev',
    'remote': 'demo/test',
    'worktree': '/demo/test',
    'branch': 'fix',
    'head': 'a' * 40,
    'session': 'agent',
    'question': 'active',
    'pr': 42,
}
THREAD = {'workspace': 'T1', 'channel': 'C1', 'ts': '123.456', 'pr_remote': 'demo/test', 'pr': 42}
PERSONAL = {'workspace': 'T2', 'channel': 'C2', 'user': 'U1'}
OWNER = {'terminal': 'owner'}
FULL = {'display': 'full', 'retain': 'full', 'phone': 'review', 'model': False}


def grant(service, **changes):
    return service.add_watch(
        **(
            {
                'target': TARGET,
                'thread': THREAD,
                'reads': ['check', 'question', 'thread'],
                'interval_seconds': 60,
                'until': NOW + timedelta(hours=1),
                'policy': FULL,
                'personal': PERSONAL,
            }
            | changes
        )
    )


def test_watch_lifetime(db):
    clock = [NOW]
    service = ConsoleService(db, box=None, now=lambda: clock[0])
    assert service.watches() == []
    key = grant(service)
    assert service.watches()[0]['target'] == TARGET
    service.control(key, 'pause')
    assert service.watches()[0]['state'] == 'paused'
    service.control(key, 'resume')
    clock[0] += timedelta(hours=1)
    service.control(key, 'resume')
    assert not service.watches()


def test_revoke_company(db):
    service = ConsoleService(db, box=None, now=lambda: NOW)
    grant(service)
    service.revoke('demo')
    assert not service.watches()


@pytest.mark.parametrize(
    'changes',
    [
        {'reads': ['shell']},
        {'policy': {}},
        {'interval_seconds': 0},
        {'target': TARGET | {'host_id': ''}},
        {'until': NOW},
        {'personal': {}},
    ],
)
def test_no_implicit_grants(db, changes):
    with pytest.raises(ValueError, match='watch settings'):
        grant(ConsoleService(db, box=None, now=lambda: NOW), **changes)


@pytest.mark.parametrize(
    'changes',
    [
        {'target': TARGET | {'token': 'secret'}},
        {'policy': FULL | {'extra': 'secret'}},
        {'personal': PERSONAL | {'draft': 'secret'}},
        {'thread': THREAD | {'body': 'secret'}},
        {'target': TARGET | {'question': {'body': 'secret'}}, 'reads': ['check', 'thread']},
    ],
)
def test_no_unlisted_fields(db, changes):
    service = ConsoleService(db, box=None, now=lambda: NOW)
    with pytest.raises(ValueError, match='watch settings'):
        grant(service, **changes)
    assert not service.watches()


def test_no_implicit_replacement(db):
    service = ConsoleService(db, box=None, now=lambda: NOW)
    grant(service)
    with pytest.raises(ValueError, match='company policy'):
        grant(service, policy=FULL | {'phone': 'off'})
    with pytest.raises(ValueError, match='box registration'):
        grant(service, target=TARGET | {'company': 'another'})
