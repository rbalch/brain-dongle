"""Job history and transfers use only verified synthetic connections."""

from datetime import timedelta

import pytest

from brain_dongle import cli
from brain_dongle.console import ConsoleService
from brain_dongle.db import connect
from tests.test_console import NOW, OWNER
from tests.test_console_roster import AGENT, TARGET

POLICY = {'phone': 'off', 'model': False, 'display': 'full', 'retain': 'full', 'agent_write': True, 'updates': True}


class Receiver:
    def __init__(self):
        self.sends = []
        self.outcome = 'received'

    def deliver(self, *, target, text, request_id):
        self.sends.append((target, text, request_id))
        return self.outcome


@pytest.fixture
def jobs(db):
    service = ConsoleService(db, box=Receiver(), now=lambda: NOW)
    targets = []
    for i, company in enumerate(('acme', 'acme', 'north')):
        host = f'dev-{i}'
        endpoint = TARGET | {
            'host': host,
            'alias': host,
            'company': company,
            'host_id': 'ssh-ed25519 ' + chr(65 + i) * 68,
        }
        box = service.register_box(target=endpoint, policy=POLICY, personal={}, until=NOW + timedelta(hours=i + 1))
        agent = AGENT | {
            'agent': 'Codex' if i else 'Claude',
            'account': f'user-{i}',
            'state': 'idle',
            'can_answer': True,
            'can_assign': True,
            'session': f'496a4cdc-69e1-4893-91ac-b685e27e018{i}',
        }
        service.refresh_box(box, [agent])
        targets.append({'box': box, **endpoint, **agent})
    return service, *targets


def test_history_after_restart(jobs, cli_env, capsys):
    service, source, target, _ = jobs
    key = service.track(target=source, goal='Check retries')
    assert service.progress(key, target=source, text='Started')
    assert service.handoff(key, target=target, text='Check two retries', actor=OWNER) == 'received'
    assert service.box.sends[0][:2] == (target, 'Check two retries')
    assert not service.progress(key, target=source, text='Wrong agent')
    assert service.progress(key, target=target, text='Confirmed')
    service.refresh_box(source['box'], [])
    service.refresh_box(target['box'], [])
    with connect(cli_env.url) as conn:
        restarted = ConsoleService(conn, box=None, now=lambda: NOW)
        [row] = restarted.jobs()
        assert row['owner'] == target and row['state'] == 'open'
        assert [event['kind'] for event in row['events']] == ['goal', 'progress', 'handoff', 'received', 'progress']
        assert restarted.close(key, outcome='Fixed', actor=OWNER)
        assert restarted.jobs()[0]['state'] == 'closed'
    # Give the CLI a current synthetic clock without contacting a service.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            'brain_dongle.commands.console.ConsoleService',
            lambda conn, box: ConsoleService(conn, box=box, now=lambda: NOW),
        )
        assert cli.main(['console', 'jobs']) == 0
    out = capsys.readouterr().out
    assert 'Check retries' in out and 'Check two retries' in out and 'Fixed' in out and 'Wrong agent' not in out


@pytest.mark.parametrize(
    'change', ['company', 'forged', 'stale', 'paused', 'oversize', 'wrong_user', 'revision', 'same']
)
def test_reject_invalid_handoff(jobs, change):
    service, source, target, other = jobs
    key = service.track(target=source, goal='Check retries')
    if change == 'company':
        target = other
    if change == 'forged':
        target = other | {'company': 'acme'}
    if change == 'stale':
        service.now = lambda: NOW + timedelta(minutes=2)
    if change == 'paused':
        service.control_box(source['box'], 'pause')
    if change == 'same':
        target = source
    service.handoff(
        key,
        target=target,
        text='a' * 4001 if change == 'oversize' else 'Check',
        actor={} if change == 'wrong_user' else OWNER,
        revision=7 if change == 'revision' else 1,
    )
    assert not service.box.sends
    assert service.jobs()[0]['owner'] == source


