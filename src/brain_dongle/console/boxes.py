"""Read-only discovery grants and snapshots, independent of PR watches."""

import re
import subprocess
from datetime import timedelta

from psycopg.types.json import Jsonb

from . import remote
from .connection import KEY, endpoint
from .store import fields
from .watches import FAILURES, Watches, full

INTERVAL = 60
DEFAULT_POLICY = {
    'display': 'status',
    'retain': 'status',
    'model': False,
    'phone': 'off',
    'progress': True,
    'questions': False,
    'history': False,
}
FLAGS = {'history', 'questions', 'agent_write', 'archive', 'audience', 'labels', 'progress', 'updates'}


def validate_box(target, policy, personal):
    if not (
        target.keys() == {'company', 'host', 'alias', 'port', 'host_id', 'user'}
        and endpoint(target)
        and fields(target, 'company')
        and KEY.fullmatch(target['host_id'])
        and policy.keys() <= FLAGS | {'display', 'retain', 'model', 'phone'}
        and all(type(policy.get(key, False)) is bool for key in FLAGS)
        and policy.get('model') is False
        and policy.get('display') in ('status', 'full')
        and policy.get('retain') in ('status', 'full')
        and policy.get('phone') in ('off', 'alert', 'review')
        and (
            (policy['phone'] == 'off' and personal == {})
            or (personal.keys() == {'workspace', 'channel', 'user'} and fields(personal, 'workspace channel user'))
        )
    ):
        raise ValueError('invalid box settings')


def options(row):
    return {
        'labels': full(row) and row['policy'].get('labels', False),
        'updates': full(row) and row['policy'].get('updates', False),
        'progress': row['policy'].get('progress', False),
    }


