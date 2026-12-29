"""Owner settings and explicit planning commands on one approved box."""

from pathlib import Path
from uuid import uuid4

from .binding import valid_text
from .connected import WARNING
from .jobs import OWNER

MESSAGES = {
    'received': 'Planner received the goal.',
    'busy': 'Planner busy. No substitute started.',
    'changed': 'Target changed. Check the project and connection.',
    'configure': 'Choose a client in Planner settings.',
    'unauthorized': 'Check connection and Planner settings.',
    'partial': 'Setup incomplete. Retry the same goal to check the layout.',
    'missing': 'No match. Check the code folder or choose another project.',
    'choose': 'Several possible matches. Choose a path from Boxes.',
    'invalid': 'Use a project name and a nonempty goal.',
}


def outcome(result):
    return MESSAGES.get(result.get('status'), 'Outcome unknown. Check the console before retrying.')


def selected_project(row):
    if row['entry'] != 'project':
        return None
    paths = {
        p['worktree'] for p in row['layout']['panes'] if p['workspace_id'] == row['workspace'] and p.get('worktree')
    }
    return paths.pop() if len(paths) == 1 else None


def settings(service, row):
    from .launch import configure, disable

    print('Allow explicit goals from the console and approved private Slack. Start read-only planning only.')
    print('A new workspace gets Work, Planner, Seshat and Watch tabs. Keep existing workspaces and clients.')
    print('Read project names and Git facts for matching direct children of the code folder.')
    if input('Enter to configure or type disable to revoke planning > ') == 'disable':
        return 'Planning disabled.' if disable(service, row['id'], actor=OWNER) else 'Check the grant.'
    project = input('Project override, or Enter for the box default > ').strip() or None
    client = input('Planner client (Claude or Codex) > ').strip()
    if client not in ('Claude', 'Codex'):
        return 'No change.'
    folder = None
    boot = False
    if not project:
        folder = input('Absolute code folder on this box, or Enter for ~/code > ').strip() or None
        boot = input('Type boot to allow verified unattended Herdr startup on explicit starts > ') == 'boot'
    print(f'{client} · {project or "Box default"} · until {row["expires"]}')
    if input('Type approve to enable planning > ') != 'approve':
        return 'No change.'
    if configure(service, row['id'], actor=OWNER, project=project, client=client, folder=folder, boot=boot):
        return 'Planner settings saved.'
    return 'Settings unavailable. Check the box and client.'


def start_work(service, row):
    from .launch import start

    checkout = selected_project(row)
    if row['entry'] == 'project' and not checkout:
        return 'Choose a project by name from Boxes.'
    project = Path(checkout).name if checkout else input('Project name > ').strip()
    print('Start a read-only plan in', checkout or project)
    goal = input('Goal (Enter starts planning) > ')
    if not valid_text(goal):
        return 'No change.'
    args = {'actor': OWNER, 'project': project, 'goal': goal}
    result = start(service, row['id'], **args, request_id=uuid4(), checkout=checkout)
    if result.get('status') == 'choose' and not checkout:
        paths = result.get('paths', [])
        for i, path in enumerate(paths, 1):
            if not valid_text(path) or not path.isprintable():
                return 'Check the project in Herdr.'
            print(i, path)
        choice = input('Choose a number to start planning, or Enter to cancel > ')
        if choice not in {str(i) for i in range(1, len(paths) + 1)}:
            return 'No change.'
        result = start(service, row['id'], **args, request_id=uuid4(), checkout=paths[int(choice) - 1])
    for field in ('checkout', 'workspace', 'client', 'session', 'request_id'):
        if result.get(field):
            print(field, str(result[field]) if str(result[field]).isprintable() else 'unavailable')
    return outcome(result)


def box_action(service, row, action):
    from brain_dongle import config
    from brain_dongle.commands.console import setup_phone

    target = row['target']
    print(f'{row["company"]} · {target["alias"]} · {target["user"]}@{target["host"]}:{target["port"]}')
    print(WARNING)
    if action == 'planner settings':
        return settings(service, row)
    if action == 'private slack':
        mode = input('Private delivery (posts, review, alert or off) > ')
        if mode in ('posts', 'review', 'alert', 'off'):
            setup_phone(service, config.load(), row['id'], mode)
        return 'Check console list for Slack status.'
    return start_work(service, row)
