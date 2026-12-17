"""An isolated gh stand-in with a request log and proposed-command sentinel."""

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import pytest

REPO = 'github.com/synthetic/sample'
BASE = 'epic-synthetic'


def head(number: int) -> str:
    return f'{number:040x}'


@dataclass
class FakeGitHub:
    data: Path
    log: Path
    sentinel: Path

    def replies(self, endpoint: str, *replies: object) -> None:
        routes = json.loads(self.data.read_text())
        routes[endpoint] = list(replies)
        self.data.write_text(json.dumps(routes))

    def pr(
        self, number: int, *, base: str = BASE, sha: str | None = None, repo: str = REPO, state: str = 'open'
    ) -> None:
        self.replies(
            f'repos/{repo.removeprefix("github.com/")}/pulls/{number}',
            {
                'number': number,
                'base': {'ref': base, 'repo': {'full_name': repo.removeprefix('github.com/')}},
                'head': {'sha': sha or head(number)},
                'state': state,
                'draft': False,
                'auto_merge': None,
                'mergeable': True,
                'mergeable_state': 'clean',
            },
        )

    def branch(self, name: str, protected: bool, repo: str = REPO) -> None:
        endpoint = f'repos/{repo.removeprefix("github.com/")}'
        branch = quote(name, safe='')
        self.replies(f'{endpoint}/branches/{branch}', {'name': name, 'protected': protected})
        self.replies(f'{endpoint}/rules/branches/{branch}', [])

    def requests(self) -> list[dict[str, str]]:
        return [json.loads(line) for line in self.log.read_text().splitlines()]


def install(path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    fake = FakeGitHub(path / 'replies.json', path / 'reads.json', path / 'executed')
    fake.data.write_text('{}')
    fake.log.touch()
    gh = path / 'gh'
    gh.write_text(
        f'#!{sys.executable}\n'
        + """
import json
import os
import sys
import time
from pathlib import Path

replies, log, sentinel = map(Path, (os.environ[key] for key in ('TEST_GH_DATA', 'TEST_GH_LOG', 'TEST_GH_EXECUTED')))
args = sys.argv[1:]
if len(args) != 6 or args[:5] != ['api', '--hostname', 'github.com', '--method', 'GET']:
    sentinel.write_text(json.dumps(args))
    sys.exit(1)

endpoint = args[5]
with log.open('a') as stream:
    print(json.dumps({'method': args[4], 'path': endpoint, 'cwd': os.getcwd()}), file=stream)
routes = json.loads(replies.read_text())
if endpoint not in routes:
    sys.exit(1)
responses = routes[endpoint]
response = responses[0]
if len(responses) > 1:
    routes[endpoint] = responses[1:]
    replies.write_text(json.dumps(routes))
if response == 'timeout':
    time.sleep(10)
elif response == 'malformed':
    print('synthetic malformed response')
else:
    print(json.dumps(response))
"""
    )
    gh.chmod(0o700)
    monkeypatch.setenv('PATH', str(path) + os.pathsep + os.environ['PATH'])
    monkeypatch.setenv('TEST_GH_DATA', str(fake.data))
    monkeypatch.setenv('TEST_GH_LOG', str(fake.log))
    monkeypatch.setenv('TEST_GH_EXECUTED', str(fake.sentinel))
    return fake
