"""Small synthetic screens with a disposable box roster."""

import curses as c
from datetime import timedelta
from threading import Event
from unittest.mock import Mock

import pytest

from brain_dongle.console import ConsoleService
from brain_dongle.console.terminal import Console
from brain_dongle.db import connect
from tests.test_console import NOW, grant
from tests.test_console_roster import AGENT, POLICY, TARGET, Peer
from tests.test_console_terminal import draw


@pytest.fixture
def live(db, monkeypatch):
    monkeypatch.setenv('NO_COLOR', '1')
    monkeypatch.setattr(c, 'endwin', lambda: None)
    peer = Peer()
    peer.response = {
        'status': 'ok',
        'agents': [AGENT, AGENT | {'pane_id': 'w1:p3', 'session': None, 'state': 'waiting', 'agent': 'Codex'}],
        'workspaces': [{'workspace_id': 'w1'}, {'workspace_id': 'w2'}],
        'tabs': [{'workspace_id': 'w1', 'tab_id': 'w1:t2'}, {'workspace_id': 'w1', 'tab_id': 'w1:t4'}],
        'panes': [
            {'workspace_id': 'w1', 'tab_id': 'w1:t2', 'pane_id': 'w1:p1'},
            {'workspace_id': 'w1', 'tab_id': 'w1:t2', 'pane_id': 'w1:p3'},
            {
                'workspace_id': 'w1',
                'tab_id': 'w1:t4',
                'pane_id': 'w1:p4',
                'progress': {'status': 'ok', 'integrated': 2, 'total': 5, 'reviews': 1, 'decisions': 0},
            },
        ],
    }
    peer.response['agents'][1].pop('session')
    service = ConsoleService(db, box=peer, now=lambda: NOW)
    return service


@pytest.fixture
def open_worker(cli_env):
    return lambda: connect(cli_env.url, connect_timeout=5)


def registered(service):
    key = service.register_box(
        target=TARGET, policy=POLICY | {'progress': True}, personal={}, until=NOW + timedelta(hours=1)
    )
    service.read_box(key)
    assert service.boxes()[0]['status'] == 'ok'
    return key


@pytest.mark.parametrize('size', [(80, 24), (48, 22)])
def test_projects_and_all_agents(live, open_worker, size):
    registered(live)
    grant(live)
    app = Console(Mock(), live, open_worker)
    assert app.tab == 1
    page = draw(app, *size)
    assert 'Projects' in page and 'w1' in page and 'w2' in page
    app.key('\n')
    detail = draw(app, *size)
    assert detail.index('w1:t2') < detail.index('w1:t4') and '2/5' in detail
    app.key('\x1b')
    app.key('p')
    page = draw(app, *size)
    assert page.index('Codex') < page.index('Claude')
    assert '1 waiting' in page
    app.key('3')
    assert 'acme-dev' in draw(app, *size)
    assert len(app.rows) == 2


