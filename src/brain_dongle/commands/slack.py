"""`bdongle slack`: Slack tools. `check` proves the bot token and channel work."""

import argparse
import sys
from typing import Any

from brain_dongle import config, secrets, slack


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
