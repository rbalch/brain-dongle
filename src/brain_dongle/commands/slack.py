"""`bdongle slack`: Slack tools. `check` proves the bot token and channel work; `serve` runs the bot."""

import argparse
import sys
from typing import Any

from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_bolt.error import BoltError
from slack_sdk.errors import SlackApiError

from brain_dongle import config, secrets, slack, slackbot
from brain_dongle.console import worker


def _fail(message: str) -> int:
    print(f'bdongle slack: {message}', file=sys.stderr)
    return 1


def check(args: argparse.Namespace) -> int:
    cfg = config.load()
    try:
        token = secrets.load(cfg).slack_bot_token
        if token is None:
            return _fail('no slack_bot_token in secrets')
        if cfg.slack_channel is None:
            return _fail('no slack_channel configured')
        web = slack.client(token)
        who = slack.whoami(web)
        print(f'bot {who.user} ({who.user_id}) in {who.team}; channel {cfg.slack_channel}')
        if args.post is not None:
            ts = slack.post(web, cfg.slack_channel, args.post)
            print(f'posted to {cfg.slack_channel} at {ts}')
    except (secrets.SecretsError, slack.SlackError) as exc:
        return _fail(str(exc))
    return 0


def serve(args: argparse.Namespace) -> int:
    cfg = config.load()
    try:
        found = secrets.load(cfg)
    except secrets.SecretsError as exc:
        return _fail(str(exc))
    if found.slack_bot_token is None:
        return _fail('no slack_bot_token in secrets')
    if found.slack_app_token is None:
        return _fail('no slack_app_token in secrets')
    if cfg.slack_channel is None:
        return _fail('no slack_channel configured')
    if not cfg.slack_allowed_users:
        return _fail('slack_allowed_users is empty')
    try:
        app = slackbot.build_app(cfg, found.slack_bot_token)
        print('connected', file=sys.stderr, flush=True)
        handler = SocketModeHandler(app, found.slack_app_token, slack.PRIVATE_LOGGER)
        with worker.running(cfg, handler.client):
            handler.start()
    except (BoltError, *slack.FAILURES) as exc:
        # Bolt's own error text holds the auth.test response; report only the code or the type.
        cause = exc.__context__ if exc.__context__ is not None else exc
        short = slack.short_error(cause if isinstance(cause, SlackApiError) else exc)
        return _fail(short)
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('slack', help='Slack bot tools')

    def usage(_args: argparse.Namespace) -> int:
        parser.print_help()
        return 2

    parser.set_defaults(handler=usage)
    sub = parser.add_subparsers(dest='slack_command', metavar='<subcommand>')
    check_parser = sub.add_parser('check', help='show which bot and workspace the token belongs to')
    check_parser.add_argument('--post', metavar='TEXT', help='also post TEXT to the configured channel')
    check_parser.set_defaults(handler=check)
    serve_parser = sub.add_parser('serve', help='run the Slack bot (Socket Mode); answers status and help')
    serve_parser.set_defaults(handler=serve)
