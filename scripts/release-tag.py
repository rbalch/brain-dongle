#!/usr/bin/env python3
"""Preview the release tag using only local Git refs."""

import argparse
import datetime as dt
import re
import subprocess
import sys

TAG = re.compile(r'v([0-9]{4})\.([1-9][0-9]*)\.([1-9][0-9]*)(?:\.([1-9][0-9]*))?\Z')


def parse_tag(tag):
    match = TAG.fullmatch(tag)
    if not match:
        return None
    year, month, day, suffix = match.groups()
    try:
        dt.date(int(year), int(month), int(day))
    except ValueError:
        return None
    number = int(suffix) if suffix else 0
    if suffix and (number < 2 or str(number) != suffix):
        return None
    return int(year), int(month), int(day), number


def git(*args):
    result = subprocess.run(['git', *args], capture_output=True, text=True, check=False)
    if result.returncode:
        raise ValueError('Git could not resolve the repository or revision')
    return result.stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rev', default='HEAD')
    args = parser.parse_args()
    if args.rev.startswith('-'):
        raise ValueError('revision must not start with a dash')
    commit = git('rev-parse', '--verify', '--end-of-options', f'{args.rev}^{{commit}}')
    epoch = int(git('show', '-s', '--format=%ct', commit))
    date = dt.datetime.fromtimestamp(epoch, tz=dt.UTC).date()
    tags = git('tag', '--list').splitlines()
    on_commit = git('tag', '--points-at', commit).splitlines()
    existing = [(parsed, tag) for tag in on_commit if (parsed := parse_tag(tag)) is not None]
    if existing:
        print('existing', max(existing)[1])
        return
    base = f'v{date.year:04d}.{date.month}.{date.day}'
    if base not in tags:
        print('new', base)
        return
    suffix = 2
    while f'{base}.{suffix}' in tags:
        suffix += 1
    print('new', f'{base}.{suffix}')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, OverflowError) as exc:
        print(f'release-tag: {exc}', file=sys.stderr)
        sys.exit(1)
