"""Owner console with background roster reads."""

import curses as c
import os
import time
from contextlib import suppress
from copy import deepcopy
from datetime import timedelta
from threading import Thread

from brain_dongle.tag_queue import QueueColors, clip, colors, wrapped

from . import actions as connected
from .projects import catalog, live_details, read_in_background, summary
from .watches import FAILURES

TABS = ('1 Inbox', '2 Agents', '3 Boxes')
STATES = ('waiting', 'working', 'idle')
ENTER = ('\r', '\n', c.KEY_ENTER)
HELP = """1 Inbox   2 Agents   3 Boxes
← → change tabs. ↑ ↓ select a row.
[ ] or PgUp/PgDn page. Home/End jump.
c changes the preview size. i toggles icons.
a adds a box from Boxes. r refreshes boxes.
p switches Projects and Agents.
j opens Jobs inside Agents. Track job
from a connected agent. Open a job to
hand off to another agent or close it.
Review the destination and text first.
Tab shows actions such as Give work.
A reply or choice answers immediately.
From Boxes, connect clients and set up
Private Slack or Planner settings. Choose
Start work for a read-only plan. Choose
PR feedback to review current coverage.
f shows coverage for all projects.
Press Enter on a project to see its tabs.
Open in Herdr uses a verified SSH login.
Choose the session yourself on the box.
Enter opens details. Esc returns.
Read the whole draft before approving.
Tab picks an action. Arrows change it.
Enter confirms the selected action.
Ask starts a new draft, for example
"Which checks failed?" Edit revises it.
Neither sends until you approve.
Later pauses a proposal. Review reopens it.
Reply makes a separate company Slack draft.
Open an agent for SSH. Use the native
client for permissions. No keys go to a pane.
q quits outside the editor."""


def clean(value):
    return ''.join(ch if ch.isprintable() or ch in '\uec82\uec81\uf198' else ' ' for ch in str(value))


def box_id(row):
    t = row['target']
    if row.get('entry') in ('question', 'job', 'review'):
        return ('registered', t['box'])
    if 'entry' in row:
        return ('registered', row['id'])
    return t['company'], t['host'], t['host_id'], t.get('user')


def session(row):
    if row.get('entry') == 'job':
        return (*box_id(row), ('job', row['id']))
    if row.get('entry') in ('question', 'review'):
        a = row['target']
        return (*box_id(row), (a['herdr_session'], a['agent'], a.get('session'), a['pane_id']))
    if row.get('entry') == 'project':
        return (*box_id(row), ('workspace', row['workspace']))
    if row.get('entry') == 'agent':
        a = row['agent']
        return (*box_id(row), (a['herdr_session'], a['agent'], a.get('session'), a['pane_id']))
    return (*box_id(row), (row['target'].get('agent'), row['target'].get('session')))


def destination(row):
    if row.get('kind') == 'reply':
        return 'Slack'
    if row.get('kind') == 'unmatched':
        return 'Local'
    return row['target'].get('agent', 'Agent')


def label(row):
    if row.get('entry') == 'agent':
        return row['agent']['agent']
    t = row['target']
    return f'{destination(row)} {t.get("session", "")}'


def stamp(row):
    return row['id'], row['revision'], row['state'], row['generation'], row['status']


def agent_state(row):
    return row.get('agent', row['roster'])['state']


def details(row):
    if row.get('entry') in ('question', 'job', 'new job', 'review'):
        yield from connected.details(row)
        return
    if 'entry' in row:
        yield from live_details(row)
        return
    t = row['target']
    yield f'{t["company"]}  ·  {t["remote"]}  #{t["pr"]}'
    yield f'{t.get("user", "")}@{t["host"]}  ·  {t["account"]}'
    yield f'{t["worktree"]}  ·  {t["branch"]}'
    yield f'Head  {t["head"]}'
    yield f'Host key  {t["host_id"]}'
    if t.get('session'):
        yield f'Session  {t["session"]}  ·  Request  {t.get("question", "")}'
    yield f'Read  {row["status"]}  ·  Last success  {row["last_success"] or "never"}'
    if 'kind' not in row:
        yield from (f'{name}  {clean(value)}' for name, value in row['roster'].items())
        return
    yield f'To {destination(row)}  ·  {row["kind"]}  ·  Revision {row["revision"]}'
    yield f'Expires  {row["expires"]}'
    if row['thread']:
        yield 'Slack  ' + '  '.join(f'{k}={v}' for k, v in row['thread'].items())
    if row['kind'] == 'unmatched':
        yield 'Unmatched thread. Check the candidate PR above locally.'
    for name, value in row['evidence'].items():
        yield f'{name}  {clean(value)}'
    yield '── Exact draft ──'
    yield row['draft'] or 'Review on the company box.'
    yield '── End draft ──'
    if row['state'] == 'manual':
        yield 'Sending unavailable under this policy or client. Use the native client.'
    if row['state'] == 'unknown':
        yield 'Outcome unknown. Check the receipt before taking any further action.'
    for event in row['history']:
        yield f'{event["decided"]}  {event["actor"]}  v{event["revision"]}  {event["action"]}  {event["outcome"] or ""}'


