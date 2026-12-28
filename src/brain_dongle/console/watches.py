"""Claim a scheduled read, release the transaction and reconcile the result."""

import subprocess
from datetime import timedelta

from psycopg.types.json import Jsonb

from .store import Store

FAILURES = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError)
CURRENT = """select i.*, w.company,w.settings,w.status,w.state as watch_state,w.expires,
    w.last_success,w.generation,r.draft,r.evidence,r.created
    from console_item i join console_watch w on w.id=i.watch
    join console_revision r on r.item=i.id and r.revision=i.revision
    where w.expires>%s"""


def full(w):
    return w['policy']['display'] == w['policy']['retain'] == 'full'


def filtered(w, facts):
    """Check the field allowlist again even when the box claims to have filtered."""
    result = {}
    if facts.get('incomplete') is True:
        result['incomplete'] = True
    if 'check' in w['reads']:
        check = facts.get('check')
        result.update(
            check=check if check in ('failed', 'passed') else 'unknown',
            merged=facts.get('merged') is True,
            deployment='unknown',
        )
    if 'question' in w['reads']:
        state = facts.get('state')
        if facts.get('operation') in ('instruction', 'answer'):
            result['operation'] = facts['operation']
        result.update(
            state=state if state in ('waiting', 'working', 'idle', 'ambiguous', 'changed', 'unknown') else 'missing',
            bound=facts.get('bound') is True,
        )
    if 'thread' in w['reads']:
        result['linked'] = facts.get('linked') is True
        result['can_reply'] = facts.get('can_reply') is True
    if full(w):
        for key in ('task', 'question_text', 'result', 'message', 'message_ts'):
            value = facts.get(key)
            if ('thread' if key.startswith('message') else 'question') in w['reads'] and isinstance(value, str):
                if len(value) > 2000 or '\x00' in value:
                    result['incomplete'] = True
                else:
                    result[key] = value.encode(errors='replace').decode()
    return result


def unpack(row):
    return row.pop('settings') | row


