"""Compare the complete prompt on each read before reusing an owner decision."""


def same_prompt(saved, target, prompt, deadline):
    identity = (
        'box',
        'company',
        'user',
        'host',
        'port',
        'host_id',
        'alias',
        'connection',
        'session',
        'herdr_session',
        'worktree',
        'branch',
        'head',
        'agent',
        'mode',
        'question',
    )
    if any(saved['target'].get(k) != target.get(k) for k in identity):
        return False
    if type(prompt['revision']) is not int or saved['revision'] != prompt['revision']:
        return False
    if saved['expires'] != deadline or saved['kind'] != prompt['kind']:
        return False
    body = saved['body']
    if not body or prompt['text'] != body['text']:
        return False
    if saved['kind'] == 'feedback':
        return (
            body.get('assignment') == prompt.get('assignment')
            and not prompt.get('choices')
            and prompt.get('free_reply', True) is True
        )
    return (
        saved['kind'] == 'answer'
        and prompt.get('choices', []) == body['choices']
        and prompt.get('free_reply', True) is body['free_reply']
    )
