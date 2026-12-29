"""Tie a connected review, owner decision and GitHub receipt to one PR revision."""

import hashlib
import json
import re
from dataclasses import dataclass
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from .binding import current
from .provider import ACCOUNT, HEAD, REPO, positive, repository
from .requests import OWNER, Requests
from .watches import FAILURES


def rules(source):
    project = 'No root AGENTS.md' if source['rules_id'] == 'none' else 'Use root AGENTS.md ' + source['rules_id']
    return (
        project
        + '. Open non-draft GitHub PRs from this repo. Small diffs only. Read-only drafts. Posting needs separate approval.'
    )


def valid_source(source):
    return (
        isinstance(source, dict)
        and set(source) == {'provider', 'account', 'repo', 'repo_id', 'rules_id'}
        and source['provider'] == 'github.com'
        and re.fullmatch(ACCOUNT, source['account'])
        and positive(source['repo_id'])
        and re.fullmatch(REPO, source['repo'])
        and repository('git@github.com:' + source['repo']) == source['repo']
        and re.fullmatch('none|[0-9a-f]{64}', source['rules_id'])
    )


def valid_events(events):
    return (
        isinstance(events, list)
        and len(events) <= 300
        and all(re.fullmatch(r'(pull|issue|review|comment):[1-9][0-9]{0,18}(:[0-9a-f]{40})?', v) for v in events)
    )


def valid_pulls(pulls):
    return (
        isinstance(pulls, list)
        and len(pulls) <= 100
        and all(
            positive(p['pr']) and re.fullmatch(HEAD, p['head']) and p['events'] and valid_events(p['events'])
            for p in pulls
        )
        and len({p['pr'] for p in pulls}) == len(pulls)
    )


def lock_box(service, key):
    # Snapshot refresh takes the box before attaching a prompt to a review.
    service.conn.execute(
        'select id from console_box where id=(select box from console_coverage where id=%s) for share', (key,)
    )


def active(service, key):
    lock_box(service, key)
    rows = service.rows(
        """select * from console_coverage where id=%s and source is not null
                       and not paused and expires>%s for update""",
        (key, service.now()),
    )
    return rows[0] if rows else None


def save_events(service, key, pr, head, events):
    for event in events:
        service.conn.execute(
            """insert into console_review_event(coverage,event,pr,head,observed)
                values(%s,%s,%s,%s,%s) on conflict do nothing""",
            (key, event, pr, head, service.now()),
        )


@dataclass(frozen=True)
class ThreadDecision:
    proposal: UUID
    personal: dict
    prompt: dict
    claim: dict

    def deadline(self, service, coverage, stage):
        if self.claim.get('stage') != stage:
            return None
        rows = service.rows(
            """select r.expires from console_request r join console_box b on r.box=b.id
            join console_review v on v.proposal=r.id
            join console_coverage c on c.id=v.coverage and c.box=b.id
            where r.id=%s and r.state='received' and r.phone_review=%s and r.prompt=%s
            and r.expires>%s and b.personal=%s and b.state='active' and b.expires>%s
            and b.policy @> '{"phone_posts":true,"phone":"review","archive":true,"audience":true,"connected":true}'
            and b.policy->'phone_since'=%s and c.id=%s and v.current_head and not c.paused
            for share of b,r,c,v""",
            (
                self.proposal,
                Jsonb(self.claim),
                Jsonb(self.prompt),
                service.now(),
                Jsonb(self.personal),
                service.now(),
                Jsonb(self.claim['grant']),
                coverage,
            ),
        )
        return rows[0]['expires'] if rows else None


def authorized(service, row, actor, stage):
    if not row:
        return False
    if actor == OWNER:
        return True
    if not isinstance(actor, ThreadDecision):
        return False
    end = actor.deadline(service, row['id'], stage)
    if not end:
        return False
    row['expires'] = min(row['expires'], end)
    return True


