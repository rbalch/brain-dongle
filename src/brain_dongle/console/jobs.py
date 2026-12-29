"""Optional history and owner-reviewed transfers between connected clients."""

from uuid import uuid4

from psycopg.types.json import Jsonb

from .binding import deliver, valid_text, verified
from .boxes import Boxes
from .watches import FAILURES, full

OWNER = {'terminal': 'owner'}
EVENTS = ('question', 'answer', 'feedback', 'decision', 'result', 'progress', 'assignment')
IDENTITY = (
    'box',
    'company',
    'host_id',
    'user',
    'herdr_session',
    'agent',
    'session',
    'account',
    'connection',
    'worktree',
)


def same_owner(left, right):
    return all(left.get(k) == right.get(k) for k in IDENTITY)


class Jobs(Boxes):
    def jobs(self):
        self.purge()
        rows = self.rows('select * from console_job where expires>%s order by id', (self.now(),))
        for row in rows:
            row['events'] = self.rows('select * from console_job_event where job=%s order by id', (row['id'],))
        return rows

    def _job(self, key):
        if type(key) is not int:
            return None
        rows = self.rows('select * from console_job where id=%s and expires>%s for update', (key, self.now()))
        return rows[0] if rows else None

    def _event(self, job, source, kind, text):
        self.conn.execute(
            'insert into console_job_event(job,kind,source,body,occurred) values (%s,%s,%s,%s,%s)',
            (job, kind, Jsonb(source), text, self.now()),
        )

    def _marker(self, target):
        if target.get('connection'):
            rows = self.rows('select layout from console_box where id=%s', (target['box'],))
            for pane in rows[0]['layout'].get('panes', []):
                if pane['pane_id'] == target['pane_id'] and 'updated' in pane:
                    return {'updated': pane['updated']}
        return {}

    def track(self, *, target, goal):
        if not valid_text(goal) or 'question' in target:
            return None
        with self.conn.transaction():
            row = verified(self, target, None)
            if not row or not full(row) or not row['policy'].get('history', True):
                return None
            key = self.rows(
                """insert into console_job(company,goal,owner,grants,expires)
                values (%s,%s,%s,%s,%s) returning id""",
                (row['company'], goal, Jsonb(target), [row['id']], row['expires']),
            )[0]['id']
            self._event(key, target | self._marker(target), 'goal', goal)
            return key

    def _job_event(self, job, target, kind, text):
        if not valid_text(text) or kind not in EVENTS:
            return False
        source = {key: value for key, value in target.items() if key != 'question'}
        with self.conn.transaction():
            grant = verified(self, source, None)
            if (
                not grant
                or not full(grant)
                or not grant['policy'].get('history', True)
                or (kind == 'progress' and not grant['policy'].get('updates'))
            ):
                return False
            row = self._job(job)
            if not row or row['state'] == 'closed' or not same_owner(row['owner'], source):
                return False
            author = {'owner': True} if kind in ('answer', 'decision', 'assignment') else source
            self._event(job, author, kind, text)
            return True

    def progress(self, job, *, target, text):
        return self._job_event(job, target, 'progress', text)

    def close(self, job, *, outcome, actor):
        if actor != OWNER or not valid_text(outcome):
            return False
        with self.conn.transaction():
            self.purge()
            row = self._job(job)
            if not row or row['state'] != 'open':
                return False
            self.conn.execute("update console_job set state='closed',revision=revision+1 where id=%s", (job,))
            self._retire_questions(job)
            self._event(job, OWNER, 'outcome', outcome)
            return True

    def _retire_questions(self, job):
        self.conn.execute(
            "update console_request set state='closed',body=null where job=%s and state='pending'", (job,)
        )

    def _recheck(self, target):
        # After delivery a busy agent may have moved. Only the live state
        # and location may change. Never relax checks on the initial send.
        rows = self.rows('select roster from console_box where id=%s for share', (target['box'],))
        if not rows:
            return None
        for agent in rows[0]['roster']:
            if agent.get('session') == target['session']:
                current = {name: agent[name] for name in ('state', 'workspace_id', 'tab_id', 'pane_id')}
                if grant := verified(self, target | current, None):
                    return grant
        return None

    def _transfer_grants(self, row, target, *, receipt=False):
        source = self._recheck(row['owner'])
        dest = self._recheck(target) if receipt else verified(self, target, 'can_assign')
        if not source or not dest or not full(source) or not full(dest):
            return None
        if source['company'] != row['company'] or dest['company'] != row['company']:
            return None
        if not all(
            r['policy'].get('agent_write') and r['policy'].get('history', True) for r in (source, dest)
        ) or same_owner(row['owner'], target):
            return None
        return min(row['expires'], source['expires'], dest['expires'])

    def handoff_draft(self, job, *, target):
        with self.conn.transaction():
            row = self._job(job)
            if not row or row['state'] != 'open' or not self._transfer_grants(row, target):
                return None
            progress = self.rows(
                "select body from console_job_event where job=%s and kind='progress' order by id desc limit 1", (job,)
            )
            lines = [row['goal']]
            if progress:
                lines.append(progress[0]['body'])
            lines.append('Continue from here and report the result.')
            text = '\n'.join(lines)
            if not valid_text(text):
                return None
            return {'revision': row['revision'], 'target': target, 'text': text}

    def handoff(self, job, *, target, text, actor, revision=1):
        if actor != OWNER or not valid_text(text) or 'question' in target or type(revision) is not int:
            return None
        if self.conn.info.transaction_status:
            raise RuntimeError('a transfer needs its own transaction')
        with self.conn.transaction():
            self.purge()
            row = self._job(job)
            if not row or row['state'] != 'open' or row['revision'] != revision:
                return None
            until = self._transfer_grants(row, target)
            if not until:
                return None
            request = str(uuid4())
            pending = {
                'request': request,
                'revision': revision,
                'target': target,
                'text': text,
                'owner': row['owner'],
                'marker': self._marker(target),
            }
            self.conn.execute(
                """update console_job set state='pending', pending=%s,expires=%s,grants=%s where id=%s""",
                (Jsonb(pending), until, sorted({*row['grants'], target['box']}), job),
            )
            self._event(job, OWNER | {'to': target}, 'handoff', text)
        # The durable claim precedes delivery. A restart can only ask for a receipt.
        if self._transfer_grants(row, target):
            outcome = deliver(self, target, text, request, 'handoff', until)
        else:
            outcome = 'changed'
        return self._finish_handoff(job, pending, outcome)

    def _finish_handoff(self, job, pending, outcome):
        with self.conn.transaction():
            self.purge()
            row = self._job(job)
            if (
                not row
                or row['pending'] != pending
                or row['revision'] != pending['revision']
                or row['owner'] != pending['owner']
            ):
                return None
            target = pending['target']
            if outcome not in ('received', 'changed', 'rejected') or not self._transfer_grants(
                row, target, receipt=True
            ):
                self.conn.execute("update console_job set state='unknown' where id=%s", (job,))
                return 'unknown'
            owner = target if outcome == 'received' else row['owner']
            self.conn.execute(
                """update console_job set state='open', pending=null, revision=revision+1, owner=%s where id=%s""",
                (Jsonb(owner), job),
            )
            if outcome == 'received':
                self._retire_questions(job)
            self._event(job, target | pending.get('marker', {}), outcome, pending['request'])
            return outcome

    def handoff_receipt(self, job):
        with self.conn.transaction():
            row = self._job(job)
            if not row or not row['pending']:
                return None
            pending = row['pending']
            target = pending['target']
            if not self._transfer_grants(row, target, receipt=True):
                return 'unknown'
        try:
            outcome = self.box.check_receipt(target=target, request_id=pending['request'], kind='handoff')
        except FAILURES:
            outcome = 'unknown'
        return self._finish_handoff(job, pending, outcome)
