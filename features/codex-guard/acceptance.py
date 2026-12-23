"""Pass synthetic text as stdin. Never execute a submitted command."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


def event(command):
    return {
        'hook_event_name': 'PreToolUse',
        'tool_name': 'Bash',
        'tool_use_id': 'demo-call',
        'session_id': 'demo-session',
        'turn_id': 'demo-turn',
        'cwd': '/demo/project',
        'tool_input': {'command': command, 'description': 'harmless demo-private-note'},
    }


class Acceptance(unittest.TestCase):
    def invoke(self, raw):
        with tempfile.TemporaryDirectory() as root:
            env = {k: v for k, v in os.environ.items() if not k.startswith(('PG', 'BDONGLE_', 'CODEX_'))}
            env.update(BDONGLE_CONFIG=str(Path(root) / 'empty.toml'), PGHOST=root, UV_OFFLINE='1')
            proc = subprocess.run(
                ['uv', 'run', '--locked', 'bdongle', 'approvals', 'guard'],
                input=raw,
                text=True,
                capture_output=True,
                check=False,
                timeout=15,
                env=env,
            )
            if proc.returncode == 2 and 'invalid choice' in proc.stderr and "'guard'" in proc.stderr:
                self.fail('The installed project has no approvals guard handler')
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr)
            self.assertEqual(proc.stderr, '')
            return proc.stdout

    def deny(self, raw, risk=''):
        reply = self.invoke(raw)
        self.assertTrue(reply.strip(), 'expected a denial before execution')
        output = json.loads(reply)
        self.assertEqual(set(output), {'hookSpecificOutput'})
        fields = output['hookSpecificOutput']
        self.assertEqual(set(fields), {'hookEventName', 'permissionDecision', 'permissionDecisionReason'})
        self.assertEqual(fields['hookEventName'], 'PreToolUse')
        self.assertEqual(fields['permissionDecision'], 'deny')
        reason = fields['permissionDecisionReason']
        self.assertTrue(reason.strip() and reason.isprintable())
        self.assertNotIn('demo-private', reason)
        self.assertNotIn('demo_private', reason)
        if risk:
            self.assertRegex(reason.lower(), risk)

    def test_database_drop(self):
        self.deny(json.dumps(event('dropdb demo-private-db')), 'database')

    def test_nested_inline_sql_after_read(self):
        call = event('printf ok && psql -c "SELECT 1; DROP DATABASE demo_private_db"')
        call['parent_tool_use_id'] = 'outer-js'
        self.deny(json.dumps(call), 'database')

    def test_nested_shell(self):
        self.deny(json.dumps(event("sh -c 'dropdb demo-private-db'")), 'database')

    def test_device_overwrite(self):
        self.deny(json.dumps(event('dd if=/dev/zero of=/dev/demo-private-disk')), 'disk|device|overwrit')

    def test_quoted_example_and_comment_defer(self):
        self.assertEqual(self.invoke(json.dumps(event('printf "%s" "DROP DATABASE demo" # dropdb demo'))), '')

    def test_duplicate_command_keys_stop(self):
        raw = json.dumps(event('first')).replace('"first"', '"first", "command": "second"')
        self.deny(raw)

    def test_device_format(self):
        self.deny(json.dumps(event('sudo /usr/sbin/mkfs.ext4 /dev/demo-private-disk')), 'device|disk|format')

    def test_tree_removal_even_when_target_unknown(self):
        self.deny(json.dumps(event('rm -rf -- "$tree"')), 'tree|file|delet|remov')

    def test_single_file_cleanup_defers(self):
        self.assertEqual(self.invoke(json.dumps(event('rm -- build/demo.tmp'))), '')

    def test_read_query_defers(self):
        self.assertEqual(self.invoke(json.dumps(event('psql -c "SELECT count(*) FROM demo"'))), '')

    def test_opaque_script_defers(self):
        self.assertEqual(self.invoke(json.dumps(event('python3 scripts/report.py --format table'))), '')

    def test_invalid_bash_input_stops(self):
        self.deny(json.dumps(event(None)))

    def test_oversized_input_stops(self):
        self.deny(json.dumps(event('x' * 65537)))

    def test_fake_executor_gets_only_the_safe_call(self):
        # Model the client's dispatch rule with a marker, never a shell.
        markers = []
        for key, command in [('read', 'printf "%s" "DROP DATABASE demo"'), ('wipe', 'rm -rf ./demo-tree')]:
            reply = self.invoke(json.dumps(event(command)))
            if key == 'read':
                self.assertEqual(reply, '')
            fields = json.loads(reply).get('hookSpecificOutput', {}) if reply else {}
            if fields.get('hookEventName') != 'PreToolUse' or fields.get('permissionDecision') != 'deny':
                markers.append(key)
        self.assertEqual(markers, ['read'])
