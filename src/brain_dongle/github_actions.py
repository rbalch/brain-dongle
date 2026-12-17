"""Resolve supported GitHub PR commands using authenticated, read-only metadata."""

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from time import monotonic
from typing import Any
from urllib.parse import quote

HELP = (
    'GitHub forms use gh pr view|edit|merge NUMBER --repo github.com/OWNER/REPO.'
    ' View accepts optional --comments. Edit requires --title WORD.'
    ' Merge requires one of --merge, --squash or --rebase followed by --match-head-commit FULL_SHA.'
    ' The repository must match the trusted remote.'
)

_REPO = re.compile(r'github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+', re.ASCII | re.IGNORECASE)
_NUMBER = re.compile(r'[1-9][0-9]{0,9}')
_SHA = re.compile(r'[0-9a-f]{40}')
_WORD = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,99}')
_BRANCH = re.compile(r'[A-Za-z0-9][A-Za-z0-9_./-]{0,254}')
_OPERATORS_ONLY = frozenset({'develop', 'main'})


class GitHubError(ValueError):
    """GitHub syntax or metadata could not establish eligible scope."""


@dataclass(frozen=True)
class Action:
    operation: str
    number: int
    repo: str
    options: tuple[str, ...]
    head_guard: str | None = None

    def key(self, base: str) -> tuple[str, ...]:
        # PR number and guard are checked separately for each request.
        return ('gh', 'pr', self.operation, self.repo, base, *self.options)


@dataclass(frozen=True)
class PullRequest:
    number: int
    base: str
    head: str


def parse(argv: tuple[str, ...], remote: str) -> Action:
    if len(argv) < 6:
        raise GitHubError('GitHub action requires a numeric PR and explicit trusted --repo')
    _, _, operation, number, selector, repo, *options = argv
    if not _NUMBER.fullmatch(number) or int(number) > 2**31 - 1:
        raise GitHubError('GitHub action requires a positive numeric PR')
    if selector != '--repo' or not _REPO.fullmatch(repo) or repo.lower() != remote.lower():
        raise GitHubError('GitHub action requires --repo matching the trusted github.com repository')

    pr = Action(operation, int(number), repo.lower(), tuple(options))
    if operation == 'view' and options in ([], ['--comments']):
        return pr
    if operation == 'edit' and len(options) == 2 and options[0] == '--title' and _WORD.fullmatch(options[1]):
        return pr
    if operation == 'merge':
        if not options or options[0] not in ('--merge', '--squash', '--rebase'):
            raise GitHubError('GitHub merge requires an explicit supported merge strategy')
        if len(options) < 3:
            raise GitHubError('GitHub merge requires a full head guard')
        if len(options) == 3 and options[1] == '--match-head-commit' and _SHA.fullmatch(options[2]):
            return Action(operation, pr.number, pr.repo, (options[0], '--match-head-commit'), options[2])
    raise GitHubError('unsupported GitHub PR arguments')


def _get(endpoint: str, ends_at: float | None) -> object:
    # Use the operator's gh authentication. Do not read Git configuration from the requested cwd.
    exe = shutil.which('gh')
    if exe is None or not os.path.isabs(exe):
        raise GitHubError('GitHub lookup unavailable')
    gh_settings = {'GH_CONFIG_DIR', 'GH_TOKEN', 'GITHUB_TOKEN'}
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(('GH_', 'GIT_', 'GITHUB_')) or key in gh_settings
    }
    env.update(GH_PROMPT_DISABLED='1', GH_NO_UPDATE_NOTIFIER='1', GH_NO_EXTENSION_UPDATE_NOTIFIER='1')
    timeout = 1 if ends_at is None else min(1, ends_at - monotonic())
    if timeout <= 0:
        raise GitHubError('GitHub lookup exceeded the approval deadline')
    try:
        result = subprocess.run(
            [exe, 'api', '--hostname', 'github.com', '--method', 'GET', endpoint],
            cwd='/',
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise GitHubError('GitHub lookup unavailable') from None
    try:
        return json.loads(result.stdout)
    except (ValueError, RecursionError):
        raise GitHubError('invalid GitHub metadata') from None


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GitHubError('invalid GitHub metadata')
    return value


def _pull(endpoint: str, action: Action, ends_at: float | None) -> PullRequest:
    data = _object(_get(endpoint, ends_at))
    base = _object(data.get('base'))
    repo = _object(base.get('repo')).get('full_name')
    target = base.get('ref')
    head = _object(data.get('head')).get('sha')
    if (
        type(data.get('number')) is not int
        or data['number'] != action.number
        or not isinstance(repo, str)
        or 'github.com/' + repo.lower() != action.repo
        or not isinstance(target, str)
        or not _BRANCH.fullmatch(target)
        or '..' in target
        or target.endswith('.')
        or any(not part or part.startswith('.') or part.endswith('.lock') for part in target.split('/'))
        or not isinstance(head, str)
        or not _SHA.fullmatch(head)
    ):
        raise GitHubError('invalid GitHub metadata')
    if action.operation == 'merge' and (
        data.get('state') != 'open'
        or data.get('draft') is not False
        or 'auto_merge' not in data
        or data['auto_merge'] is not None
        or data.get('mergeable') is not True
        or data.get('mergeable_state') != 'clean'
    ):
        raise GitHubError(f'GitHub PR #{action.number} needs verified immediate merge readiness')
    return PullRequest(action.number, target, head)


def resolve(action: Action, *, ends_at: float | None = None) -> PullRequest:
    endpoint = 'repos/' + action.repo.removeprefix('github.com/')
    pull_path = f'{endpoint}/pulls/{action.number}'
    pull = _pull(pull_path, action, ends_at)
    if pull.base in _OPERATORS_ONLY:
        raise GitHubError(f'GitHub PR #{pull.number} has human-only base {pull.base!r}')
    if action.head_guard is not None and action.head_guard != pull.head:
        raise GitHubError(
            f'GitHub PR #{pull.number} has a stale head guard for base {pull.base!r} (current {pull.head})'
        )
    base = quote(pull.base, safe='')
    branch = _object(_get(f'{endpoint}/branches/{base}', ends_at))
    if branch.get('name') != pull.base or type(branch.get('protected')) is not bool:
        raise GitHubError('invalid GitHub metadata for base protection')
    protected_reason = f'GitHub PR #{pull.number} has protected base {pull.base!r}'
    if branch['protected']:
        raise GitHubError(protected_reason)
    # Read active rules as well as classic branch protection, including inherited rules and merge queues.
    rules = _get(f'{endpoint}/rules/branches/{base}', ends_at)
    if not isinstance(rules, list):
        raise GitHubError('invalid GitHub metadata for base rules')
    if rules:
        raise GitHubError(protected_reason)
    current = _pull(pull_path, action, ends_at)
    if current.base != pull.base or (action.head_guard is not None and current.head != pull.head):
        raise GitHubError(f'GitHub PR #{pull.number} head or base changed during lookup')
    return current
