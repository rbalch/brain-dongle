"""Read-only selection for an explicit project start. A plan grants no rights."""

import os
import re
import stat
import subprocess
from pathlib import Path

from . import remote

_TABS = ['Work', 'Planner', 'Seshat', 'Watch']
_CLIENTS = ('Claude', 'Codex')


def _name(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}', value)


def _path(value):
    if not isinstance(value, str) or len(value) > 1024 or not value.isprintable():
        return False
    path = Path(value)
    return path.anchor == '/' and '..' not in path.parts and str(path) == value and bool(_name(path.name))


def find_checkouts(project, *, folder=None):
    """On the selected box, inspect matching direct children without following links.

    An incomplete read raises, so an empty result always means no match.
    The caller must recheck the selected checkout immediately before use.
    """
    if not _name(project):
        raise ValueError('Invalid project name')
    root = Path(folder) if folder is not None else Path.home() / 'code'
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError('Expected a resolved code folder')
    paths = []
    for child in root.iterdir():
        if project.casefold() not in child.name.casefold() or not _name(child.name):
            continue
        before = child.lstat()
        if stat.S_ISLNK(before.st_mode):
            raise ValueError('Project must not be a link')
        if not stat.S_ISDIR(before.st_mode):
            continue
        try:
            meta = (child / '.git').lstat()
        except FileNotFoundError:
            continue
        if not (stat.S_ISDIR(meta.st_mode) or stat.S_ISREG(meta.st_mode)):
            raise ValueError('Invalid Git directory')
        if child.resolve(strict=True) != child:
            raise ValueError('Project moved')
        top = remote.run('git', 'rev-parse', '--show-toplevel', cwd=str(child))
        if (
            top != str(child)
            or child.resolve(strict=True) != child
            or not os.path.samestat(before, child.lstat())
            or not os.path.samestat(meta, (child / '.git').lstat())
        ):
            raise ValueError('Checkout does not match project')
        paths.append(top)
    return sorted(paths)


def _stop(status, **details):
    return {'status': status, 'add_tabs': [], 'launch': None, **details}


def plan_start(*, project, workspaces, lookup, default_client):
    """Choose from one verified Herdr session. Never infer a role from a label.

    Only the caller can supply current workspace and planner bindings, the
    missing tabs for this exact unfinished start, and a trusted client setting.
    """
    if not _name(project):
        return _stop('invalid')
    try:
        if not isinstance(workspaces, list) or len(workspaces) > 1024:
            return _stop('unknown')
        ids = set()
        matches = []
        for space in workspaces:
            if (
                not isinstance(space, dict)
                or space.get('status', 'ok') != 'ok'
                or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9:_-]{0,95}', space['id'])
                or space['id'] in ids
                or not _path(space['checkout'])
            ):
                return _stop('unknown')
            ids.add(space['id'])
            if project.casefold() in Path(space['checkout']).name.casefold():
                matches.append(space)

        paths = [space['checkout'] for space in matches] if matches else lookup(project)
        if not isinstance(paths, (list, tuple)) or len(paths) > 1024 or not all(map(_path, paths)):
            return _stop('unknown')
        if not paths:
            return _stop('missing')
        if len(paths) != 1 or Path(paths[0]).name != project:
            return _stop('choose', paths=list(paths))
        space = matches[0] if matches else {}
        target = {'checkout': paths[0], 'workspace': space.get('id')}
        pending = space.get('pending_tabs', [])
        if pending not in ([], _TABS[1:], _TABS[2:], _TABS[3:]):
            return _stop('unknown')
        if 'planner' in space:
            planner = space['planner']
            if (
                not isinstance(planner, dict)
                or planner.get('status', 'ok') != 'ok'
                or planner['agent'] not in _CLIENTS
                or planner['mode'] != 'plan'
                or not re.fullmatch(remote._UUID, planner['session'])
                or 'Planner' in pending
            ):
                return _stop('unknown')
            if planner['state'] != 'idle':
                return _stop('busy', **target)
            return {
                **target,
                'status': 'ready',
                'add_tabs': list(pending),
                'launch': None,
                'session': planner['session'],
                'client': planner['agent'],
            }
        if pending and pending != _TABS[1:]:
            return _stop('unknown')
        client = default_client()
        if client not in _CLIENTS:
            return _stop('configure', **target)
        return {
            **target,
            'status': 'ready',
            'add_tabs': list(pending or ['Planner']) if space else _TABS.copy(),
            'launch': {'role': 'Planner', 'client': client, 'mode': 'plan'},
        }
    except (OSError, subprocess.SubprocessError, TypeError, KeyError, ValueError):
        return _stop('unknown')
