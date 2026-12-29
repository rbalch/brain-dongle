"""Use a single pinned key, independent of collection and ssh aliases."""

import json
import re
import shlex
import subprocess
import tempfile
import time
from importlib import resources
from pathlib import Path

from .connection import Connection
from .remote import matches


def check_box(target):
    if not (
        re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]*', target['host'])
        and re.fullmatch(r'[a-z_][a-z0-9_-]*', target.get('user', ''))
        and re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/]{68}', target['host_id'])
        and re.fullmatch(r'[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+', target['remote'])
        and target['remote'].split('/')[1] not in ('.', '..')
        and target['worktree'].startswith('/')
    ):
        raise ValueError('invalid SSH identity or repo')


class SSHBox(Connection):
    def _call(self, watch, op, **args):
        target = watch['target']
        check_box(target)
        policy = watch['policy']
        request = {
            'target': target,
            'thread': watch['thread'],
            'reads': watch['reads'],
            'op': op,
            'full': policy['retain'] == policy['display'] == 'full',
            'agent_write': policy.get('agent_write', False),
            'reply': policy.get('reply', False),
            'deadline': watch['expires'].timestamp() if 'expires' in watch else 0,
            **args,
        }
        with tempfile.TemporaryDirectory() as folder:
            keys = Path(folder) / 'keys'
            keys.write_text('console ' + target['host_id'] + '\n')
            argv = [
                'ssh',
                '-F',
                '/dev/null',
                '-o',
                'BatchMode=yes',
                '-o',
                'StrictHostKeyChecking=yes',
                '-o',
                'HostKeyAlias=console',
                '-o',
                'GlobalKnownHostsFile=/dev/null',
                '-o',
                'IdentitiesOnly=no',
                '-o',
                f'UserKnownHostsFile={keys}',
                '-o',
                'ConnectTimeout=5',
                '-l',
                target['user'],
                target['host'],
            ]
            if 'expires' in watch and time.time() >= request['deadline']:
                raise TimeoutError('watch expired')
            if op == 'terminal':
                return subprocess.call([*argv[:1], '-t', *argv[1:]])
            source = resources.files('brain_dongle.console').joinpath('remote.py').read_text()
            result = subprocess.run(
                [*argv, 'python3 -I -c ' + shlex.quote(source)],
                input=json.dumps(request),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=45,
                check=True,
            )
            return json.loads(result.stdout)

    def read(self, watch):
        return self._call(watch, 'read')

    def terminal(self, watch):
        if self.read(watch).get('status') != 'ok':
            raise ValueError('cannot verify box')
        return self._call(watch, 'terminal')

    def verify(self, item):
        facts = self.read(item)
        return matches(facts, item['evidence'])

    def dispatch(self, item, request):
        return self._call(
            item, 'deliver', kind=item['kind'], text=item['draft'], evidence=item['evidence'], request_id=request
        ).get('status')

    def receipt(self, item, request):
        return self._call(item, 'receipt', kind=item['kind'], request_id=request).get('status')
