"""No provider calls, client requests or external accounts."""

from datetime import timedelta

import pytest

from brain_dongle.console import ConsoleService
from brain_dongle.db import connect
from tests.test_console import NOW, OWNER
from tests.test_console_roster import AGENT, TARGET

END = NOW + timedelta(hours=1)
POLICY = {'display': 'full', 'retain': 'full', 'phone': 'off', 'model': False, 'agent_write': True}
SOURCE = {'provider': 'github.com', 'account': 'acme-dev', 'repo': 'acme/payments', 'existing': False}
EVENT = {'pr': 42, 'head': 'a' * 40, 'event': 'e1'}


@pytest.fixture
def coverage(db):
    service = ConsoleService(db, box=None, now=lambda: NOW)
    targets = []
    for n, company in enumerate(('acme', 'acme', 'north')):
        host = f'dev-{n}'
        endpoint = TARGET | {
            'company': company,
            'alias': host,
            'host': host,
            'host_id': 'ssh-ed25519 ' + chr(65 + n) * 68,
        }
        key = service.register_box(target=endpoint, policy=POLICY, personal={}, until=END + timedelta(hours=1))
        agent = AGENT | {'state': 'idle', 'can_assign': True, 'can_answer': False, 'account': f'{company}-agent'}
        service.refresh_box(key, [agent])
        targets.append({'box': key, **endpoint, **agent})
    return service, *targets


def enable(service, target, **changes):
    return service.enable_feedback(**(SOURCE | {'target': target, 'until': END, 'actor': OWNER} | changes))


def test_one_review_per_scope_after_restart(coverage, cli_env):
    service, target, second, other = coverage
    key = enable(service, target)
    assert key and enable(service, target) == key
    assert not enable(service, second)
    assert not enable(service, second, repo='ACME/Payments')
    assert service.claim_review(key, **EVENT)
    with connect(cli_env.url) as conn:
        service = ConsoleService(conn, box=None, now=lambda: NOW)
        assert not service.claim_review(key, **EVENT)
        assert not service.claim_review(key, **(EVENT | {'event': 'e2'}))
        assert service.claim_review(key, **(EVENT | {'event': 'e3', 'head': 'b' * 40}))
        assert not service.claim_review(key, **(EVENT | {'event': 'e4'}))
        assert service.rows('select head from console_review where current_head') == [{'head': 'b' * 40}]
        assert len(service.rows('select * from console_review_event')) == 4
        assert service.claim_review(enable(service, other), **EVENT)
        assert service.claim_review(enable(service, target, repo='acme/web'), **EVENT)
        assert service.claim_review(enable(service, target, provider='forge.example'), **EVENT)


def test_reuse_existing_and_pause(coverage):
    service, target, second, _ = coverage
    existing = enable(service, target, existing=True)
    assert existing and not service.claim_review(existing, **EVENT)
    assert not enable(service, second)
    key = enable(service, target, repo='acme/catalog')
    assert not service.control_feedback(key, 'pause', actor={})
    assert service.control_feedback(key, 'pause', actor=OWNER)
    assert not service.claim_review(key, **EVENT)
    assert service.control_feedback(key, 'resume', actor=OWNER)
    assert service.claim_review(key, **EVENT)
    assert service.control_feedback(key, 'remove', actor=OWNER)
    assert not service.claim_review(key, **EVENT)
    assert not service.rows('select * from console_review')


@pytest.mark.parametrize(
    'change',
    [
        {'existing': None},
        {'existing': 0},
        {'account': 'a\nb'},
        {'account': ''},
        {'provider': 'https://github.com'},
        {'repo': '../repo'},
        {'repo': 'acme'},
        {'repo': 'acme/../repo'},
        {'actor': {}},
        {'until': NOW},
    ],
)
def test_invalid_scope(coverage, change):
    service, target, _, _ = coverage
    assert not enable(service, target, **change)
    assert not service.rows('select * from console_coverage')


@pytest.mark.parametrize(
    'change',
    [
        {'pr': True},
        {'pr': 0},
        {'event': 'e\n'},
        {'head': 'a' * 39},
        {'source': None},
        {'source': SOURCE | {'account': 'other'}},
        {'source': SOURCE | {'repo': 'acme/other'}},
        {'source': SOURCE | {'provider': 'other.invalid'}},
        {'source': SOURCE | {'existing': True}},
    ],
)
def test_invalid_event_or_unverified_scope(coverage, change):
    service, target, _, _ = coverage
    key = enable(service, target)
    assert not service.claim_review(key, **(EVENT | change))
    assert not service.rows('select * from console_review')


@pytest.mark.parametrize('change', ['revoke', 'expired', 'overdue', 'account', 'paused', 'failed', 'interrupted'])
def test_recheck_grants(coverage, change):
    service, target, _, _ = coverage
    key = enable(service, target)
    box = target['box']
    if change == 'revoke':
        service.revoke('acme')
    if change == 'expired':
        service.now = lambda: END
    if change == 'overdue':
        service.now = lambda: NOW + timedelta(minutes=3)
    if change == 'account':
        service.refresh_box(box, [target | {'account': 'other'}])
    if change == 'paused':
        service.control_box(box, 'pause')
    if change == 'interrupted':
        service._claim_read(box, False)
    if change == 'failed':
        service.read_box(box)
    assert not service.claim_review(key, **EVENT)
    if change in ('expired', 'revoke'):
        assert not service.rows('select * from console_coverage')


def test_simultaneous_notifications_claim_once(coverage, cli_env):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    service, target, _, _ = coverage
    key = enable(service, target)
    barrier = Barrier(2)

    def claim(event):
        with connect(cli_env.url) as conn:
            other = ConsoleService(conn, box=None, now=lambda: NOW)
            barrier.wait(timeout=5)
            return other.claim_review(key, pr=42, head='c' * 40, event=event, source=SOURCE)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, ['delivery-1', 'delivery-2'])) == [False, True]
    assert len(service.rows('select * from console_review')) == 1
    assert len(service.rows('select * from console_review_event')) == 2
