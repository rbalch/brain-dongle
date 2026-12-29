"""Build the project summary from approved IDs and ordered Herdr locations."""

import psycopg

from brain_dongle.commands.console import REASONS
from brain_dongle.db import connect

from . import ConsoleService


def read_in_background(url, peer, now, key, scheduled):
    # Never share the terminal connection or run watch actions on this worker.
    try:
        with connect(url, connect_timeout=5) as conn:
            service = ConsoleService(conn, box=peer, now=now)
            if service.read_box(key, scheduled=scheduled):
                poll_reviews(service, key)
    except psycopg.Error:
        # No retry here. A claimed read already cleared its snapshot.
        return


def catalog(registered):
    boxes, projects, agents = [], [], []
    for row in registered:
        box = row | {'entry': 'box'}
        boxes.append(box)
        if row['state'] != 'active' or row['status'] != 'ok':
            continue
        spaces = {space['workspace_id']: space for space in row['layout'].get('workspaces', [])}
        for agent in row['roster']:
            workspace = agent['workspace_id']
            spaces.setdefault(workspace, {'workspace_id': workspace})
            agents.append(box | {'entry': 'agent', 'workspace': workspace, 'agent': agent})
        for workspace, space in spaces.items():
            projects.append(box | {'entry': 'project', 'workspace': workspace, 'name': space.get('label', workspace)})
    return boxes, projects, agents


def summary(row):
    target = row['target']
    members = [a for a in row['roster'] if a['workspace_id'] == row['workspace']]
    waiting = sum(a['state'] == 'waiting' for a in members)
    info = f'{len(members)} agents' if members else 'No agent'
    if waiting:
        info = f'{waiting} waiting'
    return f'{target["company"]}  {target["alias"]}  {row["name"]}  {info}'


def layout(row):
    workspace = row['workspace']
    agents = {a['pane_id']: a for a in row['roster']}
    tabs = [tab for tab in row['layout'].get('tabs', []) if tab['workspace_id'] == workspace]
    if not tabs:
        yield 'No layout available.'
    for tab in tabs:
        yield f'{tab["tab_id"]}  {tab.get("label", "")}'
        for pane in row['layout']['panes']:
            if pane['workspace_id'] != workspace or pane['tab_id'] != tab['tab_id']:
                continue
            agent = agents.get(pane['pane_id'])
            status = f'{agent["agent"]}  {agent["state"]}' if agent else 'Terminal'
            yield f'  {pane["pane_id"]}  {status}'
            if pane.get('worktree'):
                yield f'  {pane["worktree"]}  {pane.get("branch", "")}'
            if pane.get('update'):
                yield '  ' + pane['update']
            progress = pane.get('progress')
            if progress and progress['status'] == 'ok':
                yield f'  Seshat  {progress["integrated"]}/{progress["total"]} done  {progress["reviews"]} in review'
                yield f'  {progress["decisions"]} decisions  {progress.get("update", "")}'
            elif progress:
                yield '  Seshat unavailable'


def live_details(row):
    t = row['target']
    yield f'{t["company"]}  ·  {t["alias"]}'
    yield f'{t["user"]}@{t["host"]}:{t["port"]}'
    if row['entry'] == 'project':
        yield summary(row)
        yield from layout(row)
        yield 'Esc then p shows all agents.'
    elif row['entry'] == 'agent':
        a = row['agent']
        yield f'{a["agent"]}  {a["state"]}  ·  Visible'
        yield f'{a["herdr_session"]}  {a["workspace_id"]}  {a["tab_id"]}  {a["pane_id"]}'
        if a.get('connection'):
            yield f'Connected · {a["mode"]}'
            if a.get('can_answer'):
                yield 'Can answer'
            if a.get('can_assign') and a['state'] == 'idle':
                yield 'Can take work'
            yield a['billing_warning']
            for pane in row['layout'].get('panes', []):
                if pane['pane_id'] == a['pane_id'] and pane.get('update'):
                    yield pane['update']
        if a.get('worktree'):
            yield f'{a["worktree"]}  {a.get("branch", "")}'
            yield f'Head  {a.get("head", "unknown")}'
        if a.get('session'):
            yield f'Session  {a["session"]}'
            yield 'Open in Herdr uses verified SSH. Select the session manually after login.'
        else:
            yield 'No client session ID. Check Herdr directly.'
    else:
        yield f'Last success  {row["last_success"] or "never"}'
        yield f'Expires  {row["expires"]}'
        if row['status'] != 'ok':
            yield REASONS.get(row['reason'], 'No current roster.')
        yield f'Host key  {t["host_id"]}'


def poll_reviews(service, key):
    for grant in service.feedback_coverage():
        if grant['box'] == key and not grant['paused'] and grant['source'] and grant['status'] != 'paused':
            service.poll_feedback(grant['id'])
