"""The Slack bot: answers `status` and `help` for allowed users in the configured channel.

The console checks decision ownership separately. Thread edits never approve work.
"""

import logging
import re
import sys
from collections.abc import Callable
from typing import Any

from slack_bolt import App

from brain_dongle import db, slack
from brain_dongle.commands import status
from brain_dongle.config import Config
from brain_dongle.console import phone

log = logging.getLogger(__name__)
MENTION = re.compile(r'<@[^>]*>')
HELP = 'I answer: status, help'
WORDS = ('status', 'help')


def command_word(text: str) -> str:
    """`status` or `help` when the first word after the mentions is one of them, else `other`."""
    words = MENTION.sub('', text).split()
    word = words[0].lower() if words else ''
    return word if word in WORDS else 'other'


def reply_for(cfg: Config, channel: str, user: str, text: str, status_lines: Callable[[], list[str]]) -> str | None:
    if channel != cfg.slack_channel or user not in cfg.slack_allowed_users:
        return None
    if command_word(text) != 'status':
        return HELP
    try:
        lines = status_lines()
    except Exception as exc:  # noqa: BLE001 -- report only the type and keep private status details out of logs
        log.error('status command failed')
        return f'status failed: {type(exc).__name__}'
    body = '\n'.join(lines).replace('```', "'''")
    return f'```\n{body}\n```'


def build_app(cfg: Config, bot_token: str, *, verify: bool = True) -> App:
    app = App(
        client=slack.client(bot_token),
        logger=slack.PRIVATE_LOGGER,
        token_verification_enabled=verify,
        process_before_response=not verify,
    )

    @app.error
    def on_error() -> None:
        log.error('Slack event failed')

    def status_lines() -> list[str]:
        with db.connect(cfg.database_url) as conn:
            return status.render(conn, cfg)

    @app.action(re.compile(r'^console_'))
    def on_decision(ack, request):
        ack()
        phone.receive(cfg, request)

    @app.event('message')
    def on_message(request) -> None:
        phone.receive(cfg, request)

    @app.event('app_mention')
    def on_mention(request, event: dict[str, Any], say: Callable[..., Any]) -> None:
        user, channel, text = str(event.get('user')), str(event.get('channel')), str(event.get('text', ''))
        if event.get('thread_ts') and re.match(r'^<@[^>]+> edit ', text):
            phone.receive(cfg, request, mention=True)
            return
        reply = reply_for(cfg, channel, user, text, status_lines)
        if reply is None:
            print(f'ignored {user} in {channel}', file=sys.stderr, flush=True)
            return
        say(text=reply, thread_ts=event.get('thread_ts') or event['ts'])
        print(f'answered {user} {command_word(text)}', file=sys.stderr, flush=True)

    return app