class Console:
    def __init__(self, screen, service, open_worker):
        self.screen = screen
        self.service = service
        self.open_worker = open_worker
        self.ink = colors() if 'NO_COLOR' not in os.environ and c.has_colors() else QueueColors()
        self.tab = 0
        self.show_jobs = False
        self.workers = {}
        self.requested = set()
        self.by_project = False
        self.starts = [0, 0, 0]
        self.selected = None
        self.item_id = None
        self.compact = self.icons = self.help = False
        self.notice = ''
        self.height = self.width = 0
        self.close()
        self.refresh()
        if not any(item['state'] == 'pending' for item in self.inbox):
            if self.registered:
                self.tab = 1
                self.by_project = True
            elif not self.boxes:
                self.tab = 2
        if self.rows:
            self.select(0)

    def close(self):
        self.refreshing = False
        self.review = self.recipient = None
        self.opened = None
        self.editing = ''
        self.text = ''
        self.scroll = self.seen = 0
        self.menu = None
        self.actions = []
        self.help = False

    def refresh(self):
        watches = self.service.watches()
        now = self.service.now()
        self.inbox = self.service.inbox()
        live = {}
        boxes = {}
        for w in sorted(watches, key=lambda r: r['last_success'] or now - timedelta(days=36500)):
            recent = w['last_success'] and now - w['last_success'] <= timedelta(seconds=2 * w['interval_seconds'])
            if w['status'] == 'ok' and not recent:
                w = w | {'status': 'stale'}
            boxes[box_id(w)] = w
            if w['state'] == 'active' and w['status'] == 'ok' and w['roster'].get('state') in STATES:
                live[session(w)] = w
        registered = self.service.boxes()
        self.registered, self.projects, agents = catalog(registered if isinstance(registered, list) else [])
        self.agents = sorted(
            [*agents, *live.values()], key=lambda row: (*STATES, 'done', 'unknown').index(agent_state(row))
        )
        self.boxes = [*self.registered, *boxes.values()]
        questions = self.service.questions()
        if isinstance(questions, list):
            self.inbox = [*(r | {'entry': 'question'} for r in questions), *self.inbox]
        self.inbox.extend(connected.reviews(self.service))
        self.jobs = connected.jobs(self.service, self.agents) if self.show_jobs else []
        if self.by_project and not self.registered:
            self.by_project = False
        if self.opened:
            current = self.current
            if 'entry' in self.opened and (self.editing or self.review):
                self.refreshing = connected.refreshing(self.opened, self.registered)
                if self.refreshing:
                    self.actions = []
                    self.menu = None
                    self.seen = self.scroll = 0
                    return
                if connected.same_draft(self.opened, current):
                    return
            if (
                not current
                or (self.opened.get('entry') in ('question', 'review') and current != self.opened)
                or (not self.tab and 'entry' not in self.opened and stamp(current) != stamp(self.opened))
            ):
                self.close()
                self.notice = 'Request changed or gone. Select again.'
            elif self.tab and current != self.opened:
                self.close()
                self.notice = 'Target changed or stale. Open again.'

    @property
    def rows(self):
        if self.tab == 1 and self.show_jobs:
            return self.jobs
        return (self.inbox, self.projects if self.by_project else self.agents, self.boxes)[self.tab]

    @property
    def current(self):
        if self.opened and self.opened.get('entry') == 'new job':
            return connected.new_job(self.agents)
        for row in self.rows:
            if not self.tab and self.item_id == row['id']:
                return row
            if self.tab == 1 and self.selected == session(row):
                return row
            if self.tab == 2 and self.selected and self.selected[:-1] == box_id(row):
                return row
        return None

    def select(self, pos):
        if not self.rows:
            return
        row = self.rows[max(0, min(pos, len(self.rows) - 1))]
        self.selected = session(row)
        if not self.tab:
            self.item_id = row['id']
        elif not self.item_id_matches():
            self.item_id = next((i['id'] for i in self.inbox if session(i) == self.selected), None)

    def item_id_matches(self):
        return any(i['id'] == self.item_id and session(i) == self.selected for i in self.inbox)

    def put(self, y, text, style=0, x=0, width=None):
        self.screen.addstr(y, x, clip(clean(text), min(width or self.width, self.width - x)), style)

    def draw(self):
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        if (height, width - 1) != (self.height, self.width):
            self.seen = self.scroll = 0
            self.menu = None
        self.height, self.width = height, width - 1
        if width < 2:
            self.screen.refresh()
            return
        if height < 22 or width < 48:
            self.put(0, 'Resize to 48x22 or larger. q quit')
        else:
            span = self.width // 3
            pending = sum(row['state'] == 'pending' for row in self.inbox)
            for i, name in enumerate(TABS):
                if i == 0 and pending:
                    name += f' ({pending})'
                self.put(1, name.center(span), self.ink.selected if self.tab == i else self.ink.base, i * span)
            if self.help or self.opened:
                self.panel()
            else:
                self.listing()
        self.screen.refresh()

    def listing(self):
        rows = self.rows
        pos = rows.index(self.current) if self.current else None
        h, w = self.height, self.width
        stride = 3 if not self.tab and not self.compact else 1
        self.capacity = (h - 6 - (4 if self.tab == 2 else 0)) // stride
        start = min(self.starts[self.tab], max(0, len(rows) - self.capacity))
        if pos is not None:
            start = max(pos - self.capacity + 1, min(pos, start))
        self.starts[self.tab] = start
        end = min(len(rows), start + self.capacity)
        self.put(0, f'BRAIN DONGLE   ·   {start + 1 if rows else 0}-{end} of {len(rows)}', self.ink.key)
        heading = '   '.join(f'{sum(agent_state(r) == s for r in self.agents)} {s}' for s in STATES)
        if self.tab == 1 and self.show_jobs:
            heading = 'Jobs · n New job · j Agents'
        elif self.tab == 1 and self.by_project:
            heading = 'Projects  ·  p All agents'
        elif self.tab == 2:
            heading = 'a Add box   ·   r Refresh'
        if not self.tab:
            heading = 'Repository    Subject    Destination    State'
        if self.selected and pos is None:
            if not self.tab:
                heading = 'No request for this target'
            else:
                self.put(h - 3, 'Target missing or stale')
        self.put(2, self.notice or heading, self.ink.accent)
        if not rows:
            self.put(
                4,
                (
                    'No current projects. See 3 Boxes.'
                    if self.tab == 1 and self.by_project
                    else 'Press a to add an SSH box.'
                    if self.tab == 2
                    else 'No entries. See bdongle console --help.'
                ),
            )
        for i, row in enumerate(rows[start:end], start):
            y = 3 + (i - start) * stride
            t = row['target']
            style = self.ink.choice if i == pos else self.ink.panel
            self.put(y, '▸ ' if i == pos else '  ', style)
            if row.get('entry') == 'review':
                status = {'pending': 'Review post', 'posted': 'Posted', 'post_unknown': 'Outcome unknown'}[row['state']]
                self.put(y, f'{status} · {row["company"]} · {row["repo"]} #{row["pr"]}', style, 2)
                if stride == 3:
                    self.put(y + 1, row['receipt'] or row['text'] or 'Check receipt', style, 3)
                    self.put(y + 2, '─' * (w - 3), self.ink.frame, 2)
            elif row.get('entry') == 'question':
                name = {'answer': 'Question', 'feedback': 'Proposal', 'assignment': 'Work'}.get(row['kind'], 'Request')
                self.put(y, f'{name} · {t["company"]} · {t["agent"]} · {t["alias"]}', style, 2, w - 13)
                self.put(y, row['state'], style, w - 10)
                if stride == 3:
                    self.put(y + 1, (row['body'] or {}).get('text', 'Outcome unknown. Check receipt.'), style, 3)
                    self.put(y + 2, '─' * (w - 3), self.ink.frame, 2)
            elif row.get('entry') == 'job':
                self.put(y, f'{row["id"]} {row["company"]} {row["state"]} · {row["goal"]}', style, 2)
            elif self.tab == 0:
                ev = row['evidence']
                topic = 'Reply' if row['kind'] == 'reply' else ev.get('check', row['kind'])
                name = destination(row)
                icon = {'Slack': '\uf198', 'Claude': '\uec82', 'Codex': '\uec81'}.get(name, '') if self.icons else ''
                self.put(y, f'{t["remote"]}  #{t["pr"]} {topic}', style, 2, w - 27)
                self.put(y, f'To {icon}{name}', self.ink.warning if name == 'Slack' else self.ink.accent, w - 24, 13)
                self.put(y, row['state'], style, w - 10)
                if stride == 3:
                    self.put(y + 1, row['draft'] or ev.get('message', 'Review locally'), style, 3)
                    self.put(y + 2, '─' * (w - 3), self.ink.frame, 2)
            elif row.get('entry') == 'project':
                self.put(y, summary(row), style, 2)
            elif row.get('entry') == 'agent':
                a = row['agent']
                self.put(y, f'{a["agent"]}  {a["state"]:<7} {t["alias"]}  {a["workspace_id"]}  {a["tab_id"]}', style, 2)
            elif self.tab == 1:
                info = row['roster']
                self.put(y, label(row), style, 2, 15)
                self.put(y, info['state'], style, 18, 8)
                location = f'{t["host"]}  {t["remote"]}  ' if w >= 70 else ''
                self.put(y, location + info.get('task', 'No task text'), style, 27)
            else:
                count = sum(box_id(a) == box_id(row) for a in self.agents)
                self.put(
                    y,
                    f'{t.get("alias", t["host"])}  {row["status"]}  {count} live  {row["last_success"] or "never"}',
                    style,
                    2,
                )
        if self.tab == 2 and self.current:
            roster = self.roster(self.current)
            self.put(h - 7, 'Selected box · Enter for full roster', self.ink.key)
            for i, line in enumerate(roster[:3]):
                self.put(h - 6 + i, line)
        if self.tab == 1 and self.current:
            t = self.current['target']
            self.put(h - 3, f'{t["host"]}  {t.get("remote", t["company"])}  {t.get("branch", "")}', self.ink.key)
        self.put(h - 2, '↑↓ Move   Enter Open   [ ] Page   ←→ Tabs', self.ink.key)
        keys = 'p Projects' if self.tab == 1 and self.registered else 'c Compact  i Icons'
        if self.tab == 1 and self.by_project:
            keys = 'p All agents'
        if self.tab == 1 and self.registered:
            keys = 'j Jobs  ' + keys
            if self.show_jobs:
                keys = 'j Agents  n New job'
        if self.tab == 2:
            keys = 'a Add box'
        self.put(h - 1, keys + '  r Refresh  ? Help  q Quit', self.ink.key)

    def roster(self, row):
        agents = [a for a in self.agents if box_id(a) == box_id(row)]
        agents.sort(key=lambda r: session(r) != self.selected)
        return [
            f'{label(a)}  {agent_state(a)}  {a.get("workspace") or a["target"].get("remote", "")}' for a in agents
        ] or ['No live agents']

    def panel(self):
        h, w = self.height, self.width
        row = self.opened or {}
        if self.refreshing:
            self.put(h - 1, 'Refreshing target · Wait to send · Esc Cancel', self.ink.warning)
            if not self.editing:
                self.put(3, self.review or '')
                return
        if self.editing:
            self.put(0, self.editing.title() + ' draft', self.ink.key)
            body = self.text[: self.cursor] + '▏' + self.text[self.cursor :]
            lines = list(wrapped(body, w - 3))
            focus = max(i for i, r in enumerate(lines) if r.offset <= self.cursor)
            first = max(0, focus - h + 6)
            for i, line in enumerate(lines[first : first + h - 5]):
                self.put(3 + i, line.text, self.ink.panel, 1)
            self.put(h - 2, self.notice or '←→ Move   Home/End   Del   Backspace')
            key = 'Save draft'
            if self.editing in ('reply', 'suggest changes'):
                key = 'Send reply'
            elif self.editing in ('close job', 'track job'):
                key = self.editing.title()
            elif 'entry' in row:
                key = 'Review'
            if not self.refreshing:
                self.put(h - 1, 'Enter ' + key + '   Esc Cancel')
            return
        body = HELP if self.help else '\n'.join(details(row))
        if self.review and not self.help and row.get('entry') == 'new job':
            body = 'Goal · ' + self.review + '\n' + body
        elif self.review and not self.help:
            title = 'Hand off' if row['entry'] == 'job' else 'Give work'
            if row['entry'] == 'review':
                title = 'Follow up'
            body = '\n'.join(
                [title, *connected.recipient(self.recipient), '── Exact text ──', self.review, '── End ──']
            )
        if self.tab == 2 and not self.help:
            body += '\n' + '\n'.join(self.roster(row))
        lines = list(wrapped(body, w - 3))
        self.capacity = h - 5
        self.limit = max(0, len(lines) - self.capacity)
        self.scroll = min(self.limit, self.scroll)
        end = min(len(lines), self.scroll + self.capacity)
        for i, line in enumerate(lines[self.scroll : end]):
            self.put(3 + i, line.text, self.ink.panel, 1)
        title = 'Help' if self.help else row['state']
        self.put(0, f'{title.upper()}    {self.scroll + 1}-{end} of {len(lines)}', self.ink.key)
        if self.scroll <= self.seen:
            self.seen = max(self.seen, end)
        self.actions = [] if self.help else self.options(self.seen >= len(lines))
        if self.menu is not None and self.actions:
            self.put(h - 2, '←→ ' + self.actions[self.menu].title() + '   Enter Confirm   Esc Back', self.ink.warning)
        elif self.actions:
            caption = 'Tab  ' + ' '.join(a.title() for a in self.actions)
            if not self.tab and 'entry' not in row and row['state'] == 'pending' and 'approve' not in self.actions:
                caption = 'Scroll to review  ·  Tab Actions'
            self.put(h - 2, caption, self.ink.key)
        elif not self.help:
            self.put(h - 2, 'Scroll to review' if self.seen < len(lines) else 'No actions available.', self.ink.warning)
        self.put(h - 1, '↑↓ Scroll  [ ] Page  Esc Back  ? Help  q Quit', self.ink.key)

    def options(self, complete):
        row = self.opened or {}
        if row.get('entry') == 'new job':
            return [f'track {n + 1}' for n in range(len(row['targets']))] if complete else []
        if self.review:
            return ['send', 'change draft'] if complete else []
        if 'entry' in row:
            return connected.options(row, complete)
        if self.tab:
            return ['ssh'] if row['status'] == 'ok' and row['state'] == 'active' else []
        if row['status'] != 'ok' or row['watch_state'] != 'active':
            return []
        actions = []
        if row['state'] == 'pending':
            if complete:
                actions.append('approve')
            actions += ['edit', 'later', 'deny']
            if row['kind'] == 'agent':
                actions.append('ask')
        elif row['state'] == 'later':
            actions.append('review')
        elif row['state'] == 'unknown':
            actions.append('receipt')
        if row['kind'] == 'agent' and row['evidence'].get('linked'):
            actions.append('reply')
        return actions

    def act(self, action):
        row = self.opened or {}
        self.menu = None
        if 'entry' in row and action != 'open in herdr':
            if self.editing or action in self.actions:
                connected.act(self, action)
            return
        if action in ('edit', 'ask') and not self.editing:
            self.overflow = False
            self.editing = action
            self.text = row['draft'] if action == 'edit' else ''
            self.cursor = len(self.text)
            return
        key = row['id']
        if action in ('ssh', 'open in herdr'):
            self.refresh()
            if self.opened != row:
                return
            c.endwin()
            try:
                if action == 'open in herdr':
                    if not self.service.open_agent(key, row['agent']):
                        self.notice = 'Session changed or unavailable.'
                else:
                    self.service.box.terminal(row)
            except FAILURES:
                self.notice = 'Could not verify or open the box.'
            finally:
                self.screen.refresh()
        elif action == 'receipt':
            self.service.receipt(key)
        elif action == 'reply':
            reply = self.service.propose_reply(key, row['revision'])
            if reply:
                self.item_id = reply
        else:
            extra = {'text': self.text} if self.editing else {}
            accepted = self.service.decide(key, row['revision'], action, actor={'terminal': 'owner'}, **extra)
            if not accepted:
                self.notice = 'Draft rejected or request changed.'
        self.close()
        self.refresh()

    def edit(self, k):
        if k in ENTER:
            if not self.overflow:
                self.act(self.editing)
            else:
                self.notice = 'Draft limit reached. Delete to continue.'
            return
        if k == '\x1b':
            if self.refreshing or self.editing == 'new job':
                self.close()
            self.editing = self.text = ''
            return
        p = self.cursor
        if k == c.KEY_HOME:
            self.cursor = 0
        elif k == c.KEY_END:
            self.cursor = len(self.text)
        elif k == c.KEY_LEFT:
            self.cursor = max(0, p - 1)
        elif k == c.KEY_RIGHT:
            self.cursor = min(p + 1, len(self.text))
        elif k == c.KEY_DC:
            self.text = self.text[:p] + self.text[p + 1 :]
        elif k in ('\x7f', '\b', c.KEY_BACKSPACE) and p:
            self.text = self.text[: p - 1] + self.text[p:]
            self.cursor -= 1
        elif isinstance(k, str) and k.isprintable():
            if len(self.text) >= 4000:
                self.overflow = True
                self.notice = 'Draft limit reached. Delete to continue.'
                return
            self.text = self.text[:p] + k + self.text[p:]
            self.cursor += 1
        if len(self.text) < 4000:
            self.overflow = False

    def refresh_boxes(self, *, scheduled):
        self.workers = {k: worker for k, worker in self.workers.items() if worker.is_alive()}
        active = {row['id'] for row in self.registered if row['state'] == 'active'}
        self.requested.intersection_update(active)
        if not scheduled:
            self.requested.update(active - self.workers.keys())
        for box in self.registered:
            key = box['id']
            due_only = key not in self.requested
            if key in self.workers or key not in active or (due_only and box['due'] > self.service.now()):
                continue
            if len(self.workers) >= 8:
                break
            worker = Thread(
                target=read_in_background,
                args=(self.open_worker, self.service.box, self.service.now, key, due_only),
                daemon=True,
            )
            self.requested.discard(key)
            self.workers[key] = worker
            worker.start()

    def add_box(self):
        from brain_dongle.commands.console import SSH_HELP, is_file, setup_box

        c.endwin()
        try:
            alias = input('Add box · SSH name > ').strip()
            if not alias:
                return
            if is_file(alias):
                self.notice = 'Enter a plain SSH name.'
                return
            if setup_box(self.service, alias):
                self.notice = 'Setup failed. Check the box details.'
                return
            self.refresh()
            added = next((r for r in self.registered if r['target']['alias'] == alias), None)
            if added:
                self.tab = 1
                self.by_project = True
                self.show_jobs = False
                self.selected = None
                self.select(next((i for i, r in enumerate(self.projects) if r['id'] == added['id']), 0))
        except (EOFError, KeyboardInterrupt):
            self.notice = 'Setup interrupted.'
        except FAILURES:
            self.notice = SSH_HELP
        finally:
            self.screen.refresh()

    def toggle_projects(self):
        current = self.current
        self.by_project = not self.by_project
        self.selected = None
        self.starts[1] = 0
        index = 0
        if current and current.get('workspace'):
            index = next(
                (
                    i
                    for i, r in enumerate(self.rows)
                    if box_id(r) == box_id(current) and r.get('workspace') == current['workspace']
                ),
                0,
            )
        self.select(index)

    def key(self, k):
        self.notice = ''
        if self.height and (self.width < 47 or self.height < 22):
            return k != 'q'
        if self.refreshing and k in ENTER:
            return True
        if self.editing:
            self.edit(k)
            return True
        if k == 'q':
            return False
        if k == '\x1b':
            if self.help:
                self.help = False
                self.seen = self.scroll = 0
            elif self.menu is not None:
                self.menu = None
            else:
                self.close()
        elif self.refreshing:
            return True
        elif k == '?':
            self.help = not self.help
            self.menu = None
            self.seen = self.scroll = 0
        elif self.menu is not None:
            if k in ENTER:
                self.act(self.actions[self.menu])
            elif k in (c.KEY_UP, c.KEY_LEFT, c.KEY_RIGHT, c.KEY_DOWN, '\t'):
                self.menu = (self.menu + (-1 if k in (c.KEY_UP, c.KEY_LEFT) else 1)) % len(self.actions)
        elif k == '\t' and self.actions:
            self.menu = 0
        elif k in ('1', '2', '3', c.KEY_RIGHT, c.KEY_LEFT):
            self.close()
            self.tab = int(k) - 1 if isinstance(k, str) else (self.tab + (1 if k == c.KEY_RIGHT else -1)) % 3
            if not self.selected or (not self.current and self.registered):
                self.select(0)
        elif self.help or self.opened:
            if k == 'e' and 'edit' in self.actions:
                self.act('edit')
            else:
                self.scroll = self.move(k, self.scroll, self.limit)
        elif k == 'c':
            self.compact = not self.compact
            self.starts[0] = 0
        elif k == 'i':
            self.icons = not self.icons
        elif k == 'f' and self.registered:
            connected.tools_menu(self, None, 'pr feedback')
            self.refresh()
        elif k == 'r':
            self.refresh()
            self.refresh_boxes(scheduled=False)
        elif k == 'a' and self.tab == 2:
            self.add_box()
        elif k == 'n' and self.show_jobs and self.tab == 1:
            self.refresh()
            new = connected.new_job(self.agents)
            if new['targets']:
                self.opened = deepcopy(new)
                self.editing = 'new job'
                self.cursor = 0
                self.overflow = False
            else:
                self.notice = 'No connected agents with history access.'
        elif k == 'j' and self.tab == 1:
            self.show_jobs = not self.show_jobs
            self.by_project = False
            self.selected = None
            self.starts[1] = 0
            self.refresh()
            self.select(0)
        elif k == 'p' and self.tab == 1 and self.registered:
            self.show_jobs = False
            self.toggle_projects()
        elif k in ENTER and self.current:
            current = self.current
            if self.tab or current.get('entry') in ('question', 'review'):
                self.opened = deepcopy(current)
            else:
                detail = self.service.detail(current['id'])
                if detail and stamp(detail) == stamp(current):
                    self.opened = detail.copy()
                else:
                    self.notice = 'Request changed or gone. Select again.'
                    self.refresh()
        elif k in (c.KEY_UP, c.KEY_DOWN, c.KEY_HOME, c.KEY_END, c.KEY_PPAGE, c.KEY_NPAGE, '[', ']'):
            pos = self.rows.index(self.current) if self.current else -1
            self.select(self.move(k, pos, len(self.rows) - 1))
            if k in (c.KEY_PPAGE, c.KEY_NPAGE, '[', ']'):
                self.starts[self.tab] = self.move(k, self.starts[self.tab], max(0, len(self.rows) - 1))
        return True

    def move(self, k, pos, last):
        if k in (c.KEY_HOME, c.KEY_END):
            return 0 if k == c.KEY_HOME else last
        page = getattr(self, 'capacity', 1)
        delta = {c.KEY_UP: -1, c.KEY_DOWN: 1, c.KEY_PPAGE: -page, c.KEY_NPAGE: page, '[': -page, ']': page}
        return max(0, min(last, pos + delta.get(k, 0)))


def main(screen, service, open_worker):
    screen.keypad(True)
    screen.timeout(1000)
    c.set_escdelay(35)
    with suppress(c.error):
        c.curs_set(0)
    app = Console(screen, service, open_worker)
    updated = time.monotonic()
    while True:
        if time.monotonic() - updated >= 2:
            app.refresh()
            app.refresh_boxes(scheduled=True)
            updated = time.monotonic()
        app.draw()
        try:
            key = screen.get_wch()
        except c.error:
            continue
        if not app.key(key):
            return


def run(service, open_worker):
    c.wrapper(main, service, open_worker)
