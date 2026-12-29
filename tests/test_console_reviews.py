"""The fake box keeps all provider credentials, diffs and linked replies local."""

from datetime import timedelta
from uuid import uuid4

import pytest

from brain_dongle.console import ConsoleService
from brain_dongle.db import connect
from tests.test_console import NOW, OWNER
from tests.test_console_connected import Connected
from tests.test_console_roster import POLICY, TARGET

HEAD = 'a' * 40
TEXT = 'Please cover duplicate charges.'
SOURCE = {'provider': 'github.com', 'repo': 'acme/payments', 'account': 'acme-dev', 'repo_id': 23, 'rules_id': 'none'}
PR: dict = {'pr': 42, 'head': HEAD, 'events': ['pull:42:' + HEAD, 'comment:55']}


class Company(Connected):
    def __init__(self):
        super().__init__()
        self.source = SOURCE.copy()
        self.pulls = [PR.copy()]
        self.posts = []
        self.lost = set()
        self.calls = []
        self.client.update(mode='plan')
        self.response['panes'][0].update(branch='main', head='c' * 40)

    def provider(self, target, *, action, deadline, **data):
        self.calls.append(action)
        if action == 'dispatch':
            self.sent.append((target, data))
        if action == 'post':
            self.posts.append(data)
        if action in self.lost:
            raise TimeoutError
        result = {'status': 'ok', 'source': self.source, 'connection': target['connection']}
        if 'request_id' in data:
            result.update(pr=data['pr'], head=data['head'])
        if action == 'poll':
            result.update(pulls=self.pulls)
        if action in ('dispatch', 'receipt'):
            seen = any(isinstance(sent, tuple) and sent[1]['request_id'] == data['request_id'] for sent in self.sent)
            result.update(status='received' if seen else 'unknown', request_id=data['request_id'])
        if action in ('post', 'posted'):
            result.update(status='posted', receipt=123, request_id=data['request_id'])
        return result


@pytest.fixture
def repo(db):
    company = Company()
    service = ConsoleService(db, box=company, now=lambda: NOW)
    box = service.register_box(target=TARGET, policy=POLICY, personal={}, until=NOW + timedelta(hours=1))
    assert service.enable_clients(box, actor=OWNER, questions=True)
    assert service.read_box(box)
    target = {'box': box, **TARGET, **service.boxes()[0]['roster'][0]}
    return service, company, target


def activate(service, target):
    preview = service.feedback_preview(target)
    assert preview['status'] == 'available'
    key = service.grant_feedback(preview, actor=OWNER)
    assert key
    return key


def proposal(service, peer, target):
    key = activate(service, target)
    service.poll_feedback()
    peer.client['state'] = 'waiting'
    service.read_box(target['box'])
    moved = {'box': target['box'], **TARGET, **service.boxes()[0]['roster'][0]}
    prompt = moved | {'question': str(uuid4())}
    item = service.feedback(
        target=prompt,
        state='proposed',
        text=TEXT,
        until=NOW + timedelta(minutes=5),
        assignment=peer.sent[0][1]['request_id'],
    )
    assert item
    return key, item['id'], prompt


def test_reuse_dedupe_restart_and_same_number(repo, cli_env):
    service, peer, target = repo
    key = activate(service, target)
    assert service.feedback_preview(target)['status'] == 'covered'
    assert not peer.sent
    service.poll_feedback()
    peer.pulls[0]['events'] = ['comment:56']
    with connect(cli_env.url) as conn:
        other = ConsoleService(conn, box=peer, now=lambda: NOW)
        other.poll_feedback()
        [item] = other.review_evidence()
        assert item['state'] == 'received'
        assert set(item['events']) == {*PR['events'], 'comment:56'}
        assert len(peer.sent) == 1
        assert not peer.posts
        assert other.control_feedback(key, 'pause', actor=OWNER)
        peer.pulls = [dict(PR, head='b' * 40, events=['comment:60'])]
        other.poll_feedback()
        assert len(peer.sent) == 1
        assert other.control_feedback(key, 'resume', actor=OWNER)
        other.poll_feedback()
        assert len(peer.sent) == 2
        assert other.control_feedback(key, 'remove', actor=OWNER)
        assert not other.review_evidence()


