"""Owner actions on verified connections. Keep review separate from dispatch."""

import curses
from types import SimpleNamespace
from uuid import uuid4

from .binding import valid_text
from .connected import WARNING
from .jobs import OWNER, same_owner
from .watches import FAILURES

EDITORS = ('follow up', 'give work', 'track job', 'close job', 'reply', 'suggest changes', 'change draft')


def agent_target(row):
    return {'box': row['id'], **row['target'], **row['agent']}


def refreshing(row, boxes):
    keys = {target['box'] for target in row.get('targets', [])}
    if row['entry'] == 'agent':
        keys.add(row['id'])
    elif row['entry'] in ('question', 'job'):
        keys.add(row['target']['box'])
    return any(
        box['id'] in keys and box['state'] == 'active' and box['reason'] in ('overdue', 'reading') for box in boxes
    )


def same_draft(row, current):
    if row['entry'] == 'agent':
        # Ignore read timestamps, generation and updates in the layout.
        return (
            current
            and current.get('entry') == 'agent'
            and all(current[k] == row[k] for k in ('id', 'target', 'agent', 'policy', 'expires'))
        )
    return current == row


def available(row):
    agent = row['agent']
    return (
        agent.get('session')
        and agent.get('connection')
        and agent.get('can_assign') is True
        and row['policy'].get('agent_write')
        and agent['state'] == 'idle'
    )


def new_job(agents):
    targets = [
        agent_target(a)
        for a in agents
        if a.get('entry') == 'agent' and a['policy'].get('history') and a['agent'].get('connection')
    ]
    return {'id': None, 'state': 'New job', 'entry': 'new job', 'targets': targets}


def jobs(service, agents):
    rows = service.jobs()
    if not isinstance(rows, list):
        return []
    clients = [a for a in agents if a.get('entry') == 'agent' and a['policy'].get('history')]
    result = []
    for row in rows:
        targets = []
        if row['state'] == 'open' and any(same_owner(row['owner'], agent_target(a)) for a in clients):
            targets = [
                agent_target(a)
                for a in clients
                if available(a)
                and a['target']['company'] == row['company']
                and not same_owner(row['owner'], agent_target(a))
            ]
        result.append(row | {'entry': 'job', 'target': row['owner'], 'targets': targets})
    return result


def location(t):
    return f'{t["company"]} · {t["alias"]} · {t["agent"]} · {t.get("mode", "")} · {t["session"]}'


def recipient(t):
    yield 'To ' + location(t)
    yield f'{t["user"]}@{t["host"]}:{t["port"]} · {t["herdr_session"]} · {t["pane_id"]}'
    yield f'{t.get("worktree", "")}  {t.get("branch", "")}  {t.get("head", "")}'
    yield WARNING


def reviews(service):
    items = service.review_evidence()
    if not isinstance(items, list):
        return []
    result = []
    for item in items:
        if item['state'] not in ('accepted', 'posted', 'post_unknown') or item.get('paused'):
            continue
        uid = ('review', item['coverage'], item['pr'], item['head'])
        result.append(
            item | {'entry': 'review', 'id': uid, 'state': 'pending' if item['state'] == 'accepted' else item['state']}
        )
    return result


def details(row):
    if row['entry'] == 'review':
        yield from recipient(row['target'])
        yield f'{row["account"]} · {row["url"]}'
        yield 'Commit ' + row['head']
        if row['state'] == 'posted':
            yield 'Feedback posted · ' + row['receipt']
            if row.get('current_head', True):
                yield 'Follow up sends a new message to the same session.'
            else:
                yield 'PR changed. Follow-up unavailable.'
        elif row['state'] == 'post_unknown':
            yield 'Posting outcome unknown. Refresh to check the receipt.'
        else:
            yield 'Draft accepted. Nothing posted. Review the destination and exact text separately.'
            yield row['text']
        return
    if row['entry'] == 'new job':
        yield 'Choose a job owner. Tracking sends no work.'
        for n, target in enumerate(row['targets'], 1):
            yield f'Track {n} · ' + location(target)
            yield target['worktree']
    elif row['entry'] == 'question':
        yield from recipient(row['target'])
        yield f'{row["kind"]} · Revision {row["revision"]} · Expires {row["expires"]}'
        if row['state'] == 'unknown':
            yield 'Outcome unknown. Check the receipt without resending.'
            return
        body = row['body']
        if row['kind'] == 'feedback':
            yield 'Proposed feedback · Nothing posted. Yes accepts the draft only.'
        yield body['text']
        for n, text in enumerate(body.get('choices', []), 1):
            yield f'Choice {n} · {text}'
        yield 'A choice or typed reply sends immediately. No shell or posting approval.'
    else:
        yield f'Job {row["id"]} · Revision {row["revision"]} · {row["goal"]}'
        yield 'Owner · ' + location(row['owner'])
        if row['pending']:
            yield 'Pending transfer · ' + location(row['pending']['target'])
        for event in row['events']:
            source = event['source']
            name = location(source) if source.get('session') else 'Owner'
            if 'to' in source:
                name += ' to ' + location(source['to'])
            yield f'{event["occurred"]} · {name} · {event["kind"]}'
            yield event['body']
        for n, t in enumerate(row['targets'], 1):
            yield f'Hand off {n} · ' + location(t)


