"""Private Slack publication prompts stay on the original proposal until its expiry."""

import hashlib
import json
from html import escape
from uuid import uuid4

from psycopg.types.json import Jsonb

from . import NOTICE
from .binding import current
from .requests import phone_allowed
from .reviews import ThreadDecision, active


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def display(blocks):
    """Ignore Slack's added presentation fields, but bind every displayed section and action."""
    parts = []
    for block in blocks:
        if block['type'] == 'section' and not block.keys() & {'fields', 'accessory'}:
            parts.append([block['block_id'], block['text']['type'], block['text']['text']])
        elif block['type'] == 'actions':
            parts.append(
                [
                    block['block_id'],
                    [
                        [b['type'], b['action_id'], b['value'], b['text']['type'], b['text']['text']]
                        for b in block['elements']
                    ],
                ]
            )
        else:
            return None
    return digest(parts)


def history(web, channel, root, bot, bot_id):
    response = web.conversations_history(channel=channel, oldest=root, latest=root, inclusive=True, limit=1)
    if response.get('has_more') or response.get('response_metadata', {}).get('next_cursor'):
        return None
    [msg] = response['messages']
    if (
        msg['ts'] == root == msg.get('thread_ts', root)
        and msg['user'] == bot
        and msg['bot_id'] == bot_id
        and msg['app_id']
        and not msg.get('attachments')
    ):
        return msg
    return None


def scope(row, item):
    fields = (
        'coverage',
        'pr',
        'head',
        'proposal',
        'url',
        'target',
        'account',
        'company',
        'provider',
        'repo',
        'expires',
    )
    return digest(
        [[row[k] for k in fields], item['id'], item['revision'], item['target'], item['expires'], item['prompt']]
    )


def evidence(service, item):
    rows = [row for row in service.review_evidence() if row['proposal'] == item['id'] and row['current_head']]
    if len(rows) != 1 or rows[0]['paused']:
        return None
    return rows[0]


def bind(service, item, box, checked, root, blocks):
    """Pin the original app, display and destination before retiring the draft."""
    web, bot, bot_id = checked
    personal = box['personal']
    row = evidence(service, item)
    if not row or row['state'] != 'proposed' or row['text'] != item['body']['text']:
        return
    msg = history(web, personal['channel'], root, bot, bot_id)
    if not msg or 'edited' in msg or display(msg['blocks']) != display(blocks):
        return
    prompt = personal | {'thread': root, 'message': root}
    stamp = {
        'scope': scope(row, item | {'prompt': prompt}),
        'draft': digest(row['text']),
        'bot': bot_id,
        'app': msg['app_id'],
        'display': display(blocks),
        'stage': 'proposed',
        'grant': box['policy'].get('phone_since'),
    }
    service.conn.execute(
        """update console_request set phone_review=%s where id=%s and prompt=%s and state='pending'
                           and phone_bot=%s and phone_review is null and expires>%s""",
        (Jsonb(stamp), item['id'], Jsonb(prompt), bot, service.now()),
    )


def content(row, item):
    state = row['state']
    ref = f'review_{item["id"]}_{state}'
    target = row['target']
    parts = [
        f'{row["company"]} · {target["alias"]} · {target["agent"]} · {target["session"]}',
        f'{row["url"]}\nHead {row["head"]}\nGitHub account {row["account"]}',
    ]
    if state == 'accepted':
        parts.extend(['Draft accepted. Only Post publishes this exact text.', row['text']])
    elif state == 'post_unknown':
        parts.append('Publication outcome unknown. Check the console. Do not resend.')
    elif state == 'posted' and row['receipt']:
        parts.extend(
            [
                'Feedback posted · ' + row['receipt'],
                'Your first plain reply sends a follow-up to the same available agent.',
            ]
        )
    else:
        return None
    parts.append('Slack may retain this thread. Expires ' + min(item['expires'], row['expires']).isoformat())
    texts = [escape(part, quote=False) for part in parts]
    if any(len(text) > 3000 for text in texts):
        return None
    blocks: list[dict] = [
        {'type': 'section', 'block_id': f'{ref}_{i}', 'text': {'type': 'plain_text', 'text': text, 'emoji': False}}
        for i, text in enumerate(texts)
    ]
    if state == 'accepted':
        button = {
            'type': 'button',
            'action_id': 'console_review_post',
            'text': {'type': 'plain_text', 'text': 'Post'},
            'value': digest([item['phone_review']['scope'], item['phone_review']['draft']]),
        }
        blocks.append({'type': 'actions', 'block_id': ref, 'elements': [button]})
    return blocks


