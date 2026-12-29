"""Coordinate one explicit owner request across discovery, layout and delivery."""

import hashlib
import json
import re
import time
from pathlib import Path
from uuid import UUID

from psycopg.types.json import Jsonb

from .binding import valid_text
from .planning import _name, _path, plan_start
from .requests import OWNER, phone_allowed
from .watches import FAILURES, full


def _approved(service, key, actor):
    box = next((b for b in service.boxes() if b['id'] == key), None)
    if not box or box['state'] != 'active' or not full(box):
        return None
    if actor != OWNER and not (phone_allowed(box) and actor == box['personal'] and actor):
        return None
    if box['policy'].get('connected') and box['policy'].get('agent_write'):
        return box
    return None


def configure(service, key, *, actor, client, project=None, folder=None, boot=False):
    if not (actor == OWNER and type(key) is int and client in ('Codex', 'Claude') and type(boot) is bool):
        return False
    if project is not None and not _name(project):
        return False
    if folder is not None and (not _path(folder) or not all(_name(p) for p in Path(folder).parts[1:])):
        return False
    with service.conn.transaction():
        service.conn.execute('select id from console_box where id=%s for update', (key,))
        if not _approved(service, key, actor):
            return False
        if project:
            service.conn.execute(
                """insert into console_launch(box,overrides) values(%s,%s)
                on conflict(box) do update set overrides=console_launch.overrides||excluded.overrides""",
                (key, Jsonb({project: client})),
            )
        else:
            service.conn.execute(
                """insert into console_launch(box,client,folder,boot) values(%s,%s,%s,%s)
                on conflict(box) do update set client=excluded.client,folder=excluded.folder,boot=excluded.boot""",
                (key, client, folder, boot),
            )
    return True


def disable(service, key, *, actor):
    if actor != OWNER or type(key) is not int:
        return False
    return service.conn.execute('delete from console_launch where box=%s', (key,)).rowcount == 1


def _settings(service, key):
    rows = service.rows('select * from console_launch where box=%s', (key,))
    return rows[0] if rows else None


def _choose(box, settings, project, checkout, lookup):
    locations = {}
    for pane in box['layout']['panes']:
        root = pane.get('worktree')
        if root and project.casefold() in Path(root).name.casefold():
            locations[(pane['workspace_id'], root)] = pane
    paths = [root for _, root in locations] if locations else lookup()
    if not paths:
        return {'status': 'missing'}
    if len(paths) > 256 or not all(map(_path, paths)):
        return {'status': 'unknown'}
    if checkout is not None:
        if checkout not in paths:
            return {'status': 'changed'}
        paths = [root for root in paths if root == checkout]
    if len(paths) != 1 or (not checkout and Path(paths[0]).name != project):
        return {'status': 'choose', 'paths': paths}
    root = paths[0]
    name = Path(root).name
    spaces = []
    for workspace, path in locations:
        if path != root:
            continue
        agents = [a for a in box['roster'] if a['workspace_id'] == workspace and a.get('worktree') == root]
        planners = [a for a in agents if a.get('connection') and a.get('mode') == 'plan']
        if len(planners) > 1 or (not planners and agents):
            return {'status': 'busy', 'checkout': root}
        space = {'id': workspace, 'checkout': root}
        if planners:
            space['planner'] = planners[0]
        spaces.append(space)
    plan = plan_start(
        project=name,
        workspaces=spaces,
        lookup=lambda _: paths,
        default_client=lambda: settings['overrides'].get(name, settings['client']),
    )
    if plan['status'] == 'ready' and plan['launch']:
        plan['client'] = plan['launch']['client']
    if plan['status'] == 'ready' and spaces:
        pane = locations[(spaces[0]['id'], root)]
        plan.update({k: pane[k] for k in ('branch', 'head') if k in pane})
        if 'planner' in spaces[0]:
            plan['connection'] = spaces[0]['planner']['connection']
    return plan


