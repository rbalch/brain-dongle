"""Personal Slack speaks for the configured decision owner only in a bound thread."""

import json
import logging
import re
from html import escape

import psycopg
from psycopg.types.json import Jsonb
from slack_sdk import WebClient

from brain_dongle import db, secrets, slack

from . import NOTICE, ConsoleService, phone_reviews, reviewable, usable, valid_text
from .requests import phone_allowed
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
    notify_questions(service, cfg)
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
        message = body.get('event', {}).get('type') == 'message'
        choice = body.get('type') == 'block_actions' and body['actions'][0]['action_id'].startswith('console_question_')
        review = body.get('type') == 'block_actions' and body['actions'][0]['action_id'] == 'console_review_post'
        command = message and explicit_start(body, cfg, auth.team_id)
        if message and not command and not plain_reply(body, cfg, auth.team_id):
            return
        with db.connect(cfg.database_url) as conn:
            service = ConsoleService(conn, box=SSHBox())
            if command:
                route_start(service, cfg, body, auth.team_id, auth.bot_user_id, command)
            elif review:
                phone_reviews.route(service, cfg, body, auth.team_id, auth.bot_user_id, False)
            elif message or choice:
                route_question(service, cfg, body, auth.team_id, auth.bot_user_id, message)
            elif mention:
                if (
                    body['team_id'] == auth.team_id
                    and not body.get('is_ext_shared_channel')
                    and body['event'].get('team', auth.team_id) == auth.team_id
                    and edit(service, cfg, body['event'], auth.team_id, auth.bot_user_id)
                ):
                    notify(service, cfg)
            else:
                click(service, cfg, body, auth.team_id, auth.bot_user_id)
    except (psycopg.Error, secrets.SecretsError, IndexError, *slack.FAILURES):
        return


def private_channel(cfg, personal):
    """Check current membership and access before disclosing any part of a question."""
    channel = personal['channel']
    if channel != cfg.slack_channel or tuple(cfg.slack_allowed_users) != (personal['user'],):
        return None
    keys = secrets.load(cfg)
    if not keys.slack_bot_token or not keys.slack_app_token:
        return None
    logger = logging.getLogger('brain_dongle.console.private_slack')
    logger.disabled = True
    web = WebClient(token=keys.slack_bot_token, timeout=slack.TIMEOUT, retry_handlers=[], logger=logger)
    auth = web.auth_test()
    bot = auth['user_id']
    scopes = {s.strip() for s in auth.headers.get('x-oauth-scopes', '').split(',')}
    if not (
        auth['team_id'] == personal['workspace']
        and bot
        and auth['bot_id']
        and {'groups:history', 'groups:read', 'chat:write'} <= scopes
    ):
        return None
    info = web.conversations_info(channel=channel)['channel']
    if not (
        info['id'] == channel
        and info['is_private'] is True
        and info['is_member'] is True
        and all(info[k] is False for k in ('is_shared', 'is_ext_shared', 'is_org_shared', 'is_archived'))
        and not info.get('is_pending_ext_shared')
        and not info.get('is_mpim')
        and not info.get('is_im')
    ):
        return None
    members = web.conversations_members(channel=channel, limit=3)
    if (
        bot == personal['user']
        or set(members['members']) != {bot, personal['user']}
        or members.get('response_metadata', {}).get('next_cursor')
    ):
        return None
    return web, bot, auth['bot_id']