class Reviews(Requests):
    def _provider(self, row, action, **kwargs):
        try:
            box, target = current(self, row['target'], 'can_assign', receipt=action != 'dispatch')
            if (
                not box
                or not target['connection']
                or not target['can_answer']
                or target['mode'] != 'plan'
                or not box['policy'].get('connected')
                or target['account'] != target['user']
            ):
                return None
            until = min(row['expires'], box['due'])
            if self.now() >= until:
                return None
            result = self.box.provider(
                target, action=action, deadline=until.timestamp(), source=row['source'], **kwargs
            )
            if not (
                self.now() < until
                and result['connection'] == target['connection']
                and valid_source(result['source'])
                and (row['source'] is None or result['source'] == row['source'])
                and (
                    'request_id' not in kwargs
                    or (
                        result['request_id'] == kwargs['request_id']
                        and result['pr'] == kwargs['pr']
                        and result['head'] == kwargs['head']
                        and positive(result['pr'])
                    )
                )
            ):
                return None
            if action == 'poll' and not valid_pulls(result['pulls']):
                return None
            if action in ('poll', 'preview', 'verify') and result['status'] != 'ok':
                return None
            if not valid_events(result.get('events', [])):
                return None
            return result
        except (*FAILURES, RecursionError, OverflowError):
            return None

    def _poll(self, coverage):
        key = coverage['id']
        with self.conn.transaction():
            row = active(self, key)
            if not row:
                return False
            result = self._provider(row, 'poll')
            self.conn.execute('update console_coverage set status=%s where id=%s', ('ok' if result else 'unknown', key))
            if not result:
                return False
            heads = {p['pr']: p['head'] for p in result['pulls']}
            for old in self.rows('select pr,head from console_review where coverage=%s and current_head', (key,)):
                if heads.get(old['pr']) != old['head']:
                    self.conn.execute(
                        """update console_review set current_head=false, draft=null
                                       where coverage=%s and pr=%s and head=%s""",
                        (key, old['pr'], old['head']),
                    )
            for pull in result['pulls']:
                pr, head = pull['pr'], pull['head']
                self.conn.execute(
                    """insert into console_review(coverage,pr,head,claimed)
                 values (%s,%s,%s,%s) on conflict do nothing""",
                    (key, pr, head, self.now()),
                )
                save_events(self, key, pr, head, pull['events'])
            pending = self.rows(
                """select * from console_review where coverage=%s and current_head
                       and state in ('unknown','post_unknown') order by pr""",
                (key,),
            )
            for item in pending:
                self._result(row, item, 'receipt' if item['state'] == 'unknown' else 'posted')
            if pending or not current(self, row['target'], 'can_assign')[0]:
                return True
            # One new assignment per pass. A crash after commit can only check its receipt.
            claimed = self.rows(
                """update console_review set state='unknown',assignment=%s where coverage=%s and
                   pr=(select min(pr) from console_review where coverage=%s and current_head and state='reserved')
                   and current_head and state='reserved' returning *""",
                (uuid4(), key, key),
            )
            if claimed:
                scope = [row['company'], row['provider'], row['repo'], claimed[0]['pr'], claimed[0]['head']]
                fingerprint = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
                if not self.conn.execute(
                    """insert into console_review_claim values(%s,%s,%s,%s)
                                  on conflict do nothing""",
                    (fingerprint, claimed[0]['assignment'], row['box'], row['expires']),
                ).rowcount:
                    self.conn.execute(
                        """update console_review set state='duplicate'
                              where assignment=%s""",
                        (claimed[0]['assignment'],),
                    )
                    return True
        if claimed:
            with self.conn.transaction():
                row = active(self, key)
                if row and self.rows(
                    """select 1 from console_review where assignment=%s
                      and state='unknown' and current_head""",
                    (claimed[0]['assignment'],),
                ):
                    self._result(row, claimed[0], 'dispatch')
        return True

    def _result(self, row, item, action):
        posting = action in ('post', 'posted')
        kwargs = {'text': item['draft'], 'started': item['started']} if posting else {}
        uid = item['post_id'] if posting else item['assignment']
        result = self._provider(row, action, pr=item['pr'], head=item['head'], request_id=str(uid), **kwargs)
        if not result:
            return 'unknown'
        if posting:
            if result.get('status') != 'posted' or not positive(result.get('receipt')):
                return 'unknown'
            self.conn.execute(
                """update console_review set receipt=%s,state='posted',draft=null
                                  where post_id=%s and current_head""",
                (result['receipt'], uid),
            )
            return 'posted'
        status = result.get('status')
        if status in ('received', 'changed', 'rejected', 'unsupported'):
            save_events(self, row['id'], item['pr'], item['head'], result.get('events', []))
            self.conn.execute('update console_review set state=%s where assignment=%s', (status, uid))
        return status

    def review_evidence(self):
        self.purge()
        rows = self.rows(
            """select c.company,c.provider,c.repo,c.account,c.target,c.expires,c.paused,
             r.coverage,r.pr,r.head,r.state,r.current_head,r.proposal,r.draft as text,r.receipt,
             array(select event from console_review_event e where (e.coverage,e.pr,e.head)=(r.coverage,r.pr,r.head)
                   order by e.event) events
             from console_review r join console_coverage c on c.id=r.coverage
             where c.expires>%s and c.source is not null order by r.claimed desc,r.coverage,r.pr""",
            (self.now(),),
        )
        for row in rows:
            row['url'] = f'https://github.com/{row["repo"]}/pull/{row["pr"]}'
            if row['receipt']:
                row['receipt'] = row['url'] + '#pullrequestreview-' + str(row['receipt'])
            elif not row['current_head']:
                row['state'] = 'retired'
        return rows

    def review_post(self, coverage, pr, head, text):
        if not positive(coverage) or not positive(pr):
            return None
        for row in self.review_evidence():
            if (
                (row['coverage'], row['pr'], row['head'], row['text']) == (coverage, pr, head, text)
                and row['state'] == 'accepted'
                and not row['paused']
                and current(self, row['target'], 'can_assign', receipt=True)[0]
            ):
                return {
                    k: row[k]
                    for k in (
                        'coverage',
                        'pr',
                        'head',
                        'text',
                        'proposal',
                        'url',
                        'target',
                        'account',
                        'company',
                        'provider',
                        'repo',
                        'expires',
                    )
                }
        return None

    def approve_post(self, preview, *, actor):
        if self.conn.info.transaction_status or not isinstance(preview, dict) or not positive(preview.get('coverage')):
            return 'changed'
        key = preview['coverage']
        if isinstance(actor, ThreadDecision) and actor.proposal != preview.get('proposal'):
            return 'changed'
        with self.conn.transaction():
            row = active(self, key)
            if (
                not authorized(self, row, actor, 'accepted')
                or self.review_post(key, preview.get('pr'), preview.get('head'), preview.get('text')) != preview
            ):
                return 'changed'
            uid = uuid4()
            item = self.rows(
                """update console_review set post_id=%s,started=%s,state='post_unknown'
                       where proposal=%s and state='accepted' and current_head returning *""",
                (uid, int(self.now().timestamp()), preview['proposal']),
            )
            if not item:
                return 'changed'
        with self.conn.transaction():
            row = active(self, key)
            if not authorized(self, row, actor, 'accepted') or not self.rows(
                """select 1 from console_review where post_id=%s and current_head
                    and state='post_unknown'""",
                (uid,),
            ):
                return 'unknown'
            return self._result(row, item[0], 'post')

    def follow_up_review(self, coverage, pr, head, text, *, actor, request_id):
        if not positive(coverage) or not positive(pr) or not isinstance(request_id, UUID):
            return False
        if self.conn.info.transaction_status or not isinstance(head, str) or not re.fullmatch(HEAD, head):
            return False
        with self.conn.transaction():
            row = active(self, coverage)
            if not authorized(self, row, actor, 'posted'):
                return False
            posts = self.rows(
                """select assignment from console_review where coverage=%s and pr=%s and head=%s
                         and current_head and state='posted' and receipt is not null""",
                (coverage, pr, head),
            )
            _, target = current(self, row['target'], 'can_assign')
            if not posts or not target or not self._provider(row, 'verify', pr=pr, head=head):
                return False
        return self._assign(
            target=target,
            text=text,
            actor=OWNER,
            request_id=request_id,
            review_assignment=posts[0]['assignment'],
            thread=actor if isinstance(actor, ThreadDecision) else None,
        )

    def feedback(self, *, target, state, text, until, replaces=None, job=None, receipt=None, assignment=None):
        if not assignment:
            return super().feedback(
                target=target, state=state, text=text, until=until, replaces=replaces, job=job, receipt=receipt
            )
        if not isinstance(assignment, str) or not re.fullmatch(
            '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', assignment
        ):
            return None
        with self.conn.transaction():
            self.conn.execute(
                """update console_request set body=null,state='closed' where state='pending'
                and kind='feedback' and box=%s and target->>'question'=%s and
                body->>'assignment' is distinct from %s""",
                (target['box'], target['question'], assignment),
            )
            rows = self.rows(
                """select r.*, c.target,c.paused,c.expires from console_review r
                     join console_coverage c on r.coverage=c.id where r.assignment=%s for update""",
                (assignment,),
            )
            if not rows and self.rows('select 1 from console_review_claim where assignment=%s', (assignment,)):
                # Coverage was removed while the original review was still running.
                return None
            if rows:
                row = rows[0]
                _, moved = current(self, row['target'], 'can_assign', receipt=True)
                if (
                    not moved
                    or target != moved | {'question': target['question']}
                    or row['paused']
                    or not row['current_head']
                    or row['expires'] <= self.now()
                    or row['state'] not in ('received', 'proposed', 'revising', 'accepted')
                ):
                    return None
            result = super().feedback(
                target=target, state=state, text=text, until=until, replaces=replaces, job=job, receipt=receipt
            )
            if result:
                self.conn.execute(
                    'update console_request set body=body||%s,review_assignment=%s where id=%s',
                    (Jsonb({'assignment': assignment}), assignment if rows else None, result['id']),
                )
                if rows:
                    self.conn.execute(
                        """update console_review set proposal=%s,state='proposed',draft=%s
                                    where assignment=%s""",
                        (result['id'], text, assignment),
                    )
            return result

    def _live(self, item):
        if item.get('kind') == 'feedback' and item.get('state') == 'pending':
            reviews = self.rows(
                """select c.paused,c.expires,c.status,r.current_head,r.state
               from console_review r join console_coverage c on r.coverage=c.id where proposal=%s""",
                (item['id'],),
            )
            if reviews:
                row = reviews[0]
                if (
                    row['paused']
                    or not row['current_head']
                    or row['expires'] <= self.now()
                    or row['status'] != 'ok'
                    or row['state'] != 'proposed'
                ):
                    return None, None
        return super()._live(item)

    def _verified_review(self, assignment, key, kind):
        rows = self.rows('select coverage from console_review where assignment=%s', (assignment,))
        if not rows:
            return False
        row = active(self, rows[0]['coverage'])
        if not row:
            return False
        reviews = self.rows(
            """select * from console_review where assignment=%s and current_head
                              for update""",
            (assignment,),
        )
        if not reviews:
            return False
        review = reviews[0]
        if kind == 'assignment':
            if review['state'] != 'posted' or not review['receipt']:
                return False
        elif kind != 'feedback' or review['proposal'] != key:
            return False
        return bool(self._provider(row, 'verify', pr=review['pr'], head=review['head']))

    def _send(self, key, target, text, kind, until, revision=1, *, thread=None):
        # Claiming clears the body. Keep the assignment independently of the
        # proposal so a concurrent pause or removal cannot change the route.
        requests = self.rows(
            """select review_assignment from console_request where id=%s
                          and state='unknown' and expires>%s""",
            (key, self.now()),
        )
        if not requests:
            return
        assignment = requests[0]['review_assignment']
        if assignment is None:
            return super()._send(key, target, text, kind, until, revision)
        with self.conn.transaction():
            if not self._verified_review(assignment, key, kind):
                self._finish_request(key, 'changed')
                return
            if thread:
                rows = self.rows(
                    'select coverage from console_review where assignment=%s and proposal=%s',
                    (assignment, thread.proposal),
                )
                end = thread.deadline(self, rows[0]['coverage'], 'posted') if rows else None
                if not end:
                    self._finish_request(key, 'changed')
                    return
                until = min(until, end)
            if kind == 'feedback':
                state = {'Yes': 'accepting', 'No': 'declined'}.get(text, 'revising')
                if not self.conn.execute(
                    """update console_review set state=%s,draft=case when %s then draft end
                       where proposal=%s and assignment=%s and state='proposed' and current_head""",
                    (state, state == 'accepting', key, assignment),
                ).rowcount:
                    self._finish_request(key, 'changed')
                    return
            super()._send(key, target, text, kind, until, revision)

    def request_receipt(self, key):
        rows = self.rows(
            """select kind,review_assignment from console_request
                       where id=%s and state='unknown' and expires>%s""",
            (key, self.now()),
        )
        if not rows:
            return False
        request = rows[0]
        if not request['review_assignment']:
            return super().request_receipt(key)
        with self.conn.transaction():
            if not self._verified_review(request['review_assignment'], key, request['kind']):
                return False
            return super().request_receipt(key)

    def _finish_request(self, key, result):
        with self.conn.transaction():
            if not super()._finish_request(key, result):
                return False
            if result == 'received':
                self.conn.execute(
                    """update console_review set state='accepted' where current_head
                  and proposal=%s and state='accepting'""",
                    (key,),
                )
            return True
