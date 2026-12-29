"""Bind an operation to one verified client and an unexpired box grant."""

from .store import fields
from .watches import FAILURES, full


def valid_text(text):
    return (
        isinstance(text, str) and 0 < len(text) <= 4000 and bool(text.strip()) and text.replace('\n', ' ').isprintable()
    )


def verified(service, target, capability=None):
    if not fields(target, 'account session agent herdr_session') or type(target.get('box')) is not int:
        return None
    now = service.now()
    rows = service.rows(
        """select * from console_box where id=%s and state='active' and status='ok'
        and expires>%s and due>%s for share""",
        (target['box'], now, now),
    )
    if not rows or not full(rows[0]):
        return None
    row = rows[0]
    matches = [a for a in row['roster'] if all(a.get(k) == target[k] for k in ('session', 'herdr_session', 'agent'))]
    if len(matches) != 1:
        return None
    agent = matches[0]
    if capability and not (row['policy'].get('agent_write') and agent.get(capability) is True):
        return None
    if capability == 'can_assign' and agent['state'] != 'idle':
        return None
    if capability == 'can_answer' and agent['state'] in ('done', 'unknown'):
        return None
    expected = {'box': row['id'], **row['target'], **agent}
    if capability == 'can_answer' and fields(target, 'question'):
        expected['question'] = target['question']
    if target != expected or any(type(target[k]) is not type(v) for k, v in expected.items()):
        return None
    return row


def current(service, target, capability, *, receipt=False):
    # Only state and Herdr location may drift after the operation was bound.
    rows = service.rows('select roster from console_box where id=%s for share', (target['box'],))
    if rows:
        for agent in rows[0]['roster']:
            if agent.get('session') != target.get('session'):
                continue
            moved = target | {k: agent[k] for k in ('state', 'workspace_id', 'tab_id', 'pane_id')}
            check = capability
            if receipt and capability == 'can_assign':
                check = None
            grant = verified(service, moved, check)
            if grant and grant['policy'].get('agent_write') and agent.get(capability) is True:
                return grant, moved
    return None, None


def deliver(service, target, text, request_id, kind, until, revision=1):
    capability = 'can_answer' if kind in ('answer', 'feedback', 'follow_up') else 'can_assign'
    if not valid_text(text) or not verified(service, target, capability) or service.now() >= until:
        return 'changed'
    try:
        args = {'target': target, 'text': text, 'request_id': request_id}
        if hasattr(service.box, 'deliver_connected'):
            status = service.box.deliver_connected(**args, kind=kind, until=until, revision=revision)
        elif hasattr(service.box, 'deliver'):
            status = service.box.deliver(**args)
        else:
            return 'changed'
    except FAILURES:
        return 'unknown'
    return status if status in ('changed', 'received', 'rejected') else 'unknown'