def question_blocks(item):
    body = item['body']
    target = item['target']
    ref = f'question_{item["id"]}_{item["revision"]}'
    feedback = item['kind'] == 'feedback'
    title = 'Proposed feedback · Nothing posted' if feedback else 'Question'
    choices = ['Yes', 'No'] if feedback else body['choices']
    if not body.get('free_reply', True):
        action = 'Choose one button to send immediately. Typed replies are off.'
    elif feedback:
        action = 'Yes accepts the proposal. No rejects it. Your first reply requests changes. This cannot publish.'
    else:
        action = 'Your first plain thread reply or choice sends immediately to this agent.'
    parts = [
        f'{title} · {target["company"]} · {target["alias"]} · {target["agent"]} · {target["session"]}',
        body['text'],
        action + ' Slack may retain this thread after local expiry. Expires ' + item['expires'].isoformat(),
    ]
    if choices:
        parts.append('\n'.join(f'{i}. {text}' for i, text in enumerate(choices, 1)))
    result = []
    for i, part in enumerate(parts):
        text = escape(part, quote=False)
        if len(text) > 3000:
            return None
        result.append(
            {'type': 'section', 'block_id': f'{ref}_{i}', 'text': {'type': 'plain_text', 'text': text, 'emoji': False}}
        )
    if choices:
        result.append(
            {
                'type': 'actions',
                'block_id': ref,
                'elements': [
                    {
                        'type': 'button',
                        'action_id': f'console_question_{i}',
                        'value': f'{ref}_{i}',
                        'text': {'type': 'plain_text', 'text': str(i + 1)},
                    }
                    for i in range(len(choices))
                ],
            }
        )
    return result


def notify_questions(service, cfg, *, connected_only=False, workspace=None):
    if connected_only and (not workspace or len(cfg.slack_allowed_users) != 1):
        return
    destination = (
        {'workspace': workspace, 'channel': cfg.slack_channel, 'user': cfg.slack_allowed_users[0]}
        if connected_only
        else {}
    )
    service.purge()
    items = service.rows(
        """select r.*,b.personal,v.state as review_state from console_request r join console_box b on b.id=r.box
        left join console_review v on v.proposal=r.id and v.current_head
        where r.kind in ('answer','feedback') and r.expires>%s and b.state='active'
        and b.policy->>'phone' in ('alert','review') and b.personal->>'channel'=%s
        and (not %s or (b.policy @> '{"connected":true}' and b.personal=%s
            and b.status='ok' and b.due>%s and b.expires>%s))
        and ((r.state='pending' and r.phone_state is null and r.prompt is null)
            or (r.prompt is not null and r.phone_state<>r.state)
            or (r.phone_review is not null and r.state='received'
                and v.state in ('accepted','post_unknown','posted') and r.phone_review->>'stage'<>v.state))""",
        (service.now(), cfg.slack_channel, connected_only, Jsonb(destination), service.now(), service.now()),
    )
    for previous in items:
        try:
            personal = previous['personal']
            checked = private_channel(cfg, personal)
            if not checked:
                continue
            client, bot, _ = checked
            if previous['state'] != 'pending':
                if (
                    previous['phone_review']
                    and previous['state'] == 'received'
                    and previous['review_state'] in ('accepted', 'posted', 'post_unknown')
                ):
                    phone_reviews.update(service, previous, checked)
                else:
                    finish_phone(service, client, bot, previous)
                continue
            with service.conn.transaction():
                item = service._pending(previous['id'], previous['revision'])
                if not item or item['phone_state'] or item['prompt']:
                    continue
                box, _ = service._live(item)
                if (
                    not box
                    or box['personal'] != personal
                    or box['policy']['phone'] == 'off'
                    or (connected_only and not box['policy'].get('connected'))
                ):
                    continue
                content = question_blocks(item) if phone_allowed(box) else None
                service.conn.execute(
                    "update console_request set phone_state='pending',phone_bot=%s where id=%s",
                    (bot, item['id']),
                )
            if service.now() >= item['expires']:
                continue
            extras = {'blocks': content} if content else {}
            result = client.chat_postMessage(
                channel=cfg.slack_channel,
                text=NOTICE,
                mrkdwn=False,
                parse='none',
                link_names=False,
                unfurl_links=False,
                unfurl_media=False,
                **extras,
            )
            if content and result['channel'] == cfg.slack_channel and STAMP.fullmatch(result['ts']):
                bound = service.bind_prompt(
                    item['id'], item['revision'], **personal, thread=result['ts'], message=result['ts']
                )
                if bound and previous['review_state'] == 'proposed' and box['policy'].get('phone_posts') is True:
                    phone_reviews.bind(service, item, box, checked, result['ts'], content)
        except (secrets.SecretsError, *slack.FAILURES):
            continue


