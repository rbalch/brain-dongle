"""Console review controls never infer approval from selecting a draft."""

from unittest.mock import Mock

import pytest

from brain_dongle.console import review_menu as menu
from tests.test_console import NOW, OWNER
from tests.test_console_connected import CLIENT
from tests.test_console_roster import TARGET

TARGET_AGENT = TARGET | CLIENT | {'box': 1, 'mode': 'plan', 'workspace_id': 'w1', 'tab_id': 'w1:t1'}
REVIEW = {
    'company': 'acme',
    'provider': 'github.com',
    'account': 'reviewer',
    'repo': 'acme/app',
    'target': TARGET_AGENT,
    'pr': 42,
    'head': 'a' * 40,
    'text': 'Check the retry limit',
    'coverage': 5,
    'url': 'https://github.com/acme/app/pull/42',
    'state': 'accepted',
    'expires': NOW,
    'receipt': None,
}


def test_coverage_needs_preview_then_grant(monkeypatch, capsys):
    service = Mock()
    row = {
        'id': 1,
        'target': TARGET,
        'entry': 'box',
        'company': 'acme',
        'roster': [TARGET_AGENT],
        'policy': {'connected': True},
        'status': 'ok',
        'state': 'active',
        'layout': {'workspaces': [{'workspace_id': 'w1'}, {'workspace_id': 'w2'}], 'panes': []},
    }
    service.boxes.return_value = [row]
    service.feedback_coverage.return_value = []
    service.feedback_preview.return_value = REVIEW | {'status': 'available', 'rules': 'Use local rules'}
    answers = iter(['preview', 'no', 'preview', 'approve all'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    menu.review_menu(service, row)
    service.grant_feedback.assert_not_called()
    out = capsys.readouterr().out
    assert all(label in out for label in ('acme/app', 'reviewer', 'Use local rules', 'Billing', 'w2'))
    menu.review_menu(service, row)
    service.grant_feedback.assert_called_once_with(service.feedback_preview.return_value, actor=OWNER)


@pytest.mark.parametrize('action', ['', 'yes', 'post'])
def test_post_needs_exact_separate_action(monkeypatch, capsys, action):
    svc = Mock()
    svc.review_post.return_value = REVIEW
    svc.approve_post.return_value = 'posted'
    monkeypatch.setattr('builtins.input', lambda prompt: action)
    menu.post_review(svc, REVIEW)
    out = capsys.readouterr().out
    assert all(REVIEW[k] in out for k in ('text', 'head', 'url', 'account'))
    if action == 'post':
        svc.approve_post.assert_called_once_with(REVIEW, actor=OWNER)
    else:
        svc.approve_post.assert_not_called()


def test_changed_draft_needs_new_review():
    svc = Mock()
    svc.review_post.return_value = REVIEW | {'text': 'New wording'}
    menu.post_review(svc, REVIEW)
    svc.approve_post.assert_not_called()


def test_inbox_shows_only_actionable_posts(monkeypatch):
    from brain_dongle.console import actions

    svc = Mock()
    svc.review_evidence.return_value = [
        REVIEW,
        REVIEW | {'state': 'posted', 'receipt': 'url'},
        REVIEW | {'state': 'received'},
    ]
    assert [item['state'] for item in actions.reviews(svc)] == ['pending', 'posted']
    pending, posted = actions.reviews(svc)
    assert not actions.options(pending, False)
    assert actions.options(pending, True) == ['review post']
    assert actions.options(posted, True) == ['follow up']
    assert not actions.options(posted | {'current_head': False}, True)


def test_coverage_shows_outcomes_only_for_selected_box(monkeypatch, capsys):
    service = Mock()
    grant = REVIEW | {'id': 5, 'status': 'ok', 'rules': ''}
    service.feedback_coverage.return_value = [grant, grant | {'id': 6, 'target': TARGET_AGENT | {'box': 2}}]
    service.review_evidence.return_value = [
        REVIEW | {'state': 'unsupported'},
        REVIEW | {'coverage': 6, 'pr': 43, 'state': 'unknown'},
    ]
    monkeypatch.setattr('builtins.input', lambda prompt: '')
    menu.review_menu(service, {'entry': 'box', 'id': 1})
    out = capsys.readouterr().out
    assert 'PR 42' in out and REVIEW['head'] in out and 'unsupported' in out
    assert 'PR 43' not in out and REVIEW['text'] not in out