def start(service, key, *, actor, project, goal, request_id, checkout=None, repeat=False):
    try:
        uid = UUID(str(request_id))
    except ValueError:
        return {'status': 'invalid'}
    if (
        type(repeat) is not bool
        or not _name(project)
        or not valid_text(goal)
        or type(key) is not int
        or (checkout is not None and not _path(checkout))
        or service.conn.info.transaction_status
    ):
        return {'status': 'invalid'}
    # Hold a session lock, never a database transaction, across SSH. A box may
    # contain aliases or linked worktrees for the same project.
    lock = service.rows("select hashtextextended('console_launch'::regclass::oid::text, %s) as key", (key,))[0]['key']
    if not service.rows('select pg_try_advisory_lock(%s) as ok', (lock,))[0]['ok']:
        return {'status': 'busy'}
    try:
        result = _start(service, key, actor, project, goal, uid, checkout, repeat)
        return {'request_id': str(uid), **result}
    except (*FAILURES, OverflowError, RecursionError):
        return {'request_id': str(uid), 'status': 'unknown'}
    finally:
        service.conn.execute('select pg_advisory_unlock(%s)', (lock,))


def _start(service, key, actor, project, goal, uid, checkout, repeat):
    box = _approved(service, key, actor)
    if not box:
        return {'status': 'unauthorized'}
    settings = _settings(service, key)
    if not settings:
        return {'status': 'configure'}
    starts = service.rows('select * from console_start where id=%s', (uid,))
    if starts and starts[0]['box'] != key:
        return {'status': 'changed'}

    def check(refresh=False):
        if refresh and not service.read_box(key):
            raise ValueError('read lost')
        live = _approved(service, key, actor)
        if (
            not live
            or live['target'] != box['target']
            or live['expires'] != box['expires']
            or _settings(service, key) != settings
        ):
            raise ValueError('grant changed')
        return live

    def remote(action, **args):
        live = check()
        return service.box.launch(live['target'], deadline=live['expires'].timestamp(), action=action, **args)

    def lookup():
        result = remote('lookup', project=project, folder=settings['folder'])
        if result.get('status') != 'ok' or not isinstance(result.get('paths'), list):
            raise ValueError('lookup unavailable')
        return result['paths']

    def receipt():
        return service.rows(
            "select state,target from console_request where id=%s and box=%s and kind='assignment'", (uid, key)
        )

    fresh = check(refresh=True)
    if fresh['status'] != 'ok':
        if not starts and fresh['reason'] == 'socket' and settings['boot'] and remote('boot')['status'] == 'ok':
            fresh = check(refresh=True)
        if fresh['status'] != 'ok':
            return {'status': 'unknown'}
    # Resolve the same root for Slack, Boxes and a selected project before
    # checking prior delivery. Workspace labels and caller hints can change.
    selected = _choose(fresh, settings, project, checkout, lookup)
    root = selected.get('checkout')
    if not root:
        return selected
    fingerprint = hashlib.sha256(json.dumps([root, goal]).encode()).hexdigest()
    if starts and starts[0]['fingerprint'] != fingerprint:
        return {'status': 'changed'}
    if not starts:
        previous = service.rows(
            """select s.*,r.state from console_start s left join console_request r on r.id=s.id
            where s.box=%s and s.fingerprint=%s order by s.sequence desc limit 1""",
            (key, fingerprint),
        )
        if previous and not (repeat and previous[0]['state'] == 'received'):
            uid = previous[0]['id']
            return {'request_id': str(uid), **_start(service, key, actor, project, goal, uid, root, False)}
    old = receipt()
    if old:
        if not starts:
            return {'status': 'changed'}
        if old[0]['state'] == 'unknown':
            service.request_receipt(uid)
            old = receipt()
        return {'status': old[0]['state'], 'checkout': starts[0]['plan']['checkout']}

    if starts:
        plan = starts[0]['plan']
    else:
        plan = selected
        if plan['status'] != 'ready':
            return plan
        plan['folder'] = settings['folder']
        plan['progress'] = fresh['policy'].get('progress') is True
        if not service.conn.execute(
            """insert into console_start(id,box,fingerprint,plan) values (%s,%s,%s,%s)
                            on conflict do nothing""",
            (uid, key, fingerprint, Jsonb(plan)),
        ).rowcount:
            return {'status': 'busy'}

    if plan['folder'] != settings['folder'] or (plan['progress'] and not fresh['policy'].get('progress')):
        return {'status': 'changed'}
    if plan['add_tabs']:
        client = settings['overrides'].get(Path(plan['checkout']).name, settings['client'])
        if client != plan['client']:
            return {'status': 'changed'}
        try:
            for _ in range(6):
                result = remote('apply', request_id=str(uid), plan=plan)
                if result['status'] != 'more':
                    break
        except FAILURES:
            return {'status': 'partial', 'checkout': plan['checkout']}
        if result['status'] != 'ready':
            return {
                'status': result['status']
                if result['status'] in ('changed', 'busy', 'missing', 'configure')
                else 'partial'
            }
        if not re.fullmatch(r'w[0-9]+', result['workspace']) or not re.fullmatch(r'w[0-9]+:p[0-9]+', result['pane']):
            return {'status': 'partial'}
        workspace = result['workspace']
        if (
            plan['workspace'] not in (None, workspace)
            or not result['pane'].startswith(workspace + ':')
            or not isinstance(result['tabs'], list)
            or not 1 <= len(result['tabs']) <= 4
            or not all(re.fullmatch(workspace + r':t[0-9]+', t) for t in result['tabs'])
        ):
            return {'status': 'changed'}
        if not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', result.get('head', '')):
            return {'status': 'changed'}
        for k in ('head', 'branch'):
            if k in result:
                if result[k] != plan.get(k, result[k]) or not valid_text(result[k]):
                    return {'status': 'changed'}
                plan[k] = result[k]
        plan.update(workspace=result['workspace'], pane=result['pane'], tabs=result['tabs'], add_tabs=[])
        service.conn.execute('update console_start set plan=%s where id=%s', (Jsonb(plan), uid))

    details = {k: plan[k] for k in ('checkout', 'workspace', 'client')}
    for attempt in range(10):
        fresh = check(refresh=True)
        if fresh['status'] != 'ok':
            return {'status': 'partial', **details}
        agents = [
            a
            for a in fresh['roster']
            if a.get('worktree') == plan['checkout']
            and a.get('mode') == 'plan'
            and (a.get('session') == plan['session'] if 'session' in plan else a['workspace_id'] == plan['workspace'])
        ]
        if agents or 'session' in plan:
            break
        if attempt < 9:
            time.sleep(0.4)
    if len(agents) != 1:
        return {'status': 'partial', **details}
    agent = agents[0]
    if (
        not agent.get('connection')
        or agent['agent'] != plan['client']
        or not agent['can_assign']
        or any(plan[k] != agent.get(k) for k in ('session', 'connection', 'branch', 'head') if k in plan)
        or ('session' not in plan and (agent['pane_id'] != plan['pane'] or agent.get('launch_id') != str(uid)))
    ):
        return {'status': 'changed', **details}
    if not agent.get('head'):
        return {'status': 'changed', **details}
    if agent['state'] != 'idle':
        return {'status': 'busy', **details}
    plan.update(session=agent['session'], connection=agent['connection'], workspace=agent['workspace_id'])
    details['workspace'] = agent['workspace_id']
    service.conn.execute('update console_start set plan=%s where id=%s', (Jsonb(plan), uid))
    target = {'box': key, **fresh['target'], **agent}
    check()
    if service.rows(
        """select 1 from console_coverage where box=%s and expires>%s
                and (target->>'session'=%s or target->>'connection'=%s)""",
        (key, service.now(), agent['session'], agent['connection']),
    ):
        return {'status': 'busy', **details}
    if not service.assign(target=target, text=goal, actor=OWNER, request_id=uid):
        return {'status': 'changed', **details}
    return {'status': receipt()[0]['state'], 'session': agent['session'], **details}
