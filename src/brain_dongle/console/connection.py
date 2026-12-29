"""Use the owner's OpenSSH config and independently pin the negotiated key."""

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from importlib import resources
from pathlib import Path

NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,252}')
KEY = re.compile(r'(?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)) [A-Za-z0-9+/]{64,2048}={0,2}')
OPTIONS = (
    'StrictHostKeyChecking=yes',
    'NoHostAuthenticationForLocalhost=no',
    'SetEnv=LANG=C.UTF-8',
    'VerifyHostKeyDNS=no',
    'UpdateHostKeys=no',
    'ControlMaster=no',
    'ControlPath=none',
    'BatchMode=yes',
    'ForwardAgent=no',
    'ForwardX11=no',
    'ClearAllForwardings=yes',
    'Tunnel=no',
    'PermitLocalCommand=no',
    'RemoteCommand=none',
    'SessionType=default',
    'EscapeChar=none',
    'ConnectTimeout=5',
)


def endpoint(target):
    result = {key: target[key] for key in ('alias', 'user', 'host', 'port')}
    if not (
        NAME.fullmatch(result['alias'])
        and re.fullmatch(r'[a-zA-Z0-9:][a-zA-Z0-9_.:-]{0,252}', result['host'])
        and re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_.-]{0,127}', result['user'])
        and type(result['port']) is int
        and 0 < result['port'] < 65536
    ):
        raise ValueError('invalid SSH endpoint')
    return result


def ssh(*options):
    return ['ssh', *[arg for option in (*OPTIONS, *options) for arg in ('-o', option)]]


def ssh_env():
    # SendEnv may include wildcards. Keep application tokens out of ssh.
    return {k: os.environ[k] for k in ('PATH', 'HOME', 'SSH_AUTH_SOCK', 'USER', 'TERM') if k in os.environ}


class Connection:
    def resolve(self, alias):
        if not NAME.fullmatch(alias):
            raise ValueError('expected a plain SSH name')
        result = subprocess.run(
            [*ssh(), '-G', '-T', alias],
            env=ssh_env(),
            timeout=10,
            check=True,
            text=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        config = dict(line.split(' ', 1) for line in result.stdout.splitlines() if ' ' in line)
        return endpoint(
            {'alias': alias, 'host': config['hostname'], 'port': int(config['port']), 'user': config['user']}
        )

    def _connect(self, target, *, request=None, login_deadline=None):
        resolved = endpoint(target)
        if self.resolve(resolved['alias']) != resolved:
            raise ValueError('SSH endpoint changed')
        if (request is not None or login_deadline is not None) and not KEY.fullmatch(target['host_id']):
            raise ValueError('missing host key')
        # OpenSSH still requires its own known_hosts match. The callback only
        # observes the negotiated key and vetoes any change before login.
        with tempfile.TemporaryDirectory(dir='/tmp') as temp:
            folder = Path(temp)
            pin = resolved | ({'host_id': target['host_id']} if 'host_id' in target else {})
            (folder / 'endpoint').write_text(json.dumps(pin))
            command = shlex.join([sys.executable, '-I', str(Path(__file__).with_name('host_key.py')), temp])
            argv = [
                *ssh('KnownHostsCommand=' + command + ' %I %h %p %r %t %K'),
                '-t' if login_deadline is not None else '-T',
                resolved['alias'],
            ]
            if login_deadline is not None:
                if time.time() >= login_deadline:
                    raise TimeoutError('grant expired')
                command = f'test "$(id -un)" = {resolved["user"]} && test "$(date +%s)" -lt {int(login_deadline)}'
                return subprocess.call([*argv, command + ' && exec "$SHELL" -l'], env=ssh_env())
            if request is None:
                result = subprocess.run(
                    [*argv, 'id -un'],
                    env=ssh_env(),
                    check=True,
                    timeout=15,
                    stdin=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    text=True,
                )
                key = (folder / 'observed').read_text()
                if result.stdout.rstrip('\n') != resolved['user'] or not KEY.fullmatch(key):
                    raise ValueError('unknown SSH identity')
                return resolved | {'host_id': key}
            helper = 'remote.py' if request['op'] in ('roster', 'locate') else 'install.py'
            if request['op'] == 'launch':
                helper = 'launch_remote.py'
            source = resources.files('brain_dongle.console').joinpath(helper).read_text()
            if request['op'] == 'provider':
                # Share the pinned installation and receipt checks without loading
                # any Python modules from the company checkout.
                source = source.split("if __name__ == '__main__':")[0]
                source += resources.files('brain_dongle.console').joinpath('provider.py').read_text()
            if request['deadline'] <= time.time():
                raise TimeoutError('grant expired')
            with tempfile.TemporaryFile() as response:
                subprocess.run(
                    [*argv, 'python3 -I -c ' + shlex.quote(source)],
                    env=ssh_env(),
                    input=json.dumps(request),
                    text=True,
                    stdout=response,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=45,
                )
                if response.tell() > 2**20:
                    raise ValueError('roster too large')
                response.seek(0)
                return json.load(response)

    def verify_host(self, target):
        return self._connect(target)

    def roster(self, target, *, deadline, labels=False, progress=False, updates=False, herdr_session='default'):
        request = {
            'op': 'roster',
            'target': {'user': target['user']},
            'deadline': deadline,
            'labels': labels,
            'progress': progress,
            'updates': updates,
            'herdr_session': herdr_session,
        }
        return self._connect(target, request=request)

    def locate(self, target, selection, deadline):
        request = {
            'op': 'locate',
            'target': {'user': target['user']},
            'deadline': deadline,
            'selection': selection,
            'herdr_session': selection['herdr_session'],
        }
        return self._connect(target, request=request)

    def login(self, target, *, deadline):
        return self._connect(target, login_deadline=deadline)

    def _client_request(self, target, op, deadline, **params):
        sources = {
            name: resources.files('brain_dongle.console').joinpath(name).read_text()
            for name in ('bridge.py', 'client.py')
        }
        request = {'target': target, 'op': op, 'deadline': deadline, **params}
        if op in ('install', 'uninstall'):
            request['sources'] = sources
        else:
            request['hashes'] = {name: hashlib.sha256(body.encode()).hexdigest() for name, body in sources.items()}
        return self._connect(target, request=request)

    def launch(self, target, *, deadline, action, **params):
        return self._client_request(target, 'launch', deadline, action=action, **params)

    def install_clients(self, target, *, deadline, questions, updates, remove=False):
        return (
            self._client_request(
                target, 'uninstall' if remove else 'install', deadline, questions=questions, updates=updates
            ).get('status')
            == 'ok'
        )

    def clients(self, target, *, deadline, questions, updates):
        return self._client_request(target, 'clients', deadline, questions=questions, updates=updates)

    def deliver_connected(self, *, target, until, request_id, kind, text, revision):
        return self._client_request(
            target,
            'deliver_connected',
            until.timestamp(),
            request_id=request_id,
            kind=kind,
            text=text,
            revision=revision,
        ).get('status', 'unknown')

    def check_receipt(self, *, target, request_id, kind, revision=1):
        return self._client_request(
            target, 'check_receipt', time.time() + 15, request_id=request_id, kind=kind, revision=revision
        ).get('status', 'unknown')

    def provider(self, target, *, action, deadline, **params):
        return self._client_request(target, 'provider', deadline, action=action, **params)
