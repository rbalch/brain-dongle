"""Use a synthetic Herdr snapshot. Only disposable PostgreSQL and fake SSH."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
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
        declined = run(*setup, answers=['acme', 'no'])
        before = run('list')
        result = {'declined': declined, 'before': before, 'early_reads': list(reads)}
        result['approved'] = run(*setup, answers=['acme', 'approve'])
        result['listed'] = run('list')
        result['reads'] = reads
        with db.connect(url) as conn:
            count = conn.execute('select count(*) from console_watch').fetchone()
            assert count is not None
            result['watches'] = count[0]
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
            return setup_checks(home, cluster.start())
        finally:
            cluster.close()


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
                'panes': rows,
                'layouts': [],
            }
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
