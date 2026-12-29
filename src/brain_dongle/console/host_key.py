"""OpenSSH KnownHostsCommand. Never print a key or grant trust."""

import json
import sys
from pathlib import Path


def observe(folder, phase, host, port, user, kind, key):
    if phase == 'ORDER':
        return
    target = json.loads((folder / 'endpoint').read_text())
    observed = f'{kind} {key}'
    if (
        phase not in ('HOSTNAME', 'ADDRESS')
        or (host, port, user) != (target['host'], str(target['port']), target['user'])
        or observed != target.get('host_id', observed)
    ):
        raise ValueError('SSH identity changed')
    if phase == 'HOSTNAME':
        (folder / 'observed').write_text(observed)


if __name__ == '__main__':
    try:
        observe(Path(sys.argv[1]), *sys.argv[2:])
    except (ValueError, TypeError, KeyError, OSError):
        sys.exit(1)