def test_unverified_source_or_grant_cannot_send(repo):
    service, peer, target = repo
    preview = service.feedback_preview(target)
    assert not service.grant_feedback(preview, actor={})
    peer.source['account'] = 'other'
    assert not service.grant_feedback(preview, actor=OWNER)
    key = activate(service, target)
    peer.source['repo_id'] = 99
    service.poll_feedback(key)
    assert not peer.sent
    assert service.feedback_coverage()[0]['status'] == 'unknown'


def test_lost_receipt_follows_location_without_resend(repo):
    service, peer, target = repo
    key = activate(service, target)
    peer.lost = {'dispatch', 'receipt'}
    service.poll_feedback(key)
    assert service.review_evidence()[0]['state'] == 'unknown'
    peer.client['pane_id'] = peer.response['panes'][0]['pane_id'] = 'w1:p2'
    assert service.read_box(target['box'])
    peer.lost.clear()
    service.poll_feedback(key)
    assert len(peer.sent) == 1
    assert service.review_evidence()[0]['state'] == 'received'
    peer.client['connection'] = str(uuid4())
    service.read_box(target['box'])
    service.poll_feedback(key)
    assert service.feedback_coverage()[0]['status'] == 'unknown'


def test_new_head_retires_pending_proposal(repo):
    service, peer, target = repo
    key, request, _ = proposal(service, peer, target)
    peer.pulls = [dict(PR, head='b' * 40, events=['pull:42:' + 'b' * 40])]
    service.poll_feedback(key)
    assert not service.questions()
    assert not service.answer(request, 1, text='Yes', actor=OWNER)
    assert not service.review_post(key, 42, HEAD, TEXT)


def test_replaced_assignment_has_no_post_rights(repo):
    service, peer, target = repo
    key, request, prompt = proposal(service, peer, target)
    assert not service.feedback(
        target=prompt, state='proposed', text=TEXT, until=NOW + timedelta(minutes=5), assignment=str(uuid4())
    )
    assert not service.answer(request, 1, text='Yes', actor=OWNER)
    assert not service.review_post(key, 42, HEAD, TEXT)


def test_publish_needs_exact_separate_approval_and_receipt(repo):
    service, peer, target = repo
    key, request, _ = proposal(service, peer, target)
    assert not service.review_post(key, 42, HEAD, TEXT)
    assert service.answer(request, 1, text='Yes', actor=OWNER)
    assert not peer.posts
    assert not service.review_post(key, 42, HEAD, 'Edited')
    preview = service.review_post(key, 42, HEAD, TEXT)
    assert preview['proposal'] == request
    for field, value in [
        ('text', 'Edited'),
        ('head', 'b' * 40),
        ('account', 'other'),
        ('proposal', uuid4()),
        ('url', 'x'),
    ]:
        assert service.approve_post(preview | {field: value}, actor=OWNER) == 'changed'
    assert service.approve_post(preview, actor={}) == 'changed'
    assert not peer.posts
    peer.lost = {'post', 'posted'}
    assert service.approve_post(preview, actor=OWNER) == 'unknown'
    assert service.approve_post(preview, actor=OWNER) == 'changed'
    assert not service.review_evidence()[0]['receipt']
    peer.lost.clear()
    service.poll_feedback(key)
    [posted] = service.review_evidence()
    assert posted['state'] == 'posted'
    assert posted['receipt'] == 'https://github.com/acme/payments/pull/42#pullrequestreview-123'
    assert len(peer.posts) == 1
    peer.client['state'] = 'idle'
    service.read_box(target['box'])
    uid = uuid4()
    assert service.follow_up_review(key, 42, HEAD, 'Any updates?', request_id=uid, actor=OWNER)
    assert not service.follow_up_review(key, 42, HEAD, 'Any updates?', request_id=uid, actor=OWNER)
    assert len(peer.posts) == 1


@pytest.mark.parametrize('change', ['pause', 'remove', 'expired', 'failed'])
def test_unavailable_proposal_has_no_control(repo, change):
    service, peer, target = repo
    key, request, _ = proposal(service, peer, target)
    if change in ('pause', 'remove'):
        assert service.control_feedback(key, change, actor=OWNER)
    elif change == 'expired':
        service.now = lambda: NOW + timedelta(hours=1)
    else:
        peer.lost = {'poll'}
        service.poll_feedback()
    assert not service.questions()
    assert not service.answer(request, 1, text='Yes', actor=OWNER)
    assert not peer.posts


