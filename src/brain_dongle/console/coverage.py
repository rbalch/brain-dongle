"""Owner-approved draft review scope. Claims alone cannot send or post anything."""

import re
from datetime import datetime

from psycopg.types.json import Jsonb

from .binding import current, verified
from .reviews import Reviews, lock_box, rules

OWNER = {'terminal': 'owner'}
HOST_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
NAME = re.compile(r'[A-Za-z0-9_.-]{1,128}')
REGISTERED = object()


def scope(provider, account, repo, existing):
    if type(existing) is not bool or not all(isinstance(s, str) and s.isascii() for s in (provider, account, repo)):
        return None
    provider = provider.lower()
    if len(provider) > 253 or not all(HOST_LABEL.fullmatch(part) for part in provider.split('.')):
        return None
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}', account):
        return None
    if not 2 <= len(repo.split('/')) <= 16 or len(repo) > 512:
        return None
    if any(not NAME.fullmatch(part) or part in ('.', '..') for part in repo.split('/')):
        return None
    if provider == 'github.com':
        repo = repo.lower()
    return {'provider': provider, 'account': account, 'repo': repo, 'existing': existing}


class Coverage(Reviews):
    def purge(self):
        super().purge()
        self.conn.execute('delete from console_coverage where expires<=%s', (self.now(),))
        self.conn.execute('delete from console_review_claim where expires<=%s', (self.now(),))
        self.conn.execute("""update console_review set draft=null,state='closed'
                where state in ('proposed','accepting') and not exists
                (select 1 from console_request where id=proposal and state in ('pending','unknown','received'))""")

    def enable_feedback(self, *, target, provider, account, repo, existing, until, actor):
        approved = scope(provider, account, repo, existing)
        if actor != OWNER or not approved or not isinstance(until, datetime) or not until.tzinfo:
            return None
        with self.conn.transaction():
            self.purge()
            box = verified(self, target, None if existing else 'can_assign')
            if not box or not self.now() < until <= box['expires']:
                return None
            company = box['company']
            # Never replace an existing reviewer, or infer coverage from another checkout.
            self.conn.execute(
                """insert into console_coverage(box,company,target,provider,account,repo,existing,expires)
                values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict (company,provider,repo) do nothing""",
                (box['id'], company, Jsonb(target), approved['provider'], account, approved['repo'], existing, until),
            )
            rows = self.rows(
                """select id from console_coverage where company=%s and provider=%s and repo=%s
                and account=%s and target=%s and existing=%s and expires=%s""",
                (company, approved['provider'], approved['repo'], account, Jsonb(target), existing, until),
            )
            return rows[0]['id'] if rows else None

    def _coverage(self, key):
        if type(key) is not int or not 0 < key < 2**63:
            return None
        self.purge()
        lock_box(self, key)
        rows = self.rows('select * from console_coverage where id=%s and expires>%s for update', (key, self.now()))
        return rows[0] if rows else None

    def control_feedback(self, key, action, *, actor):
        if actor != OWNER or action not in ('pause', 'resume', 'remove'):
            return False
        with self.conn.transaction():
            row = self._coverage(key)
            if not row:
                return False
            if action == 'pause':
                self.conn.execute(
                    """update console_review set proposal=null,state='closed',draft=null
                                where coverage=%s and state in ('proposed','accepting','accepted')""",
                    (key,),
                )
            if action == 'remove':
                self.conn.execute('delete from console_coverage where id=%s', (key,))
                return True
            if action == 'resume':
                if row['source']:
                    if not self._provider(row, 'preview'):
                        return False
                elif not verified(self, row['target'], None if row['existing'] else 'can_assign'):
                    return False
            self.conn.execute('update console_coverage set paused=%s where id=%s', (action == 'pause', key))
            return True

    def claim_review(self, key, *, pr, head, event, source=REGISTERED):
        """Reserve a revision, never dispatch. A failed provider read must pass source=None."""
        if not (
            type(pr) is int
            and 0 < pr < 2**63
            and isinstance(head, str)
            and re.fullmatch('[0-9a-f]{40}(?:[0-9a-f]{24})?', head)
            and isinstance(event, str)
            and re.fullmatch('[A-Za-z0-9_.:-]{1,160}', event)
        ):
            return False
        with self.conn.transaction():
            row = self._coverage(key)
            if not row or row['paused'] or row['existing'] or row['source']:
                return False
            if source is not REGISTERED:
                expected = {k: row[k] for k in ('provider', 'account', 'repo', 'existing')}
                if not isinstance(source, dict) or source != expected or source.get('existing') is not False:
                    return False
            box, _ = current(self, row['target'], 'can_assign')
            if not box or box['company'] != row['company'] or box['id'] != row['box']:
                return False
            # The coverage lock serializes new heads, repeated event IDs and late duplicates.
            if self.rows('select 1 from console_review_event where coverage=%s and event=%s', (key, event)):
                return False
            claimed = (
                self.conn.execute(
                    """insert into console_review(coverage,pr,head,claimed) values(%s,%s,%s,%s)
                on conflict do nothing""",
                    (key, pr, head, self.now()),
                ).rowcount
                == 1
            )
            self.conn.execute(
                'insert into console_review_event(coverage,event,pr,head,observed) values (%s,%s,%s,%s,%s)',
                (key, event, pr, head, self.now()),
            )
            if claimed:
                self.conn.execute(
                    'update console_review set current_head=false where coverage=%s and pr=%s and head<>%s',
                    (key, pr, head),
                )
            return claimed

    def feedback_preview(self, target):
        preview = {
            'target': target,
            'company': target.get('company'),
            'provider': 'github.com',
            'account': None,
            'repo': None,
            'rules': None,
            'status': 'unsupported',
            'reason': 'Needs an idle connected plan session with questions.',
            'coverage': None,
            'expires': None,
        }
        box = verified(self, target)
        if not box or not target.get('connection') or not target.get('can_answer') or target.get('mode') != 'plan':
            return preview
        preview['expires'] = box['expires']
        if not all(target.get(k) for k in ('worktree', 'branch', 'head')):
            return preview | {'reason': 'Missing Git checkout, branch or commit.'}
        result = self._provider({'target': target, 'expires': box['expires'], 'source': None}, 'preview')
        if not result:
            return preview | {'reason': 'Cannot verify gh, github.com origin, project rules or reviewer.'}
        source = result['source']
        preview.update(source, rules=rules(source))
        rows = self.rows(
            """select * from console_coverage where company=%s and provider=%s and repo=%s
             and expires>%s""",
            (box['company'], source['provider'], source['repo'], self.now()),
        )
        if rows:
            existing = rows[0]
            if not existing['paused'] and existing['source'] == source and self._provider(existing, 'preview'):
                return preview | {
                    'status': 'covered',
                    'reason': 'Already covered. Keep this reviewer.',
                    'coverage': existing['id'],
                }
            return preview | {
                'status': 'overlap',
                'reason': 'Verify existing coverage before starting another reviewer.',
            }
        if any(
            tab['workspace_id'] == target['workspace_id']
            and re.search(r'pr[ _-]?(feedback|review)|reviewer', tab.get('label', ''), re.IGNORECASE)
            for tab in box['layout'].get('tabs', [])
        ):
            return preview | {'status': 'overlap', 'reason': 'Check the possible reviewer on this box first.'}
        if not verified(self, target, 'can_assign'):
            return preview
        return preview | {
            'status': 'available',
            'reason': 'Draft only. Work may use the signed-in company subscription.',
        }

    def grant_feedback(self, preview, *, actor):
        if actor != OWNER or not isinstance(preview, dict) or preview.get('status') != 'available':
            return None
        with self.conn.transaction():
            target = preview.get('target')
            if not isinstance(target, dict):
                return None
            if self.feedback_preview(target) != preview or not verified(self, target, 'can_assign'):
                return None
            source = {k: preview[k] for k in ('repo', 'provider', 'account', 'repo_id', 'rules_id')}
            rows = self.rows(
                """insert into console_coverage(box,company,target,provider,account,repo,existing,expires,source)
                values (%s,%s,%s,%s,%s,%s,false,%s,%s) on conflict do nothing returning id""",
                (
                    target['box'],
                    target['company'],
                    Jsonb(target),
                    source['provider'],
                    source['account'],
                    source['repo'],
                    preview['expires'],
                    Jsonb(source),
                ),
            )
            return rows[0]['id'] if rows else None

    def feedback_coverage(self):
        self.purge()
        rows = self.rows('select * from console_coverage where expires>%s order by company,repo,id', (self.now(),))
        for row in rows:
            row['rules'] = rules(row['source']) if row['source'] else 'Reservation only'
            if row['paused']:
                row['status'] = 'paused'
            elif not current(self, row['target'], 'can_assign', receipt=True)[0]:
                row['status'] = 'unknown'
        return rows

    def poll_feedback(self, key=None):
        if self.conn.info.transaction_status:
            raise RuntimeError('Polling requires its own transaction')
        return [
            self._poll(row)
            for row in self.feedback_coverage()
            if row['source'] and not row['paused'] and (key is None or (type(key) is int and row['id'] == key))
        ]