def finish_phone(service, client, bot, item):
    if item['phone_bot'] != bot or item['expires'] <= service.now():
        return
    prompt = item['prompt']
    if not prompt or prompt != item['personal'] | {'thread': prompt['thread'], 'message': prompt['thread']}:
        return
    state = item['state']
    changed = service.conn.execute(
        """update console_request r set phone_state=%s from console_box b
        where r.id=%s and r.state=%s and r.phone_state=%s and r.prompt=%s and r.box=b.id
        and b.personal=%s and b.state='active' and b.expires>%s and r.expires>%s
        and b.policy @> '{"phone":"review","archive":true,"audience":true}'""",
        (
            state,
            item['id'],
            state,
            item['phone_state'],
            Jsonb(prompt),
            Jsonb(item['personal']),
            service.now(),
            service.now(),
        ),
    )
    if changed.rowcount:
        title = {
            'received': 'Agent confirmed receipt.',
            'unknown': 'Outcome unknown. Check the console.',
            'replaced': 'Question replaced.',
        }.get(state, 'Question closed.')
        client.chat_update(channel=item['personal']['channel'], ts=item['prompt']['thread'], text=title, blocks=[])


def plain_reply(body, cfg, team):
    event = body['event']
    return (
        body['type'] == 'event_callback'
        and body['team_id'] == team == event.get('team', team)
        and not body.get('is_ext_shared_channel')
        and event['channel'] == cfg.slack_channel
        and event.get('channel_type') == 'group'
        and isinstance(event.get('user'), str)
        and event['user']
        and not {'subtype', 'edited', 'bot_id', 'bot_profile', 'files', 'attachments', 'app_id'}.intersection(event)
        and STAMP.fullmatch(event.get('thread_ts', ''))
        and STAMP.fullmatch(event['ts'])
        and event['ts'] > event['thread_ts']
        and valid_text(event['text'])
        and '<@' not in event['text']
    )


def same_blocks(actual, expected):
    """Slack can add presentation fields. Check every displayed label, question and action."""
    if not isinstance(actual, list) or len(actual) != len(expected):
        return False
    for a, b in zip(actual, expected, strict=True):
        if a['type'] != b['type'] or a['block_id'] != b['block_id']:
            return False
        if b['type'] == 'section':
            if (
                a['text']['type'] != 'plain_text'
                or a['text']['text'] != b['text']['text']
                or a.keys() & {'fields', 'accessory'}
            ):
                return False
        else:
            for left, right in zip(a['elements'], b['elements'], strict=True):
                if (
                    left['text']['type'] != 'plain_text'
                    or left['text']['text'] != right['text']['text']
                    or any(left[k] != right[k] for k in ('action_id', 'type', 'value'))
                ):
                    return False
    return True


def route_question(service, cfg, body, team, bot, message):
    if message:
        event = body['event']
        user, root = event['user'], event['thread_ts']
    else:
        msg, container = body['message'], body['container']
        if not (
            len(body['actions']) == 1
            and body['team']['id'] == team == body['user']['team_id']
            and body['channel']['id'] == cfg.slack_channel == container['channel_id']
            and container['type'] == 'message'
            and container['message_ts'] == msg['ts']
            and container.get('thread_ts', msg['ts']) == msg.get('thread_ts', msg['ts']) == msg['ts']
            and msg['user'] == bot
            and msg['app_id'] == body['api_app_id']
        ):
            return
        user, root = body['user']['id'], msg['ts']
    personal = {'workspace': team, 'channel': cfg.slack_channel, 'user': user}
    actor = personal | {'thread': root, 'message': root}
    rows = service.rows(
        """select * from console_request where prompt=%s and state='pending'
        and phone_state='pending' and phone_bot=%s and expires>%s""",
        (Jsonb(actor), bot, service.now()),
    )
    if not rows:
        if message:
            phone_reviews.route(service, cfg, body, team, bot, True)
        return
    item = rows[0]
    box, _ = service._live(item)
    if not box or not phone_allowed(box) or box['personal'] != personal:
        return
    checked = private_channel(cfg, personal)
    if not checked or checked[1] != bot:
        return
    client, _, bot_id = checked
    history = client.conversations_history(channel=cfg.slack_channel, oldest=root, latest=root, inclusive=True, limit=1)
    [parent] = history['messages']
    blocks = question_blocks(item)
    if not (
        blocks
        and parent['user'] == bot
        and parent['bot_id'] == bot_id
        and parent['app_id'] == body['api_app_id']
        and parent['ts'] == root
        and 'edited' not in parent
        and same_blocks(parent['blocks'], blocks)
    ):
        return
    if message:
        if not item['body'].get('free_reply', True):
            return
        text = event['text'].replace('&lt;', '<').replace('&gt;', '>').replace('&amp;', '&')
    else:
        action = body['actions'][0]
        buttons = blocks[-1]
        if buttons['type'] != 'actions' or action['block_id'] != buttons['block_id']:
            return
        matches = [
            i
            for i, b in enumerate(buttons['elements'])
            if all(action[k] == b[k] for k in ('type', 'action_id', 'value'))
        ]
        if len(matches) != 1:
            return
        choices = item['body'].get('choices', ['Yes', 'No'])
        text = choices[matches[0]]
    if service.answer(item['id'], item['revision'], actor=actor, text=text):
        notify_questions(service, cfg)


