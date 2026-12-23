"""Run the CLI on a private, temporary PostgreSQL cluster in the project shell."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

WRAPPER = (
    'const task = "lint"\nawait tools.exec_command({cmd: "make " + task})\nawait tools.exec_command({cmd: "make test"})'
)


def snapshot():
    from tests.postgres_cluster import PostgresCluster

    from brain_dongle import approval_gate, cli, config, db, practice_prompts, practice_tags, store, systemone
    from brain_dongle.records import ParseContext, Session, ToolCall, Turn

    def run(*args):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            try:
                code = cli.main(['lab', *args])
            except SystemExit as exc:
                if exc.code != 2 or 'unrecognized arguments: --summary' not in out.getvalue():
                    raise
                return 'unsupported'
        if code:
            raise RuntimeError(out.getvalue())
        return out.getvalue()

    def counts():
        report = json.loads(run('coverage', '--json'))
        host = next(h for h in report['hosts'] if h['host'] == 'desk')
        return next(s for s in host['sources'] if s['source'] == 'codex').get('practice', {})

    for key in list(os.environ):
        if key.startswith(('PG', 'BDONGLE_')):
            del os.environ[key]
    cluster = PostgresCluster(Path(tempfile.mkdtemp(dir='/tmp', prefix='bd-spec-')))
    try:
        url = cluster.start()
        os.environ.update(BDONGLE_DATABASE_URL=url, BDONGLE_CONFIG=str(cluster.directory / 'empty.toml'))
        with db.connect(url) as conn:
            db.migrate(conn, db.default_migrations_dir())
            conn.execute("insert into raw_files values ('fixture',1,'demo',now())")
            now = datetime.now(UTC)
            for host, source, calls in (
                (
                    'desk',
                    'codex',
                    [
                        ('wrapper', 'exec', {'text': WRAPPER}),
                        ('comment', 'exec', {'text': '// tools.exec_command({})\ntext(1)'}),
                        ('string', 'exec', {'text': 'text("tools.exec_command(")'}),
                        ('broken', 'exec', {'text': 12}),
                        ('picker', 'request_user_input_async', {'questions': [{'title': 'Pick a theme'}]}),
                        ('direct', 'functions.exec_command', {'cmd': 'make lint'}),
                    ],
                ),
                ('portable', 'claude', [('plain', 'Bash', {'command': 'make check'})]),
            ):
                row = conn.execute(
                    "insert into file_versions(host,source,rel_path,sha256) values (%s,%s,%s,'fixture') returning id",
                    (host, source, host),
                ).fetchone()
                assert row
                ctx = ParseContext(host=host, source=source, rel_path=host, file_version_id=row[0])
                store.upsert(
                    conn,
                    ctx,
                    [
                        Session(source_session_id=host, cwd='/demo', git_branch='topic', started_at=now),
                        Turn(source_session_id=host, source_turn_id=host, seq=1, role='assistant', ts=now, line=1),
                        *(
                            ToolCall(
                                source_turn_id=host,
                                source_call_id=key,
                                name=name,
                                input=value,
                                ts=now,
                                line=i,
                                output='synthetic-later-result',
                            )
                            for i, (key, name, value) in enumerate(calls, 2)
                        ),
                    ],
                )
            run('collect', '--dry-run')
            dry = conn.execute('select count(*) from practice_cases').fetchall()
            run('collect')
            batch = practice_tags.Batch(conn, resume=False, limit=5)
            # A later call on the last host must wait for a new review.
            store.upsert(
                conn,
                ctx,
                [
                    ToolCall(
                        source_turn_id='portable',
                        source_call_id='late',
                        name='Bash',
                        input={'command': 'make docs'},
                        ts=now,
                        line=4,
                    )
                ],
            )
            run('collect')
            resumed = practice_tags.Batch(conn, resume=True, limit=5)
            rows = conn.execute('select native_id,id from practice_cases').fetchall()
            keys = dict(rows)
            result = {
                'dry': dry,
                'keys': sorted(key for key, _ in rows),
                'same': batch.ids == resumed.ids,
                'selected': sorted(k for k, v in keys.items() if v in resumed.ids),
                'counts': counts(),
                'summary': run('collect', '--summary'),
            }
            if 'wrapper' in keys and keys['wrapper'] in resumed.ids:
                index = resumed.ids.index(keys['wrapper'])
                case = json.loads(run('show', keys['wrapper']))
                result['snippet'] = case['evidence']['input'].get('wrapper')
                result['input'] = case['evidence']['input']
                cfg = config.Config(decision_model='fake', decision_url='https://demo.invalid')
                with (
                    patch.object(approval_gate, 'model_transport') as transport,
                    patch.object(systemone, 'SystemOneClient') as model,
                ):
                    model.return_value.ask.side_effect = systemone.SystemOneError('synthetic')
                    practice_prompts.predict(conn, cfg, keys['wrapper'], resumed.prompt_id, retry=True, quiet=True)
                    result['model_attempts'] = [transport.call_count, model.call_count]
                result['predictions'] = conn.execute('select count(*) from practice_predictions').fetchall()
                result['review'] = practice_tags.case_display(conn, keys['wrapper'], None)[1].command
                history = []
                for pick in (2, 0, 1, None, None):
                    if pick is None:
                        resumed.undo()
                    else:
                        resumed.save(index, pick, None, index)
                    history.append(counts().get('wrapper_candidates'))
                result['candidate_counts'] = history
            result['operational'] = conn.execute('select count(*) from decision_labels').fetchall()
            return result
    finally:
        cluster.close()


class Acceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proc = subprocess.run(
            ['uv', 'run', '--locked', 'python', '-m', 'features.decision-collection.acceptance'],
            check=False,
            capture_output=True,
            text=True,
            timeout=100,
        )
        if proc.returncode:
            raise RuntimeError(proc.stderr)
        cls.data = json.loads(proc.stdout)

    def test_dry_run_leaves_cases_empty(self):
        self.assertEqual(self.data['dry'], [[0]])

    def test_collect_once_across_hosts_without_hooks(self):
        self.assertEqual(self.data['keys'], ['direct', 'late', 'plain', 'wrapper'])

    def test_frozen_mixed_review_survives_refresh(self):
        self.assertIn('late', self.data['keys'])
        self.assertTrue(self.data['same'])
        self.assertEqual(self.data['selected'], ['direct', 'plain', 'wrapper'])

    def test_review_the_full_wrapper(self):
        self.assertEqual(self.data.get('snippet'), WRAPPER)
        self.assertIn(WRAPPER, self.data.get('review', ''))

        self.assertNotIn('command', self.data['input'])
        self.assertNotIn('synthetic-later-result', json.dumps(self.data['input']))

    def test_wrapper_prediction_stops_before_transport(self):
        self.assertEqual(self.data.get('model_attempts'), [0, 0])
        self.assertEqual(self.data.get('predictions'), [[0]])

    def test_count_question_and_wrapper_gaps(self):
        expected = {'direct': 1, 'wrappers': 1, 'other_wrappers': 2, 'questions': 1, 'unresolved': 1, 'other': 0}
        self.assertEqual({k: self.data['counts'].get(k) for k in expected}, expected)

    def test_current_candidate_follows_skip_correction_and_undo(self):
        self.assertEqual(self.data.get('candidate_counts'), [0, 1, 1, 1, 0])
        self.assertEqual(self.data['operational'], [[0]])

    def test_scheduled_summary_contains_only_counts(self):
        lines = self.data['summary'].splitlines()
        self.assertIn('new: 0', lines)
        for line in lines:
            self.assertRegex(line, r'^[a-z_]+: [0-9]+$')


if __name__ == '__main__':
    print(json.dumps(snapshot()))