class Boxes(Watches):
    def boxes(self):
        self.purge()
        now = self.now()
        self.conn.execute(
            """update console_box set roster='[]', layout='{}', status='unknown', reason='overdue'
            where status='ok' and due<=%s""",
            (now,),
        )
        return self.rows('select * from console_box where expires>%s order by id', (now,))

    def register_box(self, *, target, policy, personal, until):
        validate_box(target, policy, personal)
        now = self.now()
        if until <= now:
            raise ValueError('expired grant')
        with self.conn.transaction():
            self.check_login(target)
            for row in self.boxes():
                old = row['target']
                if old['alias'] == target['alias'] or (old['host_id'], old['user']) == (
                    target['host_id'],
                    target['user'],
                ):
                    if old == target and row['policy'] == policy and row['personal'] == personal:
                        return row['id']
                    raise ValueError('conflicting registration')
            return self.rows(
                """insert into console_box(company,target,policy,personal,expires,due)
                values (%s,%s,%s,%s,%s,%s) returning id""",
                (target['company'], Jsonb(target), Jsonb(policy), Jsonb(personal), until, now),
            )[0]['id']

    def control_box(self, key, action):
        self.purge()
        if action == 'cancel':
            self.conn.execute('delete from console_box where id=%s', (key,))
            return
        before, after = {'pause': ('active', 'paused'), 'resume': ('paused', 'active')}[action]
        changed = self.conn.execute(
            """update console_box set state=%s, generation=generation+1, status='unknown', reason=null,
            roster='[]',layout='{}' where id=%s and state=%s and expires>%s""",
            (after, key, before, self.now()),
        )
        if action == 'resume' and changed.rowcount:
            self.read_box(key)

    def _claim_read(self, key, scheduled):
        now = self.now()
        return self.rows(
            """update console_box set generation=generation+1, due=%s,
            roster='[]',layout='{}',status='unknown',reason='reading'
            where id=%s and expires>%s and state='active' and (not %s or due<=%s) returning *""",
            (now + timedelta(seconds=INTERVAL), key, now, scheduled, now),
        )

    def _save_read(self, row, facts):
        now = self.now()
        status = facts['status']
        return (
            self.conn.execute(
                """update console_box set status=%s, reason=%s, roster=%s, layout=%s,
            last_success=case when %s then %s else last_success end
            where id=%s and generation=%s and state='active' and expires>%s""",
                (
                    status,
                    facts.get('reason'),
                    Jsonb(facts.get('agents', []) if status == 'ok' else []),
                    Jsonb({k: facts[k] for k in ('workspaces', 'tabs', 'panes') if k in facts and status == 'ok'}),
                    status == 'ok',
                    now,
                    row['id'],
                    row['generation'],
                    now,
                ),
            ).rowcount
            == 1
        )

    def save_connected(self, row, facts):
        raise ValueError('client integration unavailable')

    def read_box(self, key, *, scheduled=False):
        rows = self._claim_read(key, scheduled)
        if not rows:
            return False
        row = rows[0]
        try:
            flags = options(row)
            result = self.box.roster(row['target'], deadline=row['expires'].timestamp(), **flags)
            facts = remote.clean_roster(result, **flags)
            if facts['status'] == 'ok' and row['policy'].get('connected'):
                return self.save_connected(row, facts)
        except subprocess.CalledProcessError as exc:
            facts = {'status': 'unknown', 'reason': 'python' if exc.returncode == 127 else 'ssh'}
        except (*FAILURES, RecursionError, OverflowError):
            facts = {'status': 'unknown', 'reason': 'ssh'}
        return self._save_read(row, facts)

    def refresh_box(self, key, agents):
        """A connected client can attest its own capabilities. Never infer them from Herdr."""
        if not isinstance(agents, list) or len(agents) > 4096:
            raise ValueError('invalid agents')
        rows = self._claim_read(key, False)
        if not rows:
            return False
        row = rows[0]
        facts = remote.clean_roster({'status': 'ok', 'agents': agents}, **options(row))
        if facts['status'] == 'ok' and full(row) and (row['policy'].get('agent_write') or row['policy'].get('history')):
            for source, agent in zip(agents, facts['agents'], strict=True):
                if (
                    fields(source, 'account session')
                    and re.fullmatch(r'[A-Za-z0-9_.@-]{1,128}', source['account'])
                    and source['session'] == agent.get('session')
                    and source.get('agent') == agent['agent']
                ):
                    agent.update(
                        account=source['account'],
                        can_answer=source.get('can_answer') is True
                        and row['policy'].get('agent_write') is True
                        and row['policy'].get('questions', True),
                        can_assign=source.get('can_assign') is True and row['policy'].get('agent_write') is True,
                    )
        return self._save_read(row, facts)

    def poll(self):
        super().poll()
        for row in self.boxes():
            self.read_box(row['id'], scheduled=True)

    def open_agent(self, key, selection):
        """Recheck the exact session before offering a manual login. Never force attach."""
        row = next((r for r in self.boxes() if r['id'] == key), None)
        if not row or row['state'] != 'active' or row['status'] != 'ok':
            return False
        names = ('herdr_session', 'agent', 'session')
        if 'connection' in selection:
            names += ('connection',)
        if not fields(selection, ' '.join(names)):
            return False
        identity = {name: selection[name] for name in names}
        if sum(all(a.get(k) == v for k, v in identity.items()) for a in row['roster']) != 1:
            return False
        deadline = row['expires'].timestamp()
        try:
            if 'connection' in selection:
                if not self.read_box(key):
                    return False
                fresh = next((r for r in self.boxes() if r['id'] == key), None)
                if not fresh or fresh['status'] != 'ok' or fresh['target'] != row['target']:
                    return False
                if sum(all(a.get(k) == v for k, v in identity.items()) for a in fresh['roster']) != 1:
                    return False
                return self.box.login(row['target'], deadline=deadline) == 0
            result = self.box.locate(row['target'], identity, deadline)
            if result.get('status') != 'ok' or any(result['location'].get(k) != v for k, v in identity.items()):
                return False
            if row not in self.boxes():
                return False
            return self.box.login(row['target'], deadline=deadline) == 0
        except (*FAILURES, RecursionError, OverflowError):
            return False