def test_concurrent_handoff_claim_and_lost_response(jobs, cli_env, monkeypatch):
    service, source, target, _ = jobs
    key = service.track(target=source, goal='Check')
    sends = []

    def deliver(*, target, text, request_id):
        sends.append(request_id)
        assert not service.conn.info.transaction_status
        with connect(cli_env.url) as conn:
            competing = ConsoleService(conn, box=Receiver(), now=lambda: NOW)
            competing.handoff(key, target=target, text='Try again', actor=OWNER)
            assert not competing.box.sends and not competing.close(key, outcome='Too early', actor=OWNER)
        raise TimeoutError

    monkeypatch.setattr(service.box, 'deliver', deliver)
    assert service.handoff(key, target=target, text='Go', actor=OWNER) == 'unknown'
    assert service.jobs()[0]['owner'] == source
    assert not service.close(key, outcome='Not yet', actor=OWNER)
    assert len(sends) == 1


def test_rejection_keeps_owner(jobs):
    service, source, target, _ = jobs
    key = service.track(target=source, goal='Check')
    service.box.outcome = 'changed'
    assert service.handoff(key, target=target, text='Go', actor=OWNER) == 'changed'
    assert service.jobs()[0]['owner'] == source
    assert service.close(key, outcome='Declined', actor=OWNER)


@pytest.mark.parametrize('change', ['expiry', 'revoke', 'remove'])
def test_history_purges_on_lost_grants(jobs, change):
    service, source, target, _ = jobs
    key = service.track(target=source, goal='Check')
    service.handoff(key, target=target, text='Go', actor=OWNER)
    if change == 'expiry':
        service.now = lambda: NOW + timedelta(hours=1)
    elif change == 'revoke':
        service.revoke('acme')
    else:
        service.control_box(source['box'], 'cancel')
    assert not service.jobs()
    assert not service.rows('select * from console_job_event')


@pytest.mark.parametrize('change', ['working', 'changed_account', 'paused_source'])
def test_receipt_never_resends_or_redirects(jobs, change, monkeypatch):
    service, source, target, _ = jobs
    key = service.track(target=source, goal='Check')
    service.box.outcome = 'unknown'
    service.handoff(key, target=target, text='Check retry', actor=OWNER)
    [(_, _, request_id)] = service.box.sends
    receipts = []

    def check(**kwargs):
        receipts.append(kwargs)
        return 'received'

    monkeypatch.setattr(service.box, 'check_receipt', check, raising=False)
    if change == 'working':
        service.refresh_box(target['box'], [target | {'state': 'working'}])
        assert service.handoff_receipt(key) == 'received'
        assert receipts == [{'request_id': request_id, 'target': target, 'kind': 'handoff'}]
        assert service.jobs()[0]['owner']['session'] == target['session']
    else:
        if change == 'changed_account':
            service.refresh_box(target['box'], [target | {'account': 'different'}])
        else:
            service.control_box(source['box'], 'pause')
        assert service.handoff_receipt(key) == 'unknown'
        assert not receipts
        assert service.jobs()[0]['owner'] == source
    assert len(service.box.sends) == 1


def test_move_owner_before_transfer(jobs):
    service, source, target, _ = jobs
    key = service.track(target=source, goal='Check')
    service.refresh_box(source['box'], [source | {'pane_id': 'w1:p42', 'state': 'working'}])
    assert service.handoff(key, target=target, text='Check the retry', actor=OWNER) == 'received'


def test_tracked_answer_source_and_draft(jobs):
    service, source, target, other = jobs
    key = service.track(target=source, goal='Check retries')
    assert service.progress(key, target=source, text='One retry so far')
    prompt = service.question(
        target=source | {'question': 'q1'}, text='Check more?', until=NOW + timedelta(minutes=2), job=key
    )
    assert service.answer(prompt['id'], prompt['revision'], text='One more', actor=OWNER)
    events = service.jobs()[0]['events']
    assert events[-1]['source'] == {'owner': True}
    assert events[-2]['source'] == source
    assert not service.handoff_draft(key, target=other)
    draft = service.handoff_draft(key, target=target)
    assert draft['revision'] == 1 and draft['target'] == target
    assert 'Check retries' in draft['text'] and 'One retry so far' in draft['text']
    assert 'One more' not in draft['text']
