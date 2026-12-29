from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from slack_bolt import BoltRequest
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk.errors import SlackApiError

from brain_dongle import cli, config, slackbot
from tests.conftest import CliEnv
from tests.fakeslack import FakeSlack

CHANNEL = 'CFAKE00001'
USER = 'UFAKEUSER1'
BOT = 'UFAKEBOT01'
FENCE = '```'


def make_cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str = '') -> config.Config:
    path = tmp_path / 'cfg.toml'
    path.write_text(f'slack_channel = "{CHANNEL}"\nslack_allowed_users = ["{USER}"]\n{extra}')
    monkeypatch.setenv('BDONGLE_CONFIG', str(path))
    return config.load()


def lines_of(*lines: str) -> tuple[Callable[[], list[str]], list[int]]:
    calls: list[int] = []

    def status_lines() -> list[str]:
        calls.append(1)
        return list(lines)

    return status_lines, calls


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> config.Config:
    monkeypatch.delenv('BDONGLE_DATABASE_URL', raising=False)
    return make_cfg(tmp_path, monkeypatch)


@pytest.mark.parametrize('text', [f'<@{BOT}> status', f'<@{BOT}>  STATUS please'])
def test_status_reply_is_a_code_block(cfg: config.Config, text: str) -> None:
    fn, calls = lines_of('cortex  last pull never', 'quiet nights in a row: 0')
    reply = slackbot.reply_for(cfg, CHANNEL, USER, text, fn)
    assert reply == f'{FENCE}\ncortex  last pull never\nquiet nights in a row: 0\n{FENCE}'
    assert calls


@pytest.mark.parametrize('text', [f'<@{BOT}> rm -rf /', f'<@{BOT}>', f'<@{BOT}> <@UFAKEUSER2>', ''])
def test_other_words_get_the_help_line(cfg: config.Config, text: str) -> None:
    fn, calls = lines_of('x')
    assert slackbot.reply_for(cfg, CHANNEL, USER, text, fn) == 'I answer: status, help'
    assert not calls


def test_help_word_gets_the_help_line(cfg: config.Config) -> None:
    fn, calls = lines_of('x')
    assert slackbot.reply_for(cfg, CHANNEL, USER, f'<@{BOT}> help', fn) == 'I answer: status, help'
    assert not calls


def test_unknown_user_and_channel_get_none(cfg: config.Config) -> None:
    fn, calls = lines_of('x')
    assert slackbot.reply_for(cfg, CHANNEL, 'UOTHER0001', f'<@{BOT}> status', fn) is None
    assert slackbot.reply_for(cfg, 'COTHER0001', USER, f'<@{BOT}> status', fn) is None
    assert not calls


def test_status_failure_names_only_the_type(cfg: config.Config, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level('DEBUG')

    def boom() -> list[str]:
        raise psycopg.OperationalError('secret detail')

    reply = slackbot.reply_for(cfg, CHANNEL, USER, f'<@{BOT}> status', boom)
    assert reply == 'status failed: OperationalError'
    assert 'secret detail' not in caplog.text
    assert 'secret detail' not in (reply or '')


def test_fence_in_a_status_line_cannot_close_the_block(cfg: config.Config) -> None:
    fn, _ = lines_of('a ``` b', 'c')
    reply = slackbot.reply_for(cfg, CHANNEL, USER, f'<@{BOT}> status', fn)
    assert reply is not None
    assert "a ''' b" in reply
    assert reply.count(FENCE) == 2


@pytest.mark.parametrize(
    ('text', 'word'),
    [(f'<@{BOT}> Status', 'status'), (f'<@{BOT}> HELP me', 'help'), (f'<@{BOT}> rm -rf /', 'other'), ('', 'other')],
)
def test_command_word(text: str, word: str) -> None:
    assert slackbot.command_word(text) == word


def event_body(
    text: str, *, user: str = USER, ts: str = '1700000001.000200', thread_ts: str | None = None
) -> dict[str, Any]:
    event = {'type': 'app_mention', 'user': user, 'text': text, 'ts': ts, 'channel': CHANNEL, 'event_ts': ts}
    if thread_ts is not None:
        event['thread_ts'] = thread_ts
    return {
        'token': 'synthetic',
        'team_id': 'TFAKE0001',
        'api_app_id': 'AFAKE0001',
        'type': 'event_callback',
        'event_id': 'EvFAKE0001',
        'event_time': 1700000001,
        'event': event,
    }


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSlack]:
    f = FakeSlack()
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    yield f
    f.close()


