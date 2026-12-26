"""Exercise the viewer from a second connection while a synthetic dream waits."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path


def snapshot():
    from psycopg.conninfo import make_conninfo
    from tests.postgres_cluster import PostgresCluster
    from tests.test_dream import build, go
    from tests.test_lessons import mk_lesson, seed_evidence
    from tests.test_reflect import MODEL, seed

    from brain_dongle import cli, db, reflect

    for name in list(os.environ):
        if name.startswith(('PG', 'BDONGLE_')):
            del os.environ[name]
    cluster = PostgresCluster(Path(tempfile.mkdtemp(dir='/tmp', prefix='bd-dreamer-')))
    data: dict[str, object] = {}

    def read(label, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = cli.main(['dreamer', *args, '--plain'])
            except SystemExit as exc:
                if exc.code == 2 and "invalid choice: 'dreamer'" in err.getvalue():
                    data[label] = 'missing dreamer command'
                    return
                raise
        if code:
            raise RuntimeError(err.getvalue() or f'viewer exited {code}')
        data[label] = out.getvalue()
        data[label + '_stderr'] = err.getvalue()

    try:
        url = cluster.start()
        config = cluster.directory / 'viewer.toml'
        config.write_text(f'llm_model = "{MODEL}"\n')
        viewer = make_conninfo(url, options='-c default_transaction_read_only=on -c statement_timeout=3000')
        os.environ.update(BDONGLE_DATABASE_URL=viewer, BDONGLE_CONFIG=str(config), PGHOST=str(cluster.socket))
        with db.connect(url) as conn:
            db.migrate(conn, db.default_migrations_dir())
            read('empty')
            a, b, _ = seed(
                conn,
                ['synthetic-private-ask', 'another test', 'third test'],
                cwd='/demo/orbit',
                sid='e9397202-ae3a-46da-b9cb-13072658b734',
            )
            conn.execute("update episodes set ended_at = now() - interval '2 days'")
            worker = build(conn, replies={})
            busy = iter([0, 1, 0])

            def waiting(_seconds):
                read('waiting', 'watch')
                if conn.execute(
                    'select 1 from information_schema.columns where table_schema = current_schema()'
                    " and table_name = 'dream_runs' and column_name = 'reported_at'"
                ).fetchone():
                    conn.execute("update dream_runs set reported_at = now() - interval '5 minutes'")
                    read('stale')

            try:
                result = go(
                    worker,
                    now=datetime.now(UTC),
                    clock=lambda: datetime.now(UTC),
                    limit=2,
                    busy=lambda: next(busy),
                    sleep=waiting,
                )
                data['worker'] = [result.status, result.reflected, result.left]
                read('finished')
                read('morning', 'morning')
            finally:
                worker.stop()

            lesson = mk_lesson(conn, 'Freeze the clock.\033[2J', scope=('repo', 'orbit'), status='candidate')
            seed_evidence(conn, lesson, [(a, 'support'), (b, 'support')])
            conn.execute(
                "update lesson_evidence set verdict='rejected', why='synthetic-private-verdict', judged_at=now()"
                ' where lesson_id=%s and episode_id=%s',
                (lesson, b),
            )
            conn.execute("insert into lesson_events (lesson_id,action,episode_id) values (%s,'new',%s)", (lesson, a))
            read('activity', 'activity')
            conn.execute(
                "insert into dream_runs (status,model,prompt_version) values ('running', %s, %s)",
                (MODEL, reflect.PROMPT_VERSION),
            )
            read('legacy')
            read('during_next_run', 'morning')
            data['rows'] = conn.execute('select status, recapped_at is null from dream_runs order by id').fetchall()
            conn.execute(
                "update dream_runs set finished_at=now(),status='failed',reflected=42,error=%s where status='running'",
                ('synthetic-private-error\033[2J',),
            )
            config.write_text('')
            read('no_model', 'morning')
        return data
    finally:
        cluster.close()


class Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = subprocess.run(
            ['uv', 'run', '--locked', 'python', '-m', 'features.dreamer.acceptance'],
            capture_output=True,
            text=True,
            timeout=100,
            check=False,
        )
        if result.returncode:
            raise RuntimeError(result.stderr or f'fixture exited {result.returncode}')
        cls.data = json.loads(result.stdout)

    def test_synthetic_demo_counts_each_episode_once(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
            config = Path(tmp) / 'unused.toml'
            config.write_text('invalid TOML on purpose')
            env = {k: v for k, v in os.environ.items() if not k.startswith(('BDONGLE_', 'PG'))}
            env.update(
                BDONGLE_CONFIG=str(config),
                BDONGLE_DATABASE_URL=f'host={tmp} dbname=dreamer_test',
                PGHOST=tmp,
                LC_ALL='C',
                HOME=tmp,
            )
            result = subprocess.run(
                ['make', 'demo-dreamer'],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
                env=env,
            )
        if result.returncode and "No rule to make target 'demo-dreamer'" in result.stderr:
            self.fail('make demo-dreamer is missing')
        if result.returncode:
            raise RuntimeError(result.stderr)
        for text in ('demo', '156 / 240 processed', '148 reflected', '8 screen skips'):
            self.assertIn(text, result.stdout.lower())
        self.assertNotIn('\033', result.stdout)

    def test_no_runs_yet(self):
        self.assertIn('no runs yet', self.data['empty'].lower())

    def test_wait_shows_committed_progress_with_limit(self):
        frame = self.data['waiting'].lower()
        self.assertIn('waiting for the spark', frame)
        self.assertIn('1 / 2 processed', frame)

    def test_old_report_keeps_last_counts(self):
        frame = self.data.get('stale', 'missing progress report').lower()
        self.assertIn('no recent update', frame)
        self.assertIn('1 / 2 processed', frame)

    def test_finished_run_supersedes_wait(self):
        frame = self.data['finished'].lower()
        self.assertIn('stopped', frame)
        self.assertIn('limit', frame)
        self.assertNotIn('waiting for the spark', frame)

    def test_morning_separates_ready_from_processed(self):
        frame = self.data['morning'].lower()
        self.assertIn('stopped', frame)
        self.assertIn('1 ready', frame)
        self.assertRegex(frame, r'\b2 processed\b|\bprocessed\s+2\b')

    def test_no_model_keeps_failed_run_totals(self):
        frame = self.data['no_model'].lower()
        self.assertIn('failed', frame)
        self.assertIn('unavailable', frame)
        self.assertRegex(frame, r'\b42 processed\b|\bprocessed\s+42\b')
        self.assertNotIn('synthetic-private-error', frame)

    def test_morning_ignores_unfinished_runs(self):
        self.assertIn('stopped', self.data['during_next_run'].lower())
        self.assertNotIn('running', self.data['during_next_run'].lower())

    def test_activity_keeps_rejected_support_separate(self):
        frame = self.data['activity'].lower()
        for text in ('orbit', 'freeze the clock', 'candidate', '1 supporting', '1 rejected'):
            self.assertIn(text, frame)

    def test_one_rejection_does_not_prove_a_hold(self):
        self.assertIn('candidate', self.data['activity'].lower())
        self.assertNotIn('held', self.data['activity'].lower())

    def test_plain_output_omits_controls_and_private_evidence(self):
        self.assertIn('Freeze the clock', self.data['activity'])
        for frame in self.data.values():
            if isinstance(frame, str):
                self.assertNotIn('\033', frame)
                self.assertNotIn('synthetic-private', frame)

    def test_unreported_run_does_not_borrow_previous_status(self):
        frame = self.data['legacy'].lower()
        self.assertIn('progress unavailable', frame)
        self.assertNotIn('0 / 0', frame)

    def test_worker_limits_and_recap_markers_stay_intact(self):
        self.assertEqual(self.data['worker'], ['stopped', 2, 1])
        self.assertEqual(self.data['rows'], [['stopped', True], ['running', True]])


if __name__ == '__main__':
    print(json.dumps(snapshot()))