def verified(service, item, checked):
    stamp = item['phone_review']
    personal = item['personal']
    prompt = item['prompt']
    web, bot, bot_id = checked
    root = prompt['thread']
    if item['phone_bot'] != bot or stamp['bot'] != bot_id or prompt != personal | {'thread': root, 'message': root}:
        return None
    msg = history(web, personal['channel'], root, bot, bot_id)
    if not msg or msg['app_id'] != stamp['app'] or display(msg['blocks']) != stamp['display']:
        return None
    row = evidence(service, item)
    if not row or scope(row, item) != stamp['scope']:
        return None
    grant = active(service, row['coverage'])
    if not grant or grant['status'] != 'ok':
        return None
    box, _ = current(service, row['target'], 'can_assign', receipt=True)
    if (
        not box
        or box['id'] != item['box']
        or not phone_allowed(box)
        or box['personal'] != personal
        or box['policy'].get('phone_posts') is not True
        or box['policy'].get('connected') is not True
        or box['policy'].get('phone_since') != stamp['grant']
        or not service._provider(grant, 'verify', pr=row['pr'], head=row['head'])
        or item['expires'] <= service.now()
        or row['expires'] <= service.now()
    ):
        return None
    if row['state'] == 'accepted':
        preview = service.review_post(row['coverage'], row['pr'], row['head'], row['text'])
        if not preview or digest(preview['text']) != stamp['draft'] or scope(preview, item) != stamp['scope']:
            return None
        return preview | {'state': 'accepted'}
    return row


def claim(service, item, stamp):
    return service.conn.execute(
        """update console_request r set phone_review=%s,phone_state=r.state
        from console_box b,console_review v,console_coverage c
        where r.id=%s and r.state='received' and r.phone_review=%s and r.prompt=%s and r.expires>%s
        and r.box=b.id and b.state='active' and b.status='ok' and b.expires>%s and b.due>%s and b.personal=%s
        and b.policy @> '{"phone_posts":true,"phone":"review","archive":true,"audience":true,"connected":true}'
        and b.policy->'phone_since' is not distinct from %s
        and v.proposal=r.id and v.current_head and v.state=%s and c.id=v.coverage
        and c.box=b.id and c.status='ok' and not c.paused and c.expires>%s""",
        (
            Jsonb(stamp),
            item['id'],
            Jsonb(item['phone_review']),
            Jsonb(item['prompt']),
            service.now(),
            service.now(),
            service.now(),
            Jsonb(item['personal']),
            Jsonb(stamp['grant']) if stamp['grant'] is not None else None,
            stamp['stage'],
            service.now(),
        ),
    ).rowcount


def update(service, item, checked):
    row = verified(service, item, checked)
    if not row or not (blocks := content(row, item)):
        return
    stamp = item['phone_review'] | {'stage': row['state'], 'display': display(blocks), 'since': None}
    if not claim(service, item, stamp):
        return
    channel, root = item['prompt']['channel'], item['prompt']['thread']
    result = checked[0].chat_update(
        channel=channel, ts=root, text=NOTICE, blocks=blocks, parse='none', link_names=False
    )
    if result['channel'] == channel and result['ts'] == root:
        claim(service, item | {'phone_review': stamp}, stamp | {'since': service.now().timestamp()})


def route(service, cfg, body, team, bot, message):
    from .phone import notify_questions, private_channel

    if message:
        event = body['event']
        user, root = event['user'], event['thread_ts']
    else:
        msg, container = body['message'], body['container']
        user, root = body['user']['id'], msg['ts']
        if not (
            body['type'] == 'block_actions'
            and len(body['actions']) == 1
            and body['team']['id'] == team == body['user']['team_id']
            and body['channel']['id'] == cfg.slack_channel == container['channel_id']
            and container['type'] == 'message'
            and container['message_ts'] == root == container.get('thread_ts', root) == msg.get('thread_ts', root)
            and msg['user'] == bot
            and msg['app_id'] == body['api_app_id']
        ):
            return
    personal = {'workspace': team, 'channel': cfg.slack_channel, 'user': user}
    prompt = personal | {'thread': root, 'message': root}
    rows = service.rows(
        """select * from console_request where prompt=%s and kind='feedback' and state='received'
        and phone_review->>'stage'=%s and phone_bot=%s and expires>%s""",
        (Jsonb(prompt), 'posted' if message else 'accepted', bot, service.now()),
    )
    if not rows:
        return
    item = rows[0] | {'personal': personal}
    stamp = item['phone_review']
    if not stamp['since'] or stamp.get('followed') or stamp['app'] != body['api_app_id']:
        return
    checked = private_channel(cfg, personal)
    if not checked or checked[1] != bot:
        return
    row = verified(service, item, checked)
    if (
        not row
        or row['state'] != stamp['stage']
        or not (blocks := content(row, item))
        or display(blocks) != stamp['display']
    ):
        return
    if message:
        if not stamp['since'] < float(event['ts']) <= service.now().timestamp():
            return
        text = event['text'].replace('&lt;', '<').replace('&gt;', '>').replace('&amp;', '&')
        if current(service, row['target'], 'can_assign')[0] and claim(service, item, stamp | {'followed': True}):
            decision = ThreadDecision(item['id'], personal, prompt, stamp | {'followed': True})
            service.follow_up_review(row['coverage'], row['pr'], row['head'], text, actor=decision, request_id=uuid4())
        return
    action = body['actions'][0]
    button = blocks[-1]['elements'][0]
    if (
        msg['bot_id'] != stamp['bot']
        or msg.get('attachments')
        or ('text' in action and action['text'].get('text') != button['text']['text'])
        or display(msg['blocks']) != stamp['display']
        or action['block_id'] != blocks[-1]['block_id']
        or any(action[k] != button[k] for k in ('type', 'action_id', 'value'))
    ):
        return
    if claim(service, item, stamp | {'since': None}):
        row.pop('state')
        service.approve_post(row, actor=ThreadDecision(item['id'], personal, prompt, stamp | {'since': None}))
        notify_questions(service, cfg)