def test_discard_stale_proposal_after_provider_account_change(repo):
    service, peer, target = repo
    key, request, _ = proposal(service, peer, target)
    peer.lost = {'verify'}
    service.answer(request, 1, text='Yes', actor=OWNER)
    assert not service.review_post(key, 42, HEAD, TEXT)
    assert not peer.posts and len(peer.sent) == 1


def test_removal_and_new_opt_in_do_not_repeat_review(repo):
    service, peer, target = repo
    key = activate(service, target)
    service.poll_feedback()
    assert service.control_feedback(key, 'remove', actor=OWNER)
    assert activate(service, target) != key
    service.poll_feedback()
    assert len(peer.sent) == 1
    assert service.review_evidence()[0]['state'] == 'duplicate'


def test_competing_pollers_claim_one_revision(repo, cli_env):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    service, peer, target = repo
    key = activate(service, target)
    barrier = Barrier(2)

    def poll(_):
        with connect(cli_env.url) as conn:
            other = ConsoleService(conn, box=peer, now=lambda: NOW)
            barrier.wait(timeout=4)
            other.poll_feedback(key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(poll, range(2)))
    assert len(peer.sent) == 1
    assert service.review_evidence()[0]['state'] == 'received'


def test_ordinary_assignment_bound_by_client_is_still_a_draft(repo):
    service, peer, target = repo
    peer.client.update(
        state='waiting',
        prompt={
            'text': TEXT,
            'question': str(uuid4()),
            'assignment': str(uuid4()),
            'kind': 'feedback',
            'deadline': NOW.timestamp() + 60,
            'revision': 1,
        },
    )
    service.read_box(target['box'])
    [item] = service.questions()
    assert service.answer(item['id'], 1, text='Yes', actor=OWNER)
    assert not service.review_evidence() and not peer.posts


def test_four_repos_two_number_42_and_verified_reuse(repo):
    service, peer, target = repo
    original = peer.provider

    def provider(destination, **kwargs):
        n = destination['port']
        peer.source = SOURCE | {'repo': 'acme/project-' + str(n), 'repo_id': n}
        if n == 2224:
            raise FileNotFoundError
        return original(destination, **kwargs)

    peer.provider = provider
    projects = [target]
    for n in range(1, 4):
        endpoint = TARGET | {'alias': f'box{n}', 'port': 2222 + n, 'host_id': 'ssh-ed25519 ' + chr(65 + n) * 68}
        box = service.register_box(target=endpoint, policy=POLICY, personal={}, until=NOW + timedelta(minutes=30))
        service.enable_clients(box, actor=OWNER, questions=True)
        assert service.read_box(box)
        projects.append({'box': box, **endpoint, **service.boxes()[-1]['roster'][0]})
    activate(service, projects[0])
    assert service.feedback_preview(projects[0])['status'] == 'covered'
    activate(service, projects[1])
    assert service.feedback_preview(projects[2])['status'] == 'unsupported'
    assert service.feedback_preview(projects[3])['status'] == 'available'
    service.poll_feedback()
    assert {r['repo'] for r in service.review_evidence()} == {'acme/project-2222', 'acme/project-2223'}
    assert len(peer.sent) == 2


def test_linked_proposals_through_real_snapshot_and_revision(repo):
    service, peer, target = repo
    key = activate(service, target)
    service.poll_feedback()
    prompt = {
        'kind': 'feedback',
        'assignment': peer.sent[0][1]['request_id'],
        'question': str(uuid4()),
        'text': TEXT,
        'deadline': NOW.timestamp() + 60,
        'revision': 1,
    }
    peer.client.update(state='waiting', prompt=prompt)
    assert service.read_box(target['box'])
    [first] = service.questions()
    assert service.answer(first['id'], 1, actor=OWNER, text='Cover a retry.')
    assert not service.review_post(key, 42, HEAD, TEXT)
    prompt.update(question=str(uuid4()), text='Please cover one retry.')
    assert service.read_box(target['box'])
    [second] = service.questions()
    assert first['id'] != second['id']
    assert service.answer(second['id'], 1, actor=OWNER, text='Yes')
    assert not service.review_post(key, 42, HEAD, TEXT)
    assert service.review_post(key, 42, HEAD, prompt['text'])['proposal'] == second['id']


