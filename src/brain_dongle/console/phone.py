"""Personal Slack speaks for the configured decision owner only in a bound thread."""

import json
import logging
import re
from html import escape

import psycopg
from slack_sdk import WebClient

from brain_dongle import db, secrets, slack

from . import NOTICE, ConsoleService, reviewable, usable, valid_text
from .ssh import SSHBox

BUTTONS = ('approve', 'deny', 'later')
REFERENCE = r'([1-9][0-9]{0,17})\.([1-9][0-9]{0,8})'
STAMP = re.compile(r'[0-9]{10}\.[0-9]{6}')


def permitted(item):
    return reviewable(item) and item['policy'].get('archive') is True and item['policy'].get('audience') is True


def due(item, cfg):
    return (
        usable(item)
        and item['policy']['phone'] != 'off'
        and item['personal']['channel'] == cfg.slack_channel
        and item['state'] in ('pending', 'manual')
        and item['notified'] < item['revision']
    )


def blocks(item):
    if not permitted(item) or not valid_text(item['draft']):
        return None
    reference = f'{item["id"]}.{item["revision"]}'
    label = 'Slack reply' if item['kind'] == 'reply' else item['evidence'].get('operation', 'Agent')
    parts = [
        f'{label} · Revision {item["revision"]} · Expires {item["expires"].isoformat()}',
        'Target\n' + json.dumps(item['target'], sort_keys=True),
    ]
    if item['thread']:
        parts.append('Company thread\n' + json.dumps(item['thread'], sort_keys=True))
    parts.extend(
        [
            'Evidence\n' + json.dumps(item['evidence'], sort_keys=True),
            'Exact draft\n' + item['draft'],
            f'To revise, reply here with a mention of this bot followed by edit {reference} and the full replacement.',
        ]
    )
    texts = [escape(part, quote=False) for part in parts]
    if any(len(t) > 3000 for t in texts):
        return None
    buttons = [
        {
            'type': 'button',
            'text': {'type': 'plain_text', 'text': action.title()},
            'action_id': 'console_' + action,
            'value': f'{reference}.{action}',
        }
        for action in BUTTONS
    ]
    return [
        *({'type': 'section', 'text': {'type': 'plain_text', 'text': t, 'emoji': False}} for t in texts),
        {'type': 'actions', 'block_id': 'console_' + reference, 'elements': buttons},
    ]


def notify(service, cfg):
    """Reserve each notice before the call. A missing receipt leaves review local."""
    pending = [item for item in service.inbox() if due(item, cfg)]
    if not pending:
        return
    try:
        token = secrets.load(cfg).slack_bot_token
        if not token:
            return
        logger = logging.getLogger('brain_dongle.console.private_slack')
        logger.disabled = True
        client = WebClient(token=token, timeout=slack.TIMEOUT, retry_handlers=[], logger=logger)
        team = client.auth_test()['team_id']
    except (secrets.SecretsError, *slack.FAILURES):
        return
    for previous in pending:
        with service.conn.transaction():
            item = service._current(previous['id'], previous['revision'])
            if not due(item, cfg) or item['personal']['workspace'] != team:
                continue
            service.conn.execute('update console_item set notified=revision where id=%s', (item['id'],))
        content = blocks(item)
        extras = {}
        if content:
            extras['blocks'] = content
            if item['root']:
                extras['thread_ts'] = item['root']
        if service.now() >= item['expires']:
            continue
        try:
            response = client.chat_postMessage(
                channel=cfg.slack_channel,
                text=NOTICE,
                mrkdwn=False,
                parse='none',
                link_names=False,
                unfurl_links=False,
                unfurl_media=False,
                **extras,
            )
            if not content or response['channel'] != cfg.slack_channel or not STAMP.fullmatch(response['ts']):
                continue
            ts = response['ts']
        except slack.FAILURES:
            continue
        service.bind_prompt(item['id'], item['revision'], **item['personal'], thread=item['root'] or ts, message=ts)


def click(service, cfg, body, team, bot):
    """Bolt supplies team and bot from auth.test. Require consistent envelope and action fields."""
    if body.get('type') != 'block_actions' or len(body['actions']) != 1:
        return False
    button = body['actions'][0]
    match = re.fullmatch(REFERENCE + r'\.(' + '|'.join(BUTTONS) + ')', button['value'])
    if not match:
        return False
    key, revision, action = match.groups()
    msg = body['message']
    container = body['container']
    channel = body['channel']['id']
    root = msg.get('thread_ts', msg['ts'])
    if not (
        body['team']['id'] == team == body['user']['team_id']
        and channel == cfg.slack_channel == container['channel_id']
        and container['type'] == 'message'
        and container['message_ts'] == msg['ts']
        and container.get('thread_ts', root) == root
        and msg['user'] == bot
        and msg['app_id'] == body['api_app_id']
        and button['type'] == 'button'
        and button['action_id'] == 'console_' + action
        and button['block_id'] == f'console_{key}.{revision}'
    ):
        return False
    actor = {'workspace': team, 'channel': channel, 'user': body['user']['id'], 'thread': root, 'message': msg['ts']}
    return permitted(service.detail(int(key))) and service.decide(int(key), int(revision), action, actor=actor)


def edit(service, cfg, event, team, bot):
    match = re.fullmatch(r'<@' + re.escape(bot) + r'> edit ' + REFERENCE + r' (.+)', event['text'], re.DOTALL)
    if not match or event.get('subtype') or event.get('bot_id') or event.get('channel') != cfg.slack_channel:
        return False
    key, revision, text = match.groups()
    item = service.detail(int(key))
    if not (permitted(item) and item['prompt'] and STAMP.fullmatch(event['ts']) and event['ts'] > item['prompt']):
        return False
    actor = {
        'workspace': team,
        'channel': event['channel'],
        'user': event['user'],
        'thread': event['thread_ts'],
        'message': item['prompt'],
    }
    text = text.replace('&lt;', '<').replace('&gt;', '>').replace('&amp;', '&')
    return service.decide(int(key), int(revision), 'edit', actor=actor, text=text)


def receive(cfg, request, *, mention=False):
    """Accept only authenticated Socket Mode traffic. Never pass payloads to a logger."""
    auth = request.context.authorize_result
    if request.mode != 'socket_mode' or not auth or not auth.team_id or not auth.bot_user_id:
        return
    body = request.body
    try:
        with db.connect(cfg.database_url) as conn:
            service = ConsoleService(conn, box=SSHBox())
            if mention:
                if (
                    body['team_id'] == auth.team_id
                    and not body.get('is_ext_shared_channel')
                    and body['event'].get('team', auth.team_id) == auth.team_id
                    and edit(service, cfg, body['event'], auth.team_id, auth.bot_user_id)
                ):
                    notify(service, cfg)
            else:
                click(service, cfg, body, auth.team_id, auth.bot_user_id)
    except (psycopg.Error, IndexError, *slack.FAILURES):
        return
