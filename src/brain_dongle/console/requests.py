"""Questions and assignments use one claim across all owner interfaces."""

import re
from uuid import UUID, uuid4

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from .binding import current, deliver, valid_text, verified
from .jobs import Jobs
from .store import fields
from .watches import FAILURES

OWNER = {'terminal': 'owner'}


def same_client(a, b):
    return all(
        a.get(k) == b.get(k) for k in ('box', 'session', 'herdr_session', 'account', 'agent', 'connection', 'worktree')
    )


def phone_allowed(box):
    policy = box['policy']
    return policy['phone'] == 'review' and policy.get('archive') and policy.get('audience')


class Requests(Jobs):
    def purge(self):
        super().purge()
        self.conn.execute('delete from console_request where expires<=%s', (self.now(),))

    def questions(self):
        self.purge()
        return [
            item
            for item in self.rows(
                """select * from console_request
                where state in ('pending','unknown') and expires>%s order by created,id""",
                (self.now(),),
            )
            if self._live(item)[0]
        ]

    def _live(self, item):
        capability = 'can_assign' if item['kind'] == 'assignment' else 'can_answer'
        return current(self, item['target'], capability, receipt=item['state'] == 'unknown')

    def _pending(self, key, revision):
        if not isinstance(key, UUID) or type(revision) is not int:
            return None
        # Match the order used by close and handoff when retiring controls.
        self.conn.execute(
            'select id from console_job where id=(select job from console_request where id=%s) for update', (key,)
        )
        rows = self.rows(
            """select * from console_request where id=%s and revision=%s and state='pending'
            and expires>%s for update""",
            (key, revision, self.now()),
        )
        return rows[0] if rows else None

    def question(self, *, target, text, until, choices=(), free_reply=True, replaces=None, job=None):
        if not (
            type(free_reply) is bool
            and isinstance(choices, (tuple, list))
            and len(choices) <= 12
            and all(valid_text(t) and len(t) <= 256 for t in choices)
            and (choices or free_reply)
        ):
            return None
        body = {'text': text, 'choices': list(choices), 'free_reply': free_reply}
        return self._open(target, body, 'answer', until, replaces, job)

    def feedback(self, *, target, state, text, until, replaces=None, job=None, receipt=None):
        if state == 'proposed':
            kind = 'feedback'
        # Only a verified provider result can create a follow-up. Never accept
        # a supplied summary or receipt as proof of publication.
        else:
            return None
        body = {'text': text, 'state': state, 'receipt': None}
        return self._open(target, body, kind, until, replaces, job)

    def _open(self, target, body, kind, until, replaces, job):
        if not fields(target, 'question') or not valid_text(body['text']) or until <= self.now():
            return None
        try:
            with self.conn.transaction():
                box = verified(self, target, 'can_answer')
                if not box or until > box['expires']:
                    return None
                if job is not None and not self._job(job):
                    return None
                revision = 1
                if replaces is not None:
                    if not isinstance(replaces, UUID):
                        return None
                    prior = self.rows(
                        'select * from console_request where id=%s and expires>%s for update', (replaces, self.now())
                    )
                    if (
                        not prior
                        or not same_client(prior[0]['target'], target)
                        or prior[0]['job'] != job
                        or prior[0]['kind'] != kind
                        or prior[0]['state'] not in ('pending', 'received')
                    ):
                        return None
                    revision = prior[0]['revision'] + 1
                if replaces:
                    self.conn.execute("update console_request set state='replaced', body=null where id=%s", (replaces,))
                key = uuid4()
                self.conn.execute(
                    """insert into console_request(id,box,job,target,kind,revision,body,created,expires)
                    values (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (key, target['box'], job, Jsonb(target), kind, revision, Jsonb(body), self.now(), until),
                )
                if job is not None and not self._job_event(
                    job, target, 'question' if kind == 'answer' else 'feedback', body['text']
                ):
                    raise ValueError('job owner changed')
                return {'id': key, 'revision': revision}
        except (UniqueViolation, ValueError):
            return None

    def bind_question(self, key, revision, actor):
        if (
            not fields(actor, 'thread message')
            or actor['thread'] != actor['message']
            or not re.fullmatch(r'[0-9]{10}\.[0-9]{6}', actor['thread'])
        ):
            return False
        try:
            with self.conn.transaction():
                item = self._pending(key, revision)
                if not item or item['prompt']:
                    return False
                box, _ = self._live(item)
                if (
                    not box
                    or not phone_allowed(box)
                    or actor != box['personal'] | {'thread': actor['thread'], 'message': actor['thread']}
                ):
                    return False
                self.conn.execute('update console_request set prompt=%s where id=%s', (Jsonb(actor), key))
                return True
        except UniqueViolation:
            return False

    def assign(self, *, target, text, actor, request_id=None):
        return self._assign(target=target, text=text, actor=actor, request_id=request_id, review_assignment=None)

    def _assign(self, *, target, text, actor, request_id, review_assignment, thread=None):
        if actor != OWNER or not valid_text(text) or self.conn.info.transaction_status:
            return False
        key = uuid4() if request_id is None else request_id
        if not isinstance(key, UUID):
            return False
        with self.conn.transaction():
            box = verified(self, target, 'can_assign')
            if not box:
                return False
            until = box['expires']
            claim = self.conn.execute(
                """insert into console_request(id,box,target,kind,revision,created,expires,state,review_assignment)
                values (%s,%s,%s,'assignment',1,%s,%s,'unknown',%s) on conflict do nothing""",
                (key, target['box'], Jsonb(target), self.now(), until, review_assignment),
            )
            if not claim.rowcount:
                return False
        if thread:
            self._send(key, target, text, 'assignment', until, thread=thread)
        else:
            self._send(key, target, text, 'assignment', until)
        return True

    def answer(self, key, revision, *, actor, text):
        if not valid_text(text) or self.conn.info.transaction_status:
            return False
        self.purge()
        with self.conn.transaction():
            item = self._pending(key, revision)
            if not item:
                return False
            box, target = self._live(item)
            if not box or (actor != OWNER and not (item['prompt'] and actor == item['prompt'] and phone_allowed(box))):
                return False
            body = item['body']
            if not body.get('free_reply', True) and text not in body['choices']:
                return False
            if item['job'] is not None and not self._job_event(item['job'], target, 'answer', text):
                return False
            self.conn.execute("update console_request set state='unknown',body=null where id=%s", (key,))
        self._send(key, target, text, item['kind'], item['expires'], revision)
        return True

    def _send(self, key, target, text, kind, until, revision=1, *, thread=None):
        if thread:
            return
        result = deliver(self, target, text, str(key), kind, until, revision)
        self._finish_request(key, result)

    def _finish_request(self, key, result):
        if result not in ('received', 'changed', 'rejected'):
            return False
        with self.conn.transaction():
            rows = self.rows(
                "select * from console_request where id=%s and state='unknown' and expires>%s for update",
                (key, self.now()),
            )
            if not rows or not self._live(rows[0])[0]:
                return False
            self.conn.execute('update console_request set state=%s where id=%s', (result, key))
            return True

    def request_receipt(self, key):
        rows = self.rows(
            "select * from console_request where id=%s and state='unknown' and expires>%s", (key, self.now())
        )
        if not rows:
            return False
        item = rows[0]
        target = item['target']
        if not self._live(item)[0]:
            return False
        try:
            result = self.box.check_receipt(
                target=target, request_id=str(key), kind=item['kind'], revision=item['revision']
            )
        except FAILURES:
            return False
        return self._finish_request(key, result)
