"""Exercise the decision service used by the terminal and personal Slack."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path

NOW = datetime(2026, 12, 28, 15, tzinfo=UTC)
PHONE = {'workspace': 'personal', 'channel': 'decisions', 'user': 'owner'}
DRAFT = 'Investigate the upgrade failure. Leave files unchanged.'
EDIT = 'Also check the last migration. Leave files unchanged.'


class Box:
    """Stand in for named SSH operations. No real hosts or credentials."""

    def __init__(self):
        self.sent = []
        self.attempts = []
        self.swap_question = False
        self.targets = {}
        self.lose_receipt = False

    def inspect(self, host):
        return dict(self.targets[host])

    def deliver(self, *, target, text, request_id):
        current = self.targets[target['host']]
        self.attempts.append(target['host'])
        if self.swap_question:
            current['question'] = 'replacement'
        if target != current:
            return 'changed'
        self.sent.append((target['host'], target['session'], text, str(request_id) if request_id else ''))
        if self.lose_receipt:
            raise TimeoutError('synthetic lost response')
        return 'received'


def exercise(url, connect, service):
    data = {}
    box = Box()
    clock = [NOW]

    def open_console(conn):
        return service(conn, box=box, now=lambda: clock[0])

    with connect(url) as conn:
        console = open_console(conn)

        def company_thread(target):
            return {
                'workspace': target['company'],
                'channel': 'release',
                'ts': '17',
                'pr_remote': target['remote'],
                'pr': 42,
            }

        def watch(company, phone='review'):
            host = company + '-dev'
            target = {
                'company': company,
                'host': host,
                'host_id': 'key-' + company,
                'account': company + '-user',
                'remote': company + '/payments',
                'worktree': '/demo/payments',
                'branch': 'fix/upgrade',
                'head': 'a' * 40,
                'session': 'claude-01',
                'question': 'request-1',
                'pr': 42,
            }
            box.targets[host] = target
            # A trusted owner configures the watch. Evidence cannot set policy.
            console.add_watch(
                target=target.copy(),
                thread=company_thread(target),
                reads=['check', 'question', 'thread'],
                interval_seconds=60,
                until=NOW + timedelta(hours=1),
                policy={'display': 'full', 'retain': 'full', 'model': False, 'phone': phone},
                personal=PHONE.copy(),
            )
            return target

        def observe(target):
            return console.observe(
                target=target.copy(),
                check='upgrade failed',
                draft=DRAFT,
                thread=company_thread(target),
            )

        def approve(item, actor=None):
            console.decide(item['id'], item['revision'], 'approve', actor=actor or {'terminal': 'owner'})

        def thread(item):
            return {**PHONE, 'thread': 'thread-' + str(item['id']), 'message': 'prompt-' + str(item['id'])}

        acme = watch('acme')
        north = watch('north', 'alert')
        first = observe(acme)
        other = observe(north)
        observe(acme)
        data['items'] = sorted((row['company'], str(row['id'])) for row in console.inbox())
        data['before'] = len(box.sent)
        data['alert'] = console.phone_preview(other['id'])
        data['off'] = console.phone_preview(observe(watch('orchard', 'off'))['id'])
        console.bind_prompt(first['id'], first['revision'], **thread(first))
        for field in ('workspace', 'channel', 'thread', 'message', 'user'):
            approve(first, {**thread(first), field: 'different'})
        data['wrong_identity'] = len(box.sent)

        console.decide(first['id'], first['revision'], 'edit', actor=thread(first), text=EDIT)
        approve(first, thread(first))
        data['old_button'] = len(box.sent)
        revised = console.detail(first['id'])
        data['draft'] = [revised['revision'], revised['draft']]
        approve(revised)
        approve(revised)
        data['approved'] = list(box.sent)
        box.sent.clear()

        box.attempts.clear()
        for field in ('session', 'question', 'head', 'account', 'worktree', 'host_id'):
            target = watch('changed-' + field)
            item = observe(target)
            target[field] = 'b' * 40
            approve(item)
            data['changed_' + field] = len(box.attempts)

        racing = observe(watch('racing'))
        box.swap_question = True
        approve(racing)
        box.swap_question = False
        data['race'] = [console.detail(racing['id'])['state'], list(box.attempts), len(box.sent)]

        denied = observe(watch('denied'))
        console.decide(denied['id'], denied['revision'], 'deny', actor={'terminal': 'owner'})
        approve(denied)
        data['denied'] = len(box.sent)
        mobile = observe(watch('mobile'))
        console.bind_prompt(mobile['id'], mobile['revision'], **thread(mobile))
        approve(mobile, thread(mobile))
        data['mobile'] = list(box.sent)
        approve(mobile)
        data['after_terminal'] = list(box.sent)
        box.sent.clear()
        lost = observe(watch('lost'))
        box.lose_receipt = True
        approve(lost)
        data['before_restart'] = len(box.sent)

    with connect(url) as conn:
        console = open_console(conn)
        box.lose_receipt = False
        approve(lost)
        data['recovered'] = [console.detail(lost['id'])['state'], len(box.sent)]
        box.sent.clear()
        clock[0] += timedelta(days=1)
        approve(other)
        data['expired'] = len(box.sent)
    return data


def snapshot():
    from tests.postgres_cluster import PostgresCluster

    from brain_dongle import cli, db

    for name in list(os.environ):
        if name.startswith(('PG', 'BDONGLE_', 'SLACK_', 'GITHUB_', 'SSH_')):
            del os.environ[name]
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='bd-console-') as home:
        os.environ.update(HOME=home, BDONGLE_CONFIG=str(Path(home) / 'empty.toml'), PGHOST=home)
        os.environ['BDONGLE_DATABASE_URL'] = f'host={home} dbname=unused'
        out = io.StringIO()
        with redirect_stdout(out):
            cli.build_parser().print_help()
        data = {'help': out.getvalue()}
        if find_spec('brain_dongle.console') is None:
            return data
        service = import_module('brain_dongle.console').ConsoleService
        root = Path(home) / 'cluster'
        root.mkdir()
        cluster = PostgresCluster(root)
        try:
            url = cluster.start()
            with db.connect(url) as conn:
                db.migrate(conn, db.default_migrations_dir())
            data.update(exercise(url, db.connect, service))
        finally:
            cluster.close()
        return data


class Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = subprocess.run(
            ['uv', 'run', '--locked', 'python', '-m', 'features.agent-console.acceptance'],
            capture_output=True,
            text=True,
            check=True,
            timeout=100,
        )
        cls.data = json.loads(result.stdout)

    def observed(self, key):
        if key not in self.data:
            self.fail('The shared console service is missing')
        return self.data[key]

    def test_terminal_entry_point(self):
        commands = [
            line.split()[0] for line in self.data['help'].splitlines() if line.startswith('    ') and line.strip()
        ]
        self.assertTrue('console' in commands, 'bdongle has no console command')

    def test_same_pr_number_stays_separate_and_repeated_poll_groups(self):
        items = self.observed('items')
        self.assertEqual([row[0] for row in items], ['acme', 'north'])
        self.assertNotEqual(items[0][1], items[1][1])

    def test_observing_never_dispatches(self):
        self.assertEqual(self.observed('before'), 0)

    def test_alert_only_omits_context_and_controls(self):
        self.assertEqual(self.observed('alert'), {'text': 'A decision needs your attention.'})

    def test_disabled_phone_sends_nothing(self):
        self.assertIsNone(self.observed('off'))

    def test_personal_button_checks_each_identity(self):
        self.assertEqual(self.observed('wrong_identity'), 0)

    def test_phone_edit_replaces_draft_and_expires_button(self):
        self.assertEqual(self.observed('draft'), [2, EDIT])
        self.assertEqual(self.observed('old_button'), 0)

    def test_terminal_approval_delivers_exact_revision_once(self):
        sent = self.observed('approved')
        self.assertEqual([row[:3] for row in sent], [['acme-dev', 'claude-01', EDIT]])
        self.assertTrue(sent[0][3])

    def test_changed_target_blocks_delivery(self):
        for field in ('session', 'question', 'head', 'account', 'worktree', 'host_id'):
            self.assertEqual(self.observed('changed_' + field), 0, field)

    def test_replaced_question_at_delivery_requires_fresh_review(self):
        self.assertEqual(self.observed('race'), ['changed', ['racing-dev'], 0])

    def test_denial_closes_request(self):
        self.assertEqual(self.observed('denied'), 0)

    def test_phone_approval_consumes_terminal_revision(self):
        sent = self.observed('mobile')
        self.assertEqual([row[:3] for row in sent], [['mobile-dev', 'claude-01', DRAFT]])
        self.assertEqual(self.observed('after_terminal'), sent)
        self.assertTrue(sent[0][3])
        self.assertNotIn(sent[0][3], [row[3] for row in self.observed('approved')])

    def test_unknown_outcome_survives_restart_without_replay(self):
        self.assertEqual(self.observed('before_restart'), 1)
        self.assertEqual(self.observed('recovered'), ['unknown', 1])

    def test_expired_request_cannot_run(self):
        self.assertEqual(self.observed('expired'), 0)


if __name__ == '__main__':
    print(json.dumps(snapshot()))
