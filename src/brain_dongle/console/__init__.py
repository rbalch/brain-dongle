"""One owner decision service for the terminal and authenticated Socket Mode events."""

from uuid import UUID, uuid4

from .binding import valid_text
from .connected import Connected
from .coverage import Coverage
from .planning import plan_start as plan_start
from .store import fields
from .watches import CURRENT, FAILURES, full, unpack

NOTICE = 'A decision needs your attention.'


def usable(item):
    return item and item['watch_state'] == 'active' and item['status'] == 'ok'


def reviewable(item):
    return usable(item) and item['state'] == 'pending' and item['policy']['phone'] == 'review' and full(item)


def identity(item, actor):
    if actor == {'terminal': 'owner'}:
        return 'terminal'
    if (
        reviewable(item)
        and item['root']
        and item['prompt']
        and actor == item['personal'] | {'thread': item['root'], 'message': item['prompt']}
    ):
        return 'phone'
    return None


class ConsoleService(Coverage, Connected):
    def phone_preview(self, key):
        item = self.detail(key)
        if not usable(item) or item['policy']['phone'] == 'off':
            return None
        if not reviewable(item) or not all(item['policy'].get(k) for k in ('audience', 'archive')):
            return {'text': NOTICE}
        return {'text': NOTICE, 'revision': item['revision'], 'draft': item['draft']}

    def bind_prompt(self, key, revision, **actor):
        if isinstance(key, UUID):
            return self.bind_question(key, revision, actor)
        with self.conn.transaction():
            item = self._current(key, revision)
            if not reviewable(item) or item['prompt'] or not fields(actor, 'thread message'):
                return False
            if item['root'] and item['root'] != actor['thread']:
                return False
            if actor != item['personal'] | {'thread': actor['thread'], 'message': actor['message']}:
                return False
            self.conn.execute(
                'update console_item set root=%s,prompt=%s where id=%s', (actor['thread'], actor['message'], key)
            )
            return True

    def _current(self, key, revision):
        rows = self.rows(CURRENT + ' and i.id=%s and i.revision=%s for update of w,i', (self.now(), key, revision))
        return unpack(rows[0]) if rows else {}

    def decide(self, key, revision, action, *, actor, text=None):
        if type(revision) is not int or action not in ('edit', 'ask', 'deny', 'later', 'review', 'approve'):
            return False
        if action in ('edit', 'ask') and not valid_text(text):
            return False
        if self.conn.info.transaction_status:
            raise RuntimeError('a decision needs its own transaction')
        with self.conn.transaction():
            item = self._current(key, revision)
            if not usable(item) or not (who := identity(item, actor)):
                return False
            if item['state'] != ('later' if action == 'review' else 'pending'):
                return False
            if action == 'ask' and item['kind'] != 'agent':
                return False
            if action == 'approve' and not valid_text(item['draft']):
                return False
            if action == 'approve':
                # Reserve the action first. A crash at any later point must not
                # expose another working button, even before a receipt arrives.
                request = str(uuid4())
                self.conn.execute(
                    """insert into console_attempt(request_id,item,revision,started)
                    values(%s,%s,%s,%s)""",
                    (request, key, revision, self.now()),
                )
                self.conn.execute("update console_item set state='unknown',prompt=null where id=%s", (key,))
            elif action in ('edit', 'ask', 'review'):
                draft = item['draft'] if action == 'review' else text
                self._revision(key, revision + 1, item['evidence'], draft, 'pending')
            else:
                self.conn.execute(
                    'update console_item set state=%s,prompt=null where id=%s',
                    ('denied' if action == 'deny' else 'later', key),
                )
            self.conn.execute(
                'insert into console_decision values(%s,%s,%s,%s,%s)', (key, revision, who, action, self.now())
            )
        if action == 'approve':
            self._dispatch(item, request)
        return True

    def _dispatch(self, item, request):
        target = item['target']
        try:
            if hasattr(self.box, 'verify'):
                same = self.box.verify(item)
            else:
                same = self.box.inspect(target['host']) == target
        except FAILURES:
            same = False
        current = self.detail(item['id'])
        if not (
            same
            and usable(current)
            and current['state'] == 'unknown'
            and current['generation'] == item['generation']
            and current['revision'] == item['revision']
        ):
            outcome = 'changed'
        else:
            try:
                if hasattr(self.box, 'dispatch'):
                    outcome = self.box.dispatch(item, request)
                else:
                    outcome = self.box.deliver(target=target, text=item['draft'], request_id=request)
            except FAILURES:
                outcome = 'unknown'
        self._finish(item, request, outcome)

    def _finish(self, item, request, outcome):
        if outcome not in ('received', 'changed', 'manual'):
            return
        with self.conn.transaction():
            changed = self.conn.execute(
                """update console_attempt set outcome=%s
                where request_id=%s and outcome='unknown'""",
                (outcome, request),
            )
            if changed.rowcount:
                self.conn.execute(
                    """update console_item set state=%s
                    where id=%s and revision=%s and state='unknown'""",
                    (outcome, item['id'], item['revision']),
                )

    def receipt(self, key):
        item = self.detail(key)
        if not usable(item) or item['state'] != 'unknown' or not hasattr(self.box, 'receipt'):
            return
        rows = self.rows(
            'select request_id from console_attempt where item=%s and revision=%s', (key, item['revision'])
        )
        if rows:
            request = str(rows[0]['request_id'])
            try:
                if self.box.receipt(item, request) == 'received':
                    self._finish(item, request, 'received')
            except FAILURES:
                return