def options(row, complete):
    if row['entry'] == 'agent':
        a = row['agent']
        choices = []
        if available(row):
            choices.append('give work')
        if a.get('connection') and row['policy'].get('history'):
            choices.append('track job')
        if a.get('session'):
            choices.append('open in herdr')
        return choices
    if row['entry'] in ('box', 'project') and row['state'] == 'active':
        if row['policy'].get('connected'):
            if row['entry'] == 'project':
                return ['start work', 'pr feedback']
            return ['start work', 'planner settings', 'private slack', 'pr feedback', 'disconnect']
        return ['connect', 'connect with labels'] if row['entry'] == 'box' else []
    if not complete:
        return []
    if row['entry'] == 'review':
        if not row.get('current_head', True):
            return []
        return {'pending': ['review post'], 'posted': ['follow up']}.get(row['state'], [])
    if row['entry'] == 'question':
        if row['state'] == 'unknown':
            return ['receipt']
        if row['kind'] == 'feedback':
            return ['yes', 'no', 'suggest changes']
        if row['kind'] == 'answer':
            choices = [f'choice {n + 1}' for n in range(len(row['body']['choices']))]
            if row['body']['free_reply']:
                choices.append('reply')
            return choices
    if row['entry'] == 'job':
        if row['pending']:
            return ['receipt']
        if row['state'] == 'open':
            return [*[f'hand off {n + 1}' for n in range(len(row['targets']))], 'close job']
    return []


def request_status(service, key):
    rows = service.rows('select state from console_request where id=%s and expires>%s', (key, service.now()))
    return rows[0]['state'] if rows else 'unknown'


def connect(app, key, undo, labels=False):
    from brain_dongle.commands.console import connect_clients

    curses.endwin()
    try:
        result = connect_clients(app.service, SimpleNamespace(id=key, undo=undo, labels=labels))
        app.notice = 'Connection setup failed.' if result else 'Refresh to check the box.'
        input('Press Enter to return to Boxes.')
    except (EOFError, KeyboardInterrupt, *FAILURES):
        app.notice = 'Check the connector state on the box.'
    finally:
        app.screen.refresh()


def tools_menu(app, row, action):
    from .starts import box_action

    curses.endwin()
    try:
        if action == 'review post':
            from .review_menu import post_review

            post_review(app.service, row)
        elif action == 'pr feedback':
            from .review_menu import review_menu

            review_menu(app.service, row)
        else:
            app.notice = box_action(app.service, row, action)
            print(app.notice)
        input('Press Enter to return.')
    except (KeyboardInterrupt, EOFError, *FAILURES):
        app.notice = 'Interrupted. Check the current state before retrying.'
    finally:
        app.screen.refresh()


def act(app, action):
    row = app.opened
    app.refresh()
    if app.refreshing or not app.opened or app.opened != row:
        return
    service = app.service
    key = row['id']
    if not app.editing and (action in EDITORS or action.startswith('hand off ')):
        app.text = ''
        if action.startswith('hand off '):
            target = row['targets'][int(action.split()[-1]) - 1]
            draft = service.handoff_draft(key, target=target)
            if not draft or draft['revision'] != row['revision'] or draft['target'] != target:
                app.notice = 'Destination changed or unavailable.'
                app.close()
                return
            app.text = draft['text']
            app.recipient = target
        elif action == 'follow up':
            app.recipient = row['target']
        elif action == 'give work':
            app.recipient = agent_target(row)
        elif action == 'change draft':
            app.text = app.review
        app.editing = action
        app.overflow = False
        app.cursor = len(app.text)
        return
    if app.editing and not valid_text(app.text):
        app.notice = 'Enter nonempty text.'
        return
    if action in ('give work', 'change draft', 'new job', 'follow up') or action.startswith('hand off '):
        app.review = app.text
        app.editing = ''
        app.actions = []
        app.scroll = app.seen = 0
        return
    outcome = None
    if row['entry'] == 'review' and action == 'send':
        uid = uuid4()
        sent = service.follow_up_review(
            row['coverage'], row['pr'], row['head'], app.review, actor=OWNER, request_id=uid
        )
        outcome = request_status(service, uid) if sent else 'changed'
    elif action in ('review post', 'start work', 'planner settings', 'private slack', 'pr feedback'):
        tools_menu(app, row, action)
    elif action in ('connect', 'connect with labels', 'disconnect'):
        connect(app, key, action == 'disconnect', action == 'connect with labels')
    elif action == 'track job' or action.startswith('track '):
        target = agent_target(row) if action == 'track job' else row['targets'][int(action.split()[-1]) - 1]
        job = service.track(target=target, goal=app.text)
        app.notice = f'Tracking job {job}. Press j for Jobs.' if job else 'Tracking unavailable.'
    elif action == 'close job':
        closed = service.close(key, outcome=app.text, actor=OWNER)
        app.notice = 'Job closed.' if closed else 'Job changed.'
    elif row['entry'] == 'job':
        if action == 'receipt':
            outcome = service.handoff_receipt(key)
        elif action == 'send':
            outcome = service.handoff(key, target=app.recipient, text=app.review, revision=row['revision'], actor=OWNER)
        outcome = outcome or 'changed'
    elif action == 'receipt':
        service.request_receipt(key)
        outcome = request_status(service, key)
    elif action == 'send':
        uid = uuid4()
        claimed = service.assign(target=app.recipient, text=app.review, actor=OWNER, request_id=uid)
        outcome = request_status(service, uid) if claimed else 'changed'
    elif row['entry'] == 'question':
        reply = app.text
        if action.startswith('choice '):
            reply = row['body']['choices'][int(action.split()[-1]) - 1]
        elif action in ('yes', 'no'):
            reply = action.title()
        claimed = service.answer(key, row['revision'], actor=OWNER, text=reply)
        outcome = request_status(service, key) if claimed else 'changed'
    if outcome:
        app.notice = {
            'received': 'Client received the message.',
            'rejected': 'Client declined.',
            'changed': 'Request or target changed.',
        }.get(outcome, 'Outcome unknown. Check the receipt.')
    app.close()
    app.refresh()
