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
    key = grant(service, policy=FULL | {'agent_write': True})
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


FACTS = {
    'status': 'ok',
    'check': 'failed',
    'linked': True,
    'bound': True,
    'state': 'waiting',
    'message': 'private',
    'merged': False,
    'deployment': 'unknown',
}


class Box:
    def __init__(self):
        self.calls = []
        self.facts: dict | None = FACTS.copy()
        self.sends = []

    def read(self, watch):
        self.calls.append(watch['id'])
        if self.facts is None:
            raise TimeoutError('private')
        return self.facts

    def inspect(self, host):
        return TARGET

    def deliver(self, **kwargs):
        self.sends.append(kwargs)
        return 'received'


def test_schedule(db):
    clock = [NOW]
    box = Box()
    service = ConsoleService(db, box=box, now=lambda: clock[0])
    key = grant(service, policy=FULL | {'agent_write': True})
    service.poll()
    first = service.inbox()[0]
    assert len(service.inbox()) == 1
    service.poll()
    assert box.calls == [key]
    clock[0] += timedelta(minutes=5)
    service.poll()
    service.poll()
    assert box.calls == [key, key]
    assert service.inbox()[0]['revision'] == first['revision']
    box.facts = None
    clock[0] += timedelta(minutes=1)
    service.poll()
    assert service.watches()[0]['last_success'] == NOW + timedelta(minutes=5)
    assert service.detail(first['id'])['status'] == 'unknown'
    box.facts = FACTS
    clock[0] += timedelta(minutes=1)
    service.poll()
    assert service.detail(first['id'])['revision'] > first['revision']
    service.control(key, 'pause')
    clock[0] += timedelta(minutes=1)
    service.poll()
    assert len(box.calls) == 4


def test_restricted_poll(db):
    service = ConsoleService(db, box=Box(), now=lambda: NOW)
    grant(service, policy=FULL | {'retain': 'status'}, once=True)
    service.poll()
    item = service.inbox()[0]
    assert item['state'] == 'manual' and not item['draft']
    assert 'private' not in str(db.execute('select * from console_revision').fetchall())
    assert 'private' not in str(db.execute('select * from console_watch').fetchall())
    service.revoke('demo')
    assert not db.execute('select * from console_revision').fetchall()


def test_unmatched(db):
    box = Box()
    box.facts = FACTS | {'linked': False}
    service = ConsoleService(db, box=box, now=lambda: NOW)
    grant(service)
    service.poll()
    assert any(i['kind'] == 'unmatched' and i['state'] == 'manual' for i in service.inbox())


def test_reply_is_a_separate_choice(db):
    service = ConsoleService(db, box=Box(), now=lambda: NOW)
    grant(service)
    service.poll()
    (first,) = service.inbox()
    key = service.propose_reply(first['id'], first['revision'])
    assert service.detail(key)['state'] == 'manual'
    assert service.detail(key)['draft'] == 'Checks: failed. Merged: no. Deployment: unknown.'


def test_partial_read(db):
    box = Box()
    box.facts = FACTS | {'state': 'unknown', 'bound': False}
    service = ConsoleService(db, box=box, now=lambda: NOW)
    grant(service)
    service.poll()
    (w,) = service.watches()
    assert w['roster']['state'] == 'unknown'
    assert w['roster']['check'] == 'failed'
    assert w['last_success'] is None