@pytest.fixture
def app_cfg(cli_env: CliEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> config.Config:
    return make_cfg(tmp_path, monkeypatch)


def posts(fake: FakeSlack) -> list[dict[str, Any]]:
    return [fields for method, fields, _ in fake.calls if method == 'chat.postMessage']


def test_app_replies_in_thread(app_cfg: config.Config, fake: FakeSlack, capfd: pytest.CaptureFixture[str]) -> None:
    app = slackbot.build_app(app_cfg, 'xoxb-synthetic', verify=False)
    response = app.dispatch(BoltRequest(body=event_body(f'<@{BOT}> status'), mode='socket_mode'))
    assert response.status == 200
    sent = posts(fake)
    assert len(sent) == 1
    assert sent[0]['channel'] == CHANNEL
    assert sent[0]['thread_ts'] == '1700000001.000200'
    assert sent[0]['text'].startswith(FENCE) and 'quiet nights in a row: 0' in sent[0]['text']
    assert 'answered UFAKEUSER1 status' in capfd.readouterr().err

    app.dispatch(BoltRequest(body=event_body(f'<@{BOT}> help', thread_ts='1700000000.000050'), mode='socket_mode'))
    assert posts(fake)[1]['thread_ts'] == '1700000000.000050'
    assert posts(fake)[1]['text'] == 'I answer: status, help'


def test_app_logs_the_word_not_the_text(
    app_cfg: config.Config, fake: FakeSlack, capfd: pytest.CaptureFixture[str]
) -> None:
    app = slackbot.build_app(app_cfg, 'xoxb-synthetic', verify=False)
    app.dispatch(BoltRequest(body=event_body(f'<@{BOT}> rm -rf /'), mode='socket_mode'))
    err = capfd.readouterr().err
    assert 'answered UFAKEUSER1 other' in err
    assert 'rm' not in err


def test_app_ignores_other_users(app_cfg: config.Config, fake: FakeSlack, capfd: pytest.CaptureFixture[str]) -> None:
    app = slackbot.build_app(app_cfg, 'xoxb-synthetic', verify=False)
    app.dispatch(BoltRequest(body=event_body(f'<@{BOT}> status', user='UOTHER0001'), mode='socket_mode'))
    assert posts(fake) == []
    assert 'ignored UOTHER0001 in CFAKE00001' in capfd.readouterr().err


def serve_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, secrets: str | None, config_text: str) -> None:
    monkeypatch.delenv('CREDENTIALS_DIRECTORY', raising=False)
    cfg_path = tmp_path / 'config.toml'
    body = config_text
    if secrets is not None:
        (tmp_path / 'secrets.toml').write_text(secrets)
        body += f'secrets_file = "{tmp_path}/secrets.toml"\n'
    cfg_path.write_text(body)
    monkeypatch.setenv('BDONGLE_CONFIG', str(cfg_path))
    monkeypatch.delenv('BDONGLE_SLACK_API_URL', raising=False)


GOOD_CFG = f'slack_channel = "{CHANNEL}"\nslack_allowed_users = ["{USER}"]\n'
BOTH = 'slack_bot_token = "xoxb-synthetic"\nslack_app_token = "xapp-synthetic"\n'