@pytest.mark.parametrize('action', ['pause', 'remove', 'pause_resume'])
def test_retire_between_claim_and_send_never_falls_back_to_ordinary_delivery(repo, cli_env, monkeypatch, action):
    service, peer, target = repo
    key, request, _ = proposal(service, peer, target)
    send = service._send

    def retire(*args, **kwargs):
        with connect(cli_env.url) as conn:
            other = ConsoleService(conn, box=peer, now=lambda: NOW)
            assert other.rows('select state from console_request where id=%s', (request,)) == [{'state': 'unknown'}]
            assert other.control_feedback(key, 'remove' if action == 'remove' else 'pause', actor=OWNER)
            if action == 'pause_resume':
                assert other.control_feedback(key, 'resume', actor=OWNER)
        return send(*args, **kwargs)

    monkeypatch.setattr(service, '_send', retire)
    service.answer(request, 1, text='Cover this case.', actor=OWNER)
    assert len(peer.sent) == 1
    assert service.rows('select state from console_request where id=%s', (request,)) == [{'state': 'changed'}]


@pytest.mark.parametrize('action', ['pause', 'remove'])
def test_retired_assignment_cannot_open_an_ordinary_proposal(repo, action):
    service, peer, target = repo
    key, _, prompt = proposal(service, peer, target)
    assert service.control_feedback(key, action, actor=OWNER)
    late = prompt | {'question': str(uuid4())}
    assert not service.feedback(
        target=late,
        state='proposed',
        text='Revised proposal',
        until=NOW + timedelta(minutes=1),
        assignment=peer.sent[0][1]['request_id'],
    )
    assert not service.assign(target=target, text='Reuse', actor=OWNER)
    assert not service.questions() and len(peer.sent) == 1


@pytest.mark.parametrize('change', ['account', 'repo', 'missing', 'pause', 'remove'])
def test_follow_up_rechecks_provider_and_coverage_at_dispatch(repo, monkeypatch, change):
    service, peer, target = repo
    key, request, _ = proposal(service, peer, target)
    assert service.answer(request, 1, text='Yes', actor=OWNER)
    assert service.approve_post(service.review_post(key, 42, HEAD, TEXT), actor=OWNER) == 'posted'
    peer.client['state'] = 'idle'
    service.read_box(target['box'])
    send = service._send

    def change_scope(*args, **kwargs):
        if change in ('pause', 'remove'):
            assert service.control_feedback(key, change, actor=OWNER)
        elif change == 'missing':
            peer.lost = {'verify'}
        elif change == 'repo':
            peer.source['repo'] = 'acme/other'
        else:
            peer.source['account'] = 'different'
        return send(*args, **kwargs)

    monkeypatch.setattr(service, '_send', change_scope)
    uid = uuid4()
    service.follow_up_review(key, 42, HEAD, 'Any updates?', request_id=uid, actor=OWNER)
    assert len(peer.sent) == 2 and len(peer.posts) == 1
    assert service.rows('select state from console_request where id=%s', (uid,)) == [{'state': 'changed'}]


def test_cannot_recover_review_answer_through_different_provider_account(repo, monkeypatch):
    service, peer, target = repo
    key, request, _ = proposal(service, peer, target)
    receipts = []

    def receipt(**kwargs):
        receipts.append(kwargs['request_id'])
        return 'received'

    monkeypatch.setattr(peer, 'deliver_connected', lambda **kwargs: 'unknown')
    monkeypatch.setattr(peer, 'check_receipt', receipt, raising=False)
    assert service.answer(request, 1, text='Yes', actor=OWNER)
    assert not service.review_post(key, 42, HEAD, TEXT)
    peer.source['account'] = 'other'
    assert not service.request_receipt(request)
    assert not receipts and not service.review_post(key, 42, HEAD, TEXT)
    peer.source['account'] = SOURCE['account']
    assert service.request_receipt(request)
    assert receipts == [str(request)]
    assert service.review_post(key, 42, HEAD, TEXT)['proposal'] == request