class Watches(Store):
    def inbox(self):
        self.purge()
        return [unpack(r) for r in self.rows(CURRENT + " order by (i.state='pending') desc,i.id", (self.now(),))]

    def detail(self, key):
        rows = self.rows(CURRENT + ' and i.id=%s', (self.now(), key))
        if not rows:
            return {}
        item = unpack(rows[0])
        item['history'] = self.rows(
            """select d.revision,d.actor,d.action,d.decided,a.outcome
            from console_decision d left join console_attempt a on a.item=d.item and a.revision=d.revision
            and d.action='approve' where d.item=%s order by d.decided,d.revision""",
            (key,),
        )
        return item

    def _revision(self, key, revision, evidence, draft, state):
        self.conn.execute(
            """insert into console_revision(item,revision,evidence,draft,created)
            values(%s,%s,%s,%s,%s)""",
            (key, revision, Jsonb(evidence), draft, self.now()),
        )
        self.conn.execute(
            'update console_item set revision=%s,state=%s,prompt=null where id=%s', (revision, state, key)
        )

    def _record(self, w, kind, evidence, draft, allowed):
        # The caller holds the watch lock. A poll never replaces an owner's edit
        # on unchanged evidence or reopens an uncertain delivery.
        existing = self.rows(CURRENT + ' and i.watch=%s and i.kind=%s for update of i', (self.now(), w['id'], kind))
        if existing:
            old = existing[0]
            if old['state'] == 'unknown' or (old['evidence'] == evidence and old['state'] != 'changed'):
                return old['id']
            key = old['id']
            revision = old['revision'] + 1
        else:
            key = self.rows(
                """insert into console_item(watch,kind,revision,state)
                values(%s,%s,1,'manual') returning id""",
                (w['id'], kind),
            )[0]['id']
            revision = 1
        if evidence.get('incomplete') or not full(w):
            draft = None
        self._revision(key, revision, evidence, draft, 'pending' if allowed and draft else 'manual')
        return key

    def observe(self, *, target, thread, check, draft):
        """Accept an exact observation from an already verified adapter."""
        with self.conn.transaction():
            matches = self.rows(
                """select * from console_watch where state='active' and expires>%s
                and settings->'target'=%s and settings->'thread'=%s for update""",
                (self.now(), Jsonb(target), Jsonb(thread)),
            )
            if len(matches) != 1:
                return {}
            w = unpack(matches[0])
            if 'check' not in w['reads']:
                return {}
            self.conn.execute("update console_watch set status='ok',last_success=%s where id=%s", (self.now(), w['id']))
            evidence = {'check': check if full(w) else 'unknown'}
            key = self._record(w, 'agent', evidence, draft, 'question' in w['reads'])
            return self.detail(key)

    def poll(self):
        for w in self.watches():
            now = self.now()
            due = w['expires'] if w['once'] else now + timedelta(seconds=w['interval_seconds'])
            claimed = self.conn.execute(
                """update console_watch set due=%s where id=%s and generation=%s
                and state='active' and due<=%s and expires>%s""",
                (due, w['id'], w['generation'], now, now),
            )
            if not claimed.rowcount:
                continue
            try:
                facts = self.box.read(w)
                status = facts.get('status')
                info = filtered(w, facts) if status == 'ok' else {}
            except FAILURES:
                status, info = 'unknown', {}
            with self.conn.transaction():
                ok = status == 'ok'
                saved = self.conn.execute(
                    """update console_watch set status=%s,roster=%s,
                    last_success=case when %s then %s else last_success end
                    where id=%s and generation=%s and due=%s and expires>%s""",
                    (
                        status if status in ('ok', 'changed') else 'unknown',
                        Jsonb(info),
                        ok and info.get('state') != 'unknown',
                        self.now(),
                        w['id'],
                        w['generation'],
                        due,
                        self.now(),
                    ),
                )
                if not saved.rowcount:
                    continue
                if not ok:
                    self.conn.execute(
                        """update console_item set state='changed',prompt=null
                        where watch=%s and state in ('pending','later')""",
                        (w['id'],),
                    )
                    continue
                self._apply(w, info)

    def _apply(self, w, info):
        if info.get('linked') is False:
            self._record(w, 'unmatched', {k: v for k, v in info.items() if k.startswith('message')}, None, False)
            info = {k: v for k, v in info.items() if not k.startswith('message')}
        waiting = info.get('state') == 'waiting'
        if 'question' not in w['reads'] and info.get('linked'):
            self._reply(w, info)
            return
        if info.get('check') == 'failed' or waiting or info.get('linked') or info.get('result'):
            draft = (
                'Investigate the failed check and report back. Leave files unchanged.'
                if info.get('check') == 'failed'
                else 'Report the current status. Leave files unchanged.'
            )
            allowed = info.get('bound') and w['policy'].get('agent_write') and waiting
            self._record(w, 'agent', info, draft, allowed)
        else:
            self.conn.execute(
                """update console_item set state='changed',prompt=null
                where watch=%s and kind='agent' and state in ('pending','later')""",
                (w['id'],),
            )
        self.conn.execute(
            """update console_item i set state='changed',prompt=null
            from console_revision r where i.watch=%s and i.kind='reply' and i.state in ('pending','later')
            and r.item=i.id and r.revision=i.revision and r.evidence<>%s""",
            (w['id'], Jsonb(info)),
        )

    def _reply(self, w, info):
        checked = info.get('check', 'unknown')
        merged = 'yes' if info.get('merged') else 'no' if 'merged' in info else 'unknown'
        draft = f'Checks: {checked}. Merged: {merged}. Deployment: unknown.'
        return self._record(w, 'reply', info, draft, w['policy'].get('reply') and info.get('can_reply'))

    def propose_reply(self, key, revision):
        with self.conn.transaction():
            rows = self.rows(
                CURRENT
                + """ and i.id=%s and i.revision=%s and w.state='active'
                and w.status='ok' and w.roster=r.evidence for update of w,i""",
                (self.now(), key, revision),
            )
            if rows and rows[0]['evidence'].get('linked'):
                item = unpack(rows[0])
                return self._reply(item | {'id': item['watch']}, item['evidence'])
