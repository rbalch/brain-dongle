#!/usr/bin/env python3
"""Publish the checked-out main commit after the release builds pass."""

import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

TAG = re.compile(r'v[0-9]{4}\.[1-9][0-9]*\.[1-9][0-9]*(?:\.(?:[2-9]|[1-9][0-9]+))?\Z')
SHA = re.compile(r'[0-9a-f]{40}\Z')
REPO = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z')


def run(*args):
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode:
        raise ValueError(f'{args[0]} command failed')
    return result.stdout


def main():
    sha = os.environ.get('GITHUB_SHA', '')
    repo = os.environ.get('GITHUB_REPOSITORY', '')
    if os.environ.get('GITHUB_EVENT_NAME') != 'push' or os.environ.get('GITHUB_REF') != 'refs/heads/main':
        raise ValueError('not a main push')
    if not SHA.fullmatch(sha) or not REPO.fullmatch(repo) or run('git', 'rev-parse', 'HEAD').strip() != sha:
        raise ValueError('invalid repository or commit')
    helper = Path(__file__).with_name('release-tag.py')
    decision = run(sys.executable, str(helper), '--rev', sha)
    parts = decision.removesuffix('\n').split(' ')
    if not decision.endswith('\n') or '\n' in decision[:-1]:
        raise ValueError('invalid tag decision')
    if len(parts) != 2 or parts[0] not in ('new', 'existing') or not TAG.fullmatch(parts[1]):
        raise ValueError('invalid tag decision')
    action, tag = parts
    components = tag[1:].split('.')
    dt.date(*(int(value) for value in components[:3]))
    date = dt.datetime.fromtimestamp(int(run('git', 'show', '-s', '--format=%ct', sha)), tz=dt.UTC).date()
    base = f'v{date.year:04d}.{date.month}.{date.day}'
    if action == 'new' and tag != base and not tag.startswith(base + '.'):
        raise ValueError('tag date mismatch')
    tags = run('git', 'tag', '--list').splitlines()
    if action == 'existing':
        if tag not in tags or run('git', 'rev-parse', '--verify', f'refs/tags/{tag}^{{commit}}').strip() != sha:
            raise ValueError('tag target mismatch')
    elif tag in tags:
        raise ValueError('tag already exists')
    pages = json.loads(run('gh', 'api', '--paginate', '--slurp', f'repos/{repo}/releases'))
    if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
        raise ValueError('invalid release lookup')
    releases = [release for page in pages for release in page]
    if any(
        not isinstance(item, dict)
        or not isinstance(item.get('tag_name'), str)
        or not isinstance(item.get('draft'), bool)
        for item in releases
    ):
        raise ValueError('invalid release entry')
    matches = [release for release in releases if release['tag_name'] == tag]
    if len(matches) > 1:
        raise ValueError('ambiguous release')
    if matches:
        target = matches[0].get('target_commitish')
        if isinstance(target, str) and SHA.fullmatch(target) and target != sha:
            raise ValueError('release target mismatch')
        if action != 'existing' or matches[0].get('draft') is not False:
            raise ValueError('conflicting release')
        print(f'{tag} already published')
        return
    args = ['gh', 'release', 'create', tag, '--target', sha, '--title', tag, '--generate-notes']
    if action == 'existing':
        args.append('--verify-tag')
    run(*args)
    print(f'published {tag}')


if __name__ == '__main__':
    try:
        main()
    except ValueError as exc:
        print(f'release publication failed: {exc}', file=sys.stderr)
        sys.exit(1)
    except (OSError, TypeError, AttributeError, OverflowError):
        print('release publication failed: invalid response or unavailable command', file=sys.stderr)
        sys.exit(1)