@pytest.mark.parametrize(
    ('secrets', 'config_text', 'message'),
    [
        (None, GOOD_CFG, 'bdongle slack: no slack_bot_token in secrets'),
        ('slack_bot_token = "xoxb-synthetic"\n', GOOD_CFG, 'bdongle slack: no slack_app_token in secrets'),
        (BOTH, f'slack_allowed_users = ["{USER}"]\n', 'bdongle slack: no slack_channel configured'),
        (BOTH, f'slack_channel = "{CHANNEL}"\n', 'bdongle slack: slack_allowed_users is empty'),
        ('not toml [', GOOD_CFG, 'bdongle slack: secrets file is not valid TOML'),
    ],
)
def test_serve_refuses_to_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    secrets: str | None,
    config_text: str,
    message: str,
) -> None:
    serve_env(tmp_path, monkeypatch, secrets, config_text)
    assert cli.main(['slack', 'serve']) == 1
    assert capsys.readouterr().err == message + '\n'


def test_serve_reports_only_the_slack_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve_env(tmp_path, monkeypatch, BOTH, GOOD_CFG)
    f = FakeSlack(error='invalid_auth')
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    try:
        assert cli.main(['slack', 'serve']) == 1
    finally:
        f.close()
    captured = capsys.readouterr()
    assert captured.err == 'bdongle slack: invalid_auth\n'
    assert 'xoxb' not in captured.err and 'xapp' not in captured.err


def test_any_status_exception_gets_a_reply_without_its_text(cfg: config.Config) -> None:
    def boom() -> list[str]:
        raise KeyError('secret detail')

    reply = slackbot.reply_for(cfg, CHANNEL, USER, f'<@{BOT}> status', boom)
    assert reply == 'status failed: KeyError'
    assert 'secret detail' not in (reply or '')


def test_serve_start_failure_reports_only_the_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve_env(tmp_path, monkeypatch, BOTH, GOOD_CFG)
    f = FakeSlack()
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)

    def start(self: object) -> None:
        raise SlackApiError('apps.connections.open failed: secret detail', {'ok': False, 'error': 'invalid_auth'})

    monkeypatch.setattr(SocketModeHandler, 'start', start)
    try:
        assert cli.main(['slack', 'serve']) == 1
    finally:
        f.close()
    assert capsys.readouterr().err == 'connected\nbdongle slack: invalid_auth\n'


def test_private_socket_frames_and_failures_stay_out_of_debug_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeSlack, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level('DEBUG')
    serve_env(tmp_path, monkeypatch, BOTH, GOOD_CFG)
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', fake.url)
    frames: list[str] = []

    def start(self: SocketModeHandler) -> None:
        try:
            monkeypatch.setattr(self.client, 'enqueue_message', frames.append)
            self.client._on_message('{"private":"synthetic frame"}')
            self.client._on_error(RuntimeError('synthetic socket failure'))
        finally:
            self.client.close()

    monkeypatch.setattr(SocketModeHandler, 'start', start)
    assert cli.main(['slack', 'serve']) == 0
    assert frames == ['{"private":"synthetic frame"}']
    assert 'synthetic frame' not in caplog.text
    assert 'synthetic socket failure' not in caplog.text


def test_private_events_and_errors_stay_out_of_debug_logs(
    cfg: config.Config, monkeypatch: pytest.MonkeyPatch, fake: FakeSlack, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level('DEBUG')
    app = slackbot.build_app(cfg, 'xoxb-synthetic', verify=False)
    seen: list[str] = []

    def fail(cfg: config.Config, request: BoltRequest) -> None:
        seen.append(request.body['event']['text'])
        raise RuntimeError('synthetic listener detail')

    monkeypatch.setattr(slackbot.phone, 'receive', fail)
    body = event_body('synthetic private message')
    body['event']['type'] = 'message'
    app.dispatch(BoltRequest(body=body, mode='socket_mode'))
    assert seen == ['synthetic private message']
    assert 'synthetic private message' not in caplog.text
    assert 'synthetic listener detail' not in caplog.text
    assert 'Slack event failed' in caplog.messages


def test_private_web_api_calls_stay_out_of_debug_logs(
    cfg: config.Config, fake: FakeSlack, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level('DEBUG')
    app = slackbot.build_app(cfg, 'xoxb-synthetic', verify=False)
    app.client.chat_postMessage(channel=CHANNEL, text='synthetic private answer')
    assert posts(fake)[0]['text'] == 'synthetic private answer'
    assert 'synthetic private answer' not in caplog.text