@pytest.mark.parametrize('approve', [False, True])
def test_add_box(live, open_worker, monkeypatch, approve):
    app = Console(Mock(), live, open_worker)
    assert 'Add box' in draw(app, 48, 22)
    answers = iter(['acme-dev', 'acme', 'approve' if approve else 'no'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    app.key('a')
    assert len(live.box.reads) == int(approve)
    assert len(live.boxes()) == int(approve)
    if approve:
        assert app.tab == 1 and 'Projects' in draw(app, 48, 22)


@pytest.mark.parametrize('stale', [False, True])
def test_manual_login_rechecks_selection(live, open_worker, stale, monkeypatch):
    key = registered(live)
    login = Mock(return_value=True)
    monkeypatch.setattr(live, 'open_agent', login)
    app = Console(Mock(), live, open_worker)
    app.key('p')
    app.key(c.KEY_END)
    app.key('\n')
    assert 'Herdr' in draw(app, 48, 22)
    app.key('\t')
    if stale:
        live.control_box(key, 'pause')
    app.key('\n')
    if stale:
        login.assert_not_called()
    else:
        login.assert_called_once_with(key, AGENT)


def test_slow_refresh_does_not_block_keys(live, open_worker, monkeypatch):
    registered(live)
    app = Console(Mock(), live, open_worker)
    started, release = Event(), Event()

    def slow(*a, **kw):
        started.set()
        assert release.wait(5)
        return {'status': 'ok', 'agents': []}

    monkeypatch.setattr(live.box, 'roster', slow)
    try:
        app.key('r')
        assert started.wait(2)
        app.key('3')
        app.refresh()
        assert 'unknown' in draw(app)
        assert not app.agents
        app.key('1')
        assert app.tab == 0
    finally:
        release.set()
        for worker in app.workers.values():
            worker.join(5)


def test_pending_inbox_before_projects(live, open_worker):
    registered(live)
    grant(live)
    watch = live.watches()[0]
    live.observe(target=watch['target'], thread=watch['thread'], check='failed', draft='Inspect this failure.')
    app = Console(Mock(), live, open_worker)
    assert app.tab == 0 and 'Inspect this failure' in draw(app)
    app.key('2')
    assert 'Inbox (1)' in draw(app)
    app.key('1')
    assert app.current and app.current['draft'] == 'Inspect this failure.'


def test_due_read_only_after_interval(live, open_worker):
    registered(live)
    app = Console(Mock(), live, open_worker)
    app.refresh_boxes(scheduled=True)
    assert not app.workers
    live.now = lambda: NOW + timedelta(seconds=61)
    app.refresh()
    assert not app.agents
    app.refresh_boxes(scheduled=True)
    for worker in app.workers.values():
        worker.join(5)
    app.refresh()
    assert len(live.box.reads) == 2 and len(app.agents) == 2


def test_interactive_setup_opens_console_only_after_approval(cli_env, monkeypatch):
    from brain_dongle import cli

    peer = Peer()
    monkeypatch.setattr('brain_dongle.commands.console.SSHBox', lambda: peer)
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr('sys.stdout.isatty', lambda: True)
    launch = Mock()
    monkeypatch.setattr('brain_dongle.console.terminal.run', launch)
    answers = iter(['acme', 'no', 'acme', 'approve'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    for count in (0, 1):
        assert cli.main(['console', 'setup', 'acme-dev']) == 0
        assert launch.call_count == count


@pytest.mark.parametrize('setup', [False, True])
def test_refresh_reuses_configured_database_credentials(cli_env, monkeypatch, capsys, setup):
    """Even a trust-only test cluster must catch a missing password on the second connection."""
    import psycopg
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from brain_dongle import cli

    peer = Peer()
    password = 'synthetic refresh credential'
    monkeypatch.setenv('BDONGLE_DATABASE_URL', make_conninfo(cli_env.url, password=password))
    monkeypatch.setenv('NO_COLOR', '1')
    monkeypatch.setattr('brain_dongle.commands.console.SSHBox', lambda: peer)
    answers = iter(['acme', 'approve'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    monkeypatch.setattr('sys.stdin.isatty', lambda: setup)
    monkeypatch.setattr('sys.stdout.isatty', lambda: setup)
    original_connect = psycopg.connect
    connections = []

    def authenticated(url, **kwargs):
        if conninfo_to_dict(url).get('password') != password:
            raise psycopg.OperationalError('missing synthetic credential')
        conn = original_connect(cli_env.url, **kwargs)
        connections.append(conn)
        return conn

    def refresh(main, *args):
        app = Console(Mock(), *args)
        app.key('r')
        for worker in app.workers.values():
            worker.join(5)
            assert not worker.is_alive()
        assert len(peer.reads) == 2
        assert connections[-1].closed and not app.service.conn.closed

    monkeypatch.setattr(psycopg, 'connect', authenticated)
    monkeypatch.setattr(c, 'wrapper', refresh)
    assert cli.main(['console', 'setup', 'acme-dev']) == 0
    if not setup:
        monkeypatch.setattr('sys.stdin.isatty', lambda: True)
        monkeypatch.setattr('sys.stdout.isatty', lambda: True)
        assert cli.main(['console']) == 0
    output = capsys.readouterr()
    assert password not in output.out + output.err + repr(peer.reads)
