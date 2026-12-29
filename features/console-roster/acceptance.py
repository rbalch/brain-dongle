"""Use a synthetic Herdr snapshot. Only disposable PostgreSQL and fake SSH."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch


def agent(n, kind, status, folder=None):
    return {
        'agent': kind,
        'agent_status': status,
        'workspace_id': 'w1',
        'tab_id': f'w1:t{n}',
        'pane_id': f'w1:p{n}',
        'terminal_id': f'term-{n}',
        'focused': False,
        'revision': 1,
        'foreground_cwd': folder,
        'agent_session': {
            'kind': 'id',
            'agent': kind,
            'source': 'client',
            'value': f'09119228-c450-4c15-8cf8-001011f883f{n}',
        },
        'title': 'PRIVATE_TASK',
        'terminal_title': 'PRIVATE_TITLE',
        'tokens': {'text': 'PRIVATE_TOKEN'},
    }


def setup_checks(home, url):
    from brain_dongle import cli, db

    os.environ['BDONGLE_DATABASE_URL'] = url
    with db.connect(url) as conn:
        db.migrate(conn, db.default_migrations_dir())
    reads = []

    class Box:
        def resolve(self, alias):
            return {'alias': alias, 'host': 'dev.acme.invalid', 'port': 22, 'user': 'worker'}

        def roster(self, target, **kwargs):
            reads.append(target['host'])
            return {
                'status': 'ok',
                'agents': [
                    {
                        'agent': 'Codex',
                        'state': 'working',
                        'workspace_id': 'w1',
                        'tab_id': 'w1:t1',
                        'pane_id': 'w1:p1',
                        'session': '09119228-c450-4c15-8cf8-001011f883f1',
                    }
                ],
            }

        def verify_host(self, target):
            return target | {'host_id': 'ssh-ed25519 ' + 'A' * 68}

    def run(*args, answers=()):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out), patch('builtins.input', side_effect=answers):
            code = cli.main(['console', *args])
        return code, out.getvalue().lower()

    with (
        chdir(home),
        patch('brain_dongle.commands.console.SSHBox', Box),
        patch.object(subprocess, 'Popen', side_effect=AssertionError('unexpected process')),
    ):
        setup = ('setup', 'acme-dev')
        declined = run(*setup, answers=['demo', 'no'])
        before = run('list')
        result = {'declined': declined, 'before': before, 'early_reads': list(reads)}
        result['approved'] = run(*setup, answers=['demo', 'approve'])
        result['listed'] = run('list')
        result['reads'] = reads
        with db.connect(url) as conn:
            count = conn.execute('select count(*) from console_watch').fetchone()
            assert count is not None
            result['watches'] = count[0]
        return result


def job_checks(url):
    """Drive the shared console service. The fake receiver owns the live request."""
    from brain_dongle import db
    from brain_dongle.console import ConsoleService

    if not hasattr(ConsoleService, 'register_box'):
        return {}
    phone = {'workspace': 'TDEMO', 'channel': 'CDEMO', 'user': 'UOWNER'}
    owner = {'terminal': 'owner'}
    policy = {
        'display': 'full',
        'retain': 'full',
        'phone': 'review',
        'model': False,
        'archive': True,
        'audience': True,
        'agent_write': True,
    }
    now = datetime(2026, 12, 28, 16, tzinfo=UTC)
    deadline = now + timedelta(hours=1)
    received = []
    targets = {}
    current = {}
    result = {}

    class Receiver:
        def deliver(self, *, target, text, request_id):
            if target != current.get(target['host']):
                return 'changed'
            received.append([target['host'], target['session'], target.get('question'), text])
            return 'received'

    def open_service(conn):
        return ConsoleService(conn, box=Receiver(), now=lambda: now)

    with db.connect(url) as conn:
        service = open_service(conn)
        for n, (company, host, kind) in enumerate(
            [('acme', 'build', 'Claude'), ('acme', 'test', 'Codex'), ('north', 'other', 'Codex')], 1
        ):
            target = {
                'company': company,
                'host': host,
                'user': 'worker',
                'port': 22,
                'alias': host,
                'host_id': 'ssh-ed25519 ' + chr(65 + n) * 68,
            }
            key = service.register_box(target=target, policy=policy, personal=phone, until=deadline)
            row = {
                'herdr_session': 'default',
                'workspace_id': 'w1',
                'pane_id': 'w1:p1',
                'tab_id': 'w1:t1',
                'state': 'idle',
                'agent': kind,
                'session': f'496a4cdc-69e1-4893-91ac-b685e27e018{n}',
                'account': f'{company}-{kind.lower()}',
                'can_answer': True,
                'can_assign': True,
            }
            service.refresh_box(key, [row])
            targets[host] = {'box': key, **target, **row}
            current[host] = targets[host].copy()
        source = targets['build']
        service.assign(target=targets['test'], text='Check payment retries.', actor=owner)
        result['assignment'] = received.copy()
        received.clear()

        current['build']['question'] = 'q1'
        item = service.question(target=current['build'].copy(), text='Reuse the table?', until=deadline)
        prompt = {**phone, 'thread': '1700000000.000001', 'message': '1700000000.000001'}
        service.bind_prompt(item['id'], item['revision'], **prompt)

        def answer(actor, text):
            service.answer(item['id'], item['revision'], text=text, actor=actor)

        # The terminal has exited. Slack must be able to answer on its own connection.
        with db.connect(url) as slack_conn:
            service = open_service(slack_conn)
            answer(prompt | {'user': 'UOTHER'}, 'No')
            result['wrong_user'] = received.copy()
            answer(prompt, 'Use the existing table.')
            answer(prompt, 'Replay')
        service = open_service(conn)
        answer(owner, 'Too late')
        result['answer'] = received.copy()
        result['untracked'] = len(service.jobs())
        received.clear()

        current['build']['question'] = 'q2'
        item = service.question(target=current['build'].copy(), text='Retry now?', until=deadline)
        current['build']['question'] = 'q3'
        answer(owner, 'Yes')
        result['replaced'] = received.copy()
        current['build'] = source.copy()
        current['build']['question'] = 'q4'
        item = service.question(target=current['build'].copy(), text='Use a sandbox?', until=deadline)
        current['build']['account'] = 'other-account'
        answer(owner, 'Yes')
        result['wrong_account'] = received.copy()
        current['build'] = source.copy()
        current['build']['question'] = 'feedback-1'
        item = service.feedback(
            target=current['build'].copy(), state='proposed', text='Ask for timeout tests.', until=deadline
        )
        answer(owner, 'Cover a duplicate charge too.')
        previous = item
        current['build']['question'] = 'feedback-2'
        service.feedback(
            target=current['build'].copy(),
            state='proposed',
            text='Test timeouts and duplicate charges.',
            until=deadline,
            replaces=previous['id'],
        )
        answer(owner, 'Yes')
        result['feedback'] = received.copy()
        received.clear()
        current['build'] = source.copy()
        goal = 'Check payment retries.'
        job = service.track(target=source, goal=goal)
        draft = 'Check retry counts and report back.'
        service.handoff(job, target=targets['other'], text=draft, actor=owner)
        result['cross_company'] = received.copy()
        service.handoff(job, target=targets['test'], text=draft, actor=owner)
        result['handoff'] = received.copy()

        # Two projects on one box have PR 42. Only one needs a new reviewer.
        def coverage(repo, existing):
            return service.enable_feedback(
                target=targets['test'],
                provider='github.com',
                account='acme-dev',
                repo=repo,
                existing=existing,
                until=deadline,
                actor=owner,
            )

        watched = coverage('acme/payments', True)
        fresh = coverage('acme/web', False)
        result['reuse'] = bool(service.claim_review(watched, pr=42, head='a' * 40, event='e1'))
        result['first_claim'] = bool(service.claim_review(fresh, pr=42, head='a' * 40, event='e2'))
        service.refresh_box(source['box'], [])
    with db.connect(url) as conn:
        service = open_service(conn)
        result['repeat_claim'] = bool(service.claim_review(fresh, pr=42, head='a' * 40, event='e3'))
        result['new_claim'] = bool(service.claim_review(fresh, pr=42, head='b' * 40, event='e4'))
        entries = service.jobs()
        result['jobs'] = [[row['id'] == job, row['goal'], row['owner']['host']] for row in entries]
    return result


def exercise_cli():
    from tests.postgres_cluster import PostgresCluster

    for name in list(os.environ):
        if name.startswith(('PG', 'BDONGLE_', 'SLACK_', 'GITHUB_', 'SSH_', 'HERDR_')):
            del os.environ[name]
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='roster-') as home:
        os.environ.update(HOME=home, BDONGLE_CONFIG=str(Path(home) / 'empty.toml'), PGHOST=home)
        cluster = PostgresCluster(Path(home))
        try:
            url = cluster.start()
            result = setup_checks(home, url)
            with patch.object(subprocess, 'Popen', side_effect=AssertionError('unexpected process')):
                result.update(job_checks(url))
            return result
        finally:
            cluster.close()


def workspace_checks():
    """Exercise the launch plan before it can touch Herdr or send a goal."""
    from brain_dongle import console

    if not hasattr(console, 'plan_start'):
        return {}
    repo = '/demo/code/catalog'
    session = '0bd146c0-4d14-4872-8c11-5cc92a3db657'
    workspace = {'id': 'w7', 'label': 'Store', 'checkout': repo, 'tabs': ['Work', 'Orchestrator']}
    planner = {'agent': 'Claude', 'session': session, 'state': 'idle', 'mode': 'plan'}

    def plan(*workspaces, paths=(repo,), client='Codex'):
        calls = []

        def lookup(project):
            calls.append(['lookup', project])
            return list(paths)

        def default_client():
            calls.append(['default'])
            return client

        result = console.plan_start(
            project='catalog', workspaces=list(workspaces), lookup=lookup, default_client=default_client
        )
        return {**result, 'calls': calls}

    running = workspace | {'tabs': [*workspace['tabs'], 'Planner'], 'planner': planner}
    return {
        'fresh': plan(),
        'custom': plan(workspace),
        'reuse': plan(running),
        'busy': plan(running | {'planner': planner | {'state': 'working'}}),
        'retry': plan(running | {'tabs': ['Work', 'Planner'], 'pending_tabs': ['Seshat', 'Watch']}),
        'ambiguous': plan(workspace, workspace | {'id': 'w8', 'checkout': '/demo/other/catalog'}),
        'no_default': plan(client=None),
        'missing': plan(paths=()),
    }


def snapshot():
    from brain_dongle.console import remote

    data = exercise_cli()
    rows = [
        agent(1, 'Codex', 'working', '/demo/app'),
        agent(2, 'Claude', 'blocked', '/demo/app'),
        agent(3, 'Codex', 'done', '/demo/notes') | {'agent_session': None},
    ]
    calls = []
    head = 'a' * 40
    offline = False

    def fake_run(*argv, **kwargs):
        calls.append(argv)
        if argv == ('herdr', 'api', 'snapshot'):
            if offline:
                raise OSError('PRIVATE_ERROR')
            snap = {
                'version': '0.8.2',
                'protocol': 1,
                'agents': rows,
                'workspaces': [{'workspace_id': w, 'label': 'PRIVATE_LABEL'} for w in ('w1', 'w2')],
                'tabs': [
                    {'tab_id': r['tab_id'], 'workspace_id': r['workspace_id'], 'label': r['tab_id']} for r in rows
                ],
                'panes': [
                    *rows,
                    {
                        'workspace_id': 'w1',
                        'tab_id': 'w1:t9',
                        'pane_id': 'w1:p9',
                        'terminal_id': 'term-9',
                        'agent': None,
                        'agent_status': 'unknown',
                        'focused': False,
                        'revision': 1,
                    },
                ],
                'layouts': [],
            }
            snap['tabs'].append({'workspace_id': 'w1', 'tab_id': 'w1:t9', 'label': 'Watch'})
            return json.dumps({'result': {'type': 'session_snapshot', 'snapshot': snap}})
        if argv[:3] == ('git', '-C', '/demo/notes'):
            raise subprocess.CalledProcessError(128, argv)
        if argv[:3] == ('git', '-C', '/demo/app'):
            return {
                ('rev-parse', '--show-toplevel'): '/demo/app',
                ('rev-parse', 'HEAD'): head,
                ('branch', '--show-current'): 'topic',
            }[argv[3:]]
        raise AssertionError(f'Unexpected remote operation: {argv[0]}')

    def read():
        return remote.handle({'op': 'roster', 'target': {'user': 'worker'}, 'deadline': 4102444800})

    with (
        patch.object(remote, 'run', fake_run),
        patch.object(remote.shutil, 'which', lambda name: name if name in ('herdr', 'git') else None),
        patch.object(remote.pwd, 'getpwuid', return_value=type('User', (), {'pw_name': 'worker'})),
        patch.object(subprocess, 'Popen', side_effect=AssertionError('unexpected process')),
    ):
        data['workspace'] = workspace_checks()
        data['first'] = read()
        rows.pop(1)
        rows[0] = rows[0] | {'pane_id': 'w2:p1', 'workspace_id': 'w2', 'tab_id': 'w2:t1'}
        path_ref = {'agent': 'Claude', 'kind': 'path', 'value': '/PRIVATE_SESSION', 'source': 'client'}
        rows.append(agent(4, 'Claude', 'idle') | {'agent_session': path_ref})
        head = 'b' * 40
        data['later'] = read()
        rows.clear()
        data['empty'] = read()
        offline = True
        data['offline'] = read()
    data['calls'] = calls
    return data


class Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = subprocess.run(
            ['uv', 'run', '--locked', 'python', '-m', 'features.console-roster.acceptance'],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        cls.data = json.loads(result.stdout)

    def observed(self, field):
        self.assertIn(field, self.data, 'The console has no box registration for connected agents')
        return self.data[field]

    def start(self, case):
        plans = self.data['workspace']
        if case not in plans:
            self.fail('The console cannot plan a workspace from a project goal')
        return plans[case]

    def test_new_workspace_plans_with_the_configured_client(self):
        plan = self.start('fresh')
        self.assertEqual(plan['calls'], [['lookup', 'catalog'], ['default']])
        self.assertEqual(plan['checkout'], '/demo/code/catalog')
        self.assertEqual(plan['add_tabs'], ['Work', 'Planner', 'Seshat', 'Watch'])
        self.assertEqual(plan['launch'], {'role': 'Planner', 'client': 'Codex', 'mode': 'plan'})

    def test_existing_planner_precedes_folder_lookup_and_default(self):
        plan = self.start('reuse')
        self.assertEqual(plan['calls'], [])
        self.assertEqual(plan['session'], '0bd146c0-4d14-4872-8c11-5cc92a3db657')
        self.assertEqual(plan['add_tabs'], [])
        self.assertIsNone(plan['launch'])

    def test_custom_workspace_needs_only_a_planner(self):
        plan = self.start('custom')
        self.assertEqual(plan['calls'], [['default']])
        self.assertEqual(plan['workspace'], 'w7')
        self.assertEqual(plan['add_tabs'], ['Planner'])
        self.assertEqual(plan['launch']['client'], 'Codex')

    def test_partial_setup_does_not_duplicate_tabs(self):
        plan = self.start('retry')
        self.assertEqual(plan['session'], '0bd146c0-4d14-4872-8c11-5cc92a3db657')
        self.assertEqual(plan['calls'], [])
        self.assertIsNone(plan['launch'])
        self.assertEqual(plan['workspace'], 'w7')
        self.assertEqual(plan['add_tabs'], ['Seshat', 'Watch'])

    def test_busy_planner_stays_in_place(self):
        plan = self.start('busy')
        self.assertEqual(plan['status'], 'busy')
        self.assertEqual(plan['calls'], [])
        self.assertEqual(plan['add_tabs'], [])
        self.assertIsNone(plan['launch'])

    def test_ambiguous_workspace_needs_a_choice(self):
        plan = self.start('ambiguous')
        self.assertEqual(plan['status'], 'choose')
        self.assertEqual(plan['calls'], [])
        self.assertEqual(plan['add_tabs'], [])
        self.assertIsNone(plan['launch'])

    def test_no_config_does_not_guess_a_client(self):
        plan = self.start('no_default')
        self.assertEqual(plan['status'], 'configure')
        self.assertIsNone(plan['launch'])

    def test_missing_repo_does_not_launch(self):
        plan = self.start('missing')
        self.assertEqual(plan['calls'], [['lookup', 'catalog']])
        self.assertEqual(plan['status'], 'missing')
        self.assertEqual(plan['add_tabs'], [])
        self.assertIsNone(plan['launch'])

    def test_assign_to_existing_codex_without_tracking(self):
        self.assertEqual(
            self.observed('assignment'),
            [['test', '496a4cdc-69e1-4893-91ac-b685e27e0182', None, 'Check payment retries.']],
        )

    def test_only_the_owner_can_answer(self):
        self.assertEqual(self.observed('wrong_user'), [])

    def test_slack_answer_consumes_question_on_both_screens(self):
        self.assertEqual(
            self.observed('answer'),
            [['build', '496a4cdc-69e1-4893-91ac-b685e27e0181', 'q1', 'Use the existing table.']],
        )

    def test_answering_does_not_create_a_job(self):
        self.assertEqual(self.observed('untracked'), 0)

    def test_replaced_question_cannot_receive_the_old_answer(self):
        self.assertEqual(self.observed('replaced'), [])

    def test_changed_client_account_blocks_delivery(self):
        self.assertEqual(self.observed('wrong_account'), [])

    def test_feedback_edit_reaches_the_original_agent_once(self):
        self.assertEqual(
            self.observed('feedback'),
            [['build', '496a4cdc-69e1-4893-91ac-b685e27e0181', 'feedback-1', 'Cover a duplicate charge too.']],
        )

    def test_handoff_stays_in_company(self):
        self.assertEqual(self.observed('cross_company'), [])

    def test_handoff_delivers_the_reviewed_instruction(self):
        self.assertEqual(
            self.observed('handoff'),
            [['test', '496a4cdc-69e1-4893-91ac-b685e27e0182', None, 'Check retry counts and report back.']],
        )

    def test_existing_reviewer_prevents_a_second_review(self):
        self.assertFalse(self.observed('reuse'))

    def test_new_notification_after_restart_does_not_duplicate_review(self):
        self.assertTrue(self.observed('first_claim'))
        self.assertFalse(self.observed('repeat_claim'))
        self.assertTrue(self.observed('new_claim'))

    def test_one_job_survives_a_closed_tab_and_restart(self):
        self.assertEqual(self.observed('jobs'), [[True, 'Check payment retries.', 'test']])

    def test_decline_does_not_read_or_save(self):
        self.assertEqual(self.data['declined'][0], 0)
        self.assertFalse(self.data['early_reads'])
        self.assertNotIn('acme-dev', self.data['before'][1])

    def test_setup_shows_the_first_agent_without_a_watch(self):
        code, output = self.data['approved']
        self.assertEqual(code, 0, output)
        self.assertIn('codex', output)
        self.assertIn('working', output)
        self.assertEqual(self.data['reads'], ['dev.acme.invalid'])
        self.assertEqual(self.data['watches'], 0)

    def test_list_remembers_the_box(self):
        code, output = self.data['listed']
        self.assertEqual(code, 0)
        self.assertIn('acme-dev', output)
        self.assertIn('codex', output)

    def test_two_agents_in_one_folder(self):
        agents = self.data['first'].get('agents', [])
        self.assertEqual(
            {(a['agent'], a['state']) for a in agents if a.get('worktree') == '/demo/app'},
            {('Claude', 'waiting'), ('Codex', 'working')},
        )

    def test_watch_tab_survives_without_becoming_an_agent(self):
        empty = self.data['empty']
        self.assertIn('w1:t9', [tab['tab_id'] for tab in empty.get('tabs', [])])
        self.assertEqual(empty['agents'], [])

    def test_done_agent_without_git_or_session_id(self):
        agents = self.data['first'].get('agents', [])
        self.assertIn(('w1:p3', 'done'), [(a['pane_id'], a['state']) for a in agents])

    def test_same_session_follows_new_head(self):
        for key, char in [('first', 'a'), ('later', 'b')]:
            agents = self.data[key].get('agents', [])
            self.assertEqual(
                [a.get('head') for a in agents if a.get('session') == '09119228-c450-4c15-8cf8-001011f883f1'],
                [char * 40],
            )

    def test_next_read_finds_starts_and_exits(self):
        self.assertCountEqual([a['pane_id'] for a in self.data['later'].get('agents', [])], ['w2:p1', 'w1:p3', 'w1:p4'])

    def test_empty_differs_from_unreachable(self):
        self.assertEqual(self.data['empty'].get('status'), 'ok')
        self.assertEqual(self.data['empty']['agents'], [])
        self.assertEqual(self.data['offline'].get('status'), 'unknown')

    def test_private_fields_stay_on_box(self):
        self.assertIn(['herdr', 'api', 'snapshot'], self.data['calls'])
        self.assertNotIn('PRIVATE_', json.dumps(self.data))


if __name__ == '__main__':
    print(json.dumps(snapshot()))
