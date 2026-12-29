"""A grant pins every source, destination and permission until deletion."""

from datetime import UTC, datetime
from typing import LiteralString

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def fields(obj, names):
    return isinstance(obj, dict) and all(
        isinstance(obj.get(k), str) and obj[k].strip() and len(obj[k]) <= 512 and obj[k].isprintable()
        for k in names.split()
    )


def validate(target, thread, reads, policy, personal):
    def permitted(obj, names):
        return isinstance(obj, dict) and obj.keys() <= set(names.split()) and fields(obj, ' '.join(obj.keys() - {'pr'}))

    return (
        permitted(target, 'company host host_id user account remote worktree branch head session question pr agent')
        and permitted(thread, 'workspace channel ts pr_remote pr sender')
        and permitted(personal, 'workspace channel user')
        and fields(target, 'company host host_id account remote worktree branch head')
        and type(target.get('pr')) is int
        and target['pr'] > 0
        and isinstance(reads, list)
        and reads
        and set(reads) <= {'check', 'thread', 'question'}
        and ('question' not in reads or fields(target, 'session question'))
        and (
            ('thread' not in reads and not thread)
            or (
                'thread' in reads
                and fields(thread, 'workspace channel ts')
                and thread.get('pr_remote') == target['remote']
                and thread.get('pr') == target['pr']
            )
        )
        and isinstance(policy, dict)
        and policy.keys() <= {'display', 'retain', 'model', 'phone', 'agent_write', 'reply', 'audience', 'archive'}
        and all(type(policy.get(k, False)) is bool for k in ('agent_write', 'reply', 'audience', 'archive'))
        and policy.get('display') in ('status', 'full')
        and policy.get('retain') in ('status', 'full')
        and policy.get('model') is False
        and policy.get('phone') in ('off', 'alert', 'review')
        and (policy['phone'] == 'off' or fields(personal, 'workspace channel user'))
    )


class Store:
    def __init__(self, conn, *, box, now=lambda: datetime.now(UTC)):
        if not conn.autocommit:
            raise ValueError('console requires autocommit')
        self.conn = conn
        self.box = box
        self.now = now

    def rows(self, sql: LiteralString, params=()):
        with self.conn.cursor(row_factory=dict_row) as cursor:
            return cursor.execute(sql, params).fetchall()

    def check_login(self, target):
        """Serialize changes to both registries, including alternate SSH names."""
        self.conn.execute('lock table console_watch,console_box in share row exclusive mode')
        self.purge()
        for row in self.rows(
            "select settings->'target' as target from console_watch union all select target from console_box"
        ):
            old = row['target']
            same_host = old['host'].lower() == target['host'].lower() and old.get('port', 22) == target.get('port', 22)
            same_user = old.get('user') == target.get('user')
            same_key = old['host_id'] == target['host_id']
            if same_host and not same_key:
                raise ValueError('conflicting box registration')
            if same_user and same_key and old['company'] != target['company']:
                raise ValueError('conflicting box registration')

    def add_watch(self, *, target, thread, reads, interval_seconds, until, policy, personal, once=False):
        now = self.now()
        if not (
            validate(target, thread, reads, policy, personal)
            and type(interval_seconds) is int
            and 1 <= interval_seconds <= 31536000
            and until > now
            and type(once) is bool
        ):
            raise ValueError('invalid watch settings')
        settings = {
            'target': target,
            'thread': thread,
            'reads': sorted(set(reads)),
            'interval_seconds': interval_seconds,
            'policy': policy,
            'personal': personal,
            'once': once,
        }
        with self.conn.transaction():
            self.check_login(target)
            for w in self.watches():
                old = w['target']
                if old['company'] == target['company'] and w['policy'] != policy:
                    raise ValueError('revoke existing company policy first')
                if old['host'] == target['host'] and any(
                    old.get(k) != target.get(k) for k in ('host_id', 'user', 'company')
                ):
                    raise ValueError('conflicting box registration')
                if old == target and w['thread'] == thread:
                    raise ValueError('cancel existing watch before changing settings')
            return self.rows(
                'insert into console_watch(company,settings,expires,due) values(%s,%s,%s,%s) returning id',
                (target['company'], Jsonb(settings), until, now),
            )[0]['id']

    def purge(self):
        self.conn.execute('delete from console_watch where expires<=%s', (self.now(),))
        self.conn.execute('delete from console_box where expires<=%s', (self.now(),))

    def watches(self):
        self.purge()
        return [
            row.pop('settings') | row
            for row in self.rows('select * from console_watch where expires>%s order by id', (self.now(),))
        ]

    def revoke(self, company):
        with self.conn.transaction():
            self.conn.execute('delete from console_watch where company=%s', (company,))
            self.conn.execute('delete from console_box where company=%s', (company,))

    def control(self, key, action):
        with self.conn.transaction():
            self.purge()
            if action == 'cancel':
                self.conn.execute('delete from console_watch where id=%s', (key,))
                return
            before, after = {'pause': ('active', 'paused'), 'resume': ('paused', 'active')}[action]
            changed = self.conn.execute(
                """update console_watch set state=%s,generation=generation+1,
                status='unknown',roster='{}' where id=%s and state=%s""",
                (after, key, before),
            )
            if changed.rowcount:
                self.conn.execute(
                    """update console_item set state='changed',prompt=null
                    where watch=%s and state in ('pending','later')""",
                    (key,),
                )