def start_plan(service, key, **kwargs):
    from .launch import start

    return start(service, key, **kwargs)


def explicit_start(body, cfg, team):
    event = body['event']
    return (
        body['type'] == 'event_callback'
        and body['team_id'] == team == event.get('team', team)
        and not body.get('is_ext_shared_channel')
        and event['channel'] == cfg.slack_channel
        and event.get('channel_type') == 'group'
        and tuple(cfg.slack_allowed_users) == (event.get('user'),)
        and not {
            'thread_ts',
            'subtype',
            'edited',
            'bot_id',
            'bot_profile',
            'files',
            'attachments',
            'app_id',
        }.intersection(event)
        and STAMP.fullmatch(event['ts'])
        and valid_text(event['text'])
        and re.fullmatch(
            r'start ([a-zA-Z0-9][a-zA-Z0-9_.-]{0,252}) ([a-zA-Z0-9_][a-zA-Z0-9_.-]{0,254}) (.+)',
            event['text'],
            re.DOTALL,
        )
    )


def route_start(service, cfg, body, team, bot, command):
    from datetime import timedelta
    from uuid import uuid4

    from .connected import WARNING
    from .starts import outcome

    alias, project, goal = command.groups()
    event = body['event']
    stamp = event['ts']
    personal = {'workspace': team, 'channel': cfg.slack_channel, 'user': event['user']}

    def allowed():
        rows = [
            r
            for r in service.boxes()
            if r['target']['alias'] == alias
            and r['state'] == 'active'
            and r['personal'] == personal
            and r['policy'].get('connected')
            and phone_allowed(r)
            and r['policy'].get('phone_since', float('inf')) <= float(stamp)
        ]
        if len(rows) == 1 and 0 <= service.now().timestamp() - float(stamp) < 60:
            return rows[0]['id']
        return None

    key = allowed()
    if not key:
        return
    checked = private_channel(cfg, personal)
    if not checked or checked[1] != bot:
        return
    web = checked[0]
    [record] = web.conversations_history(
        channel=cfg.slack_channel, oldest=stamp, latest=stamp, inclusive=True, limit=1
    )['messages']
    if any(record.get(k) != event[k] for k in ('ts', 'text', 'user')) or any(
        k in record for k in ('edited', 'subtype', 'files', 'attachments', 'bot_id', 'thread_ts')
    ):
        return
    with service.conn.transaction():
        if key != allowed():
            return
        service.conn.execute('delete from console_start_message where expires<=%s', (service.now(),))
        if not service.conn.execute(
            'insert into console_start_message(box,stamp,expires) values (%s,%s,%s) on conflict do nothing',
            (key, stamp, service.now() + timedelta(minutes=1)),
        ).rowcount:
            return
    text = goal.replace('&lt;', '<').replace('&gt;', '>').replace('&amp;', '&')
    result = start_plan(service, key, actor=personal, project=project, goal=text, request_id=uuid4())
    if key == allowed() and private_channel(cfg, personal):
        web.chat_postMessage(
            channel=cfg.slack_channel,
            thread_ts=stamp,
            text=outcome(result) + ' ' + WARNING,
            mrkdwn=False,
            parse='none',
            link_names=False,
            unfurl_links=False,
            unfurl_media=False,
        )
