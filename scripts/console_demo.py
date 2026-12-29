"""Offline design study. All changes live in memory until the demo exits."""

import curses as c
import os
import sys
from dataclasses import dataclass, replace

from brain_dongle.tag_queue import QueueColors, cells, clip, colors, wrapped

B = c.A_BOLD
TABS = ('Inbox', 'Agents', 'Boxes')
ACTIONS = (('y', 'Approve'), ('e', 'Edit'), ('d', 'Deny'), ('l', 'Later'))
ENTER = ('\n', '\r', c.KEY_ENTER)


# Nerd Fonts 3.5: cod-claude, cod-openai and fa-slack.
ICONS = {'Claude': '\uec82', 'Codex': '\uec81', 'Slack': '\uf198'}


def destination_colors():
    palette = {
        'Claude': (c.COLOR_YELLOW, 215, 0xFFB16D),
        'Codex': (c.COLOR_CYAN, 117, 0x7DCFFF),
        'Slack': (c.COLOR_MAGENTA, 183, 0xCDA5FF),
    }
    if 'NO_COLOR' in os.environ or not c.has_colors() or c.COLORS < 8 or c.COLOR_PAIRS < 4:
        return dict.fromkeys(palette, B)
    direct = c.COLORS >= 1 << 24
    result = {}
    for n, (service, (basic, indexed, rgb)) in enumerate(palette.items(), 1):
        fg = rgb if direct else indexed if c.COLORS >= 256 else basic
        bg = 0x191B1A if direct else 234 if c.COLORS >= 256 else c.COLOR_BLACK
        c.init_pair(n, fg, bg)
        result[service] = c.color_pair(n) | B
    return result


@dataclass
class Item:
    company: str
    host: str
    agent: str
    repo: str
    branch: str
    pr: str
    summary: str
    reason: str
    task: str
    state: str = 'Review'
    revision: int = 1
    slack_reply: bool = False

    @property
    def service(self):
        if self.state == 'Offline':
            return None
        return 'Slack' if self.slack_reply else self.agent.split()[0]

    @property
    def repo_id(self):
        return f'{self.company}/{self.repo}'

    @property
    def checks(self):
        if self.state == 'Offline':
            return 'Unknown'
        return 'Failed' if self.company == 'Acme' else 'Passed'

    def target(self):
        return f'{self.company.lower()}-ryan@{self.host}  ·  ~/work/{self.repo}  ·  {self.branch}'


def examples():
    return [
        Item(
            'Acme',
            'acme-dev',
            'Claude 8a71',
            'payments',
            'fix/upgrade',
            '#42',
            'Upgrade test failed',
            'CI failed twice on the upgrade step. Claude still has the original session.',
            'Investigate the failing upgrade test. Report the cause. Leave files unchanged.',
        ),
        Item(
            'North',
            'north-dev',
            'Codex 5b02',
            'payments',
            'fix/tax',
            '#42',
            'Reply ready',
            'All checks passed. Taylor asked for a status update in the release thread.',
            'The fix passed CI. I will confirm once it ships.',
            slack_reply=True,
        ),
        Item(
            'Grove',
            'grove-dev',
            'Claude c307',
            'reports',
            'export/csv',
            '#18',
            'Session unreachable',
            'Last check 24 minutes ago. Reconnect to verify the session before continuing.',
            '',
            'Offline',
        ),
        Item(
            'Vale',
            'vale-dev',
            'Codex 4d12',
            'catalog',
            'fix/import',
            '#87',
            'Review requested',
            'A reviewer asked for coverage of empty exports.',
            'Check the empty export case and suggest a test. Leave files unchanged.',
        ),
    ]


@dataclass(frozen=True)
class Session:
    name: str
    state: str
    job: str


# Extra sessions share the checkout shown for each synthetic machine.
ROSTERS = {
    'acme-dev': (
        Session('Codex c129', 'Working', 'Review retry logic'),
        Session('Claude f631', 'Idle', 'Finished test plan'),
    ),
    'north-dev': (
        Session('Claude 14aa', 'Waiting', 'Decide rounding'),
        Session('Codex dc87', 'Working', 'Check tax fixtures'),
        Session('Claude 239b', 'Working', 'Trace refunds'),
        Session('Codex 39ae', 'Working', 'Audit retry limits'),
        Session('Claude 604c', 'Working', 'Review totals'),
        Session('Codex b317', 'Idle', 'API review done'),
        Session('Claude aa49', 'Idle', 'Tax examples done'),
    ),
    'vale-dev': (
        Session('Claude 38f1', 'Waiting', 'Pick export fields'),
        Session('Codex 031e', 'Waiting', 'Pick CSV delimiter'),
        Session('Claude 732c', 'Working', 'Trace missing items'),
        Session('Codex 1ef2', 'Working', 'Compare two exports'),
        Session('Claude eb9a', 'Working', 'Check batch limits'),
        Session('Codex 366c', 'Working', 'Test empty imports'),
        Session('Claude cd11', 'Working', 'Verify column order'),
        Session('Codex f2b1', 'Idle', 'Schema review done'),
    ),
}
STATES = ('Waiting', 'Working', 'Idle')


# One follow-up for each named session. A second session can share a host and PR.
FOLLOW_UPS = {
    'Claude 14aa': 'Use half-even rounding and add a test for a half cent.',
    'Claude 38f1': 'Include item ID and title. Leave customer fields out.',
    'Codex 031e': 'Keep commas as the default. Test an escaped comma in the title.',
    'Codex c129': 'Compare the current retry limit with the last release.',
    'Codex dc87': 'Report which sample tax rates changed since yesterday.',
    'Claude 732c': 'Trace one missing item from the import to the search results.',
    'Claude 239b': 'Check whether partial refunds use the same rounding rule.',
    'Codex 1ef2': 'Compare the new export with the Monday sample. List missing headers.',
    'Codex 39ae': 'Check if a second retry can charge the same invoice twice.',
    'Claude eb9a': 'Measure the largest batch that fits in the test fixture.',
    'Claude 604c': 'Look for a one-cent difference between line items and totals.',
    'Codex 366c': 'Add an empty input case to the import test plan.',
    'Claude cd11': 'Check that the first three fields still match the old export.',
    'Codex b317': 'Summarize API changes for the release notes.',
    'Codex f2b1': 'List the schema changes that still need a migration.',
    'Claude f631': 'List any upgrade steps missing from the test plan.',
    'Claude aa49': 'Show the examples that cover zero tax and refunds.',
}


def sessions(item):
    if item.state == 'Offline':
        return [Session(item.agent, 'Unknown', 'Last seen on ' + item.branch)]
    if item.state == 'Working':
        main = Session(item.agent, 'Working', item.task)
    elif item.state in ('Review', 'Later') and item.service != 'Slack':
        main = Session(item.agent, 'Waiting', item.summary)
    else:
        main = Session(item.agent, 'Idle', 'No active task')
    return [main, *ROSTERS.get(item.host, ())]


class Projects:
    """One shared set of examples for the console and the phone."""

    def __init__(self):
        self.selected = 0
        self.feedback = 'Please test two retries after a timeout.'
        self.revision = 1
        self.stage = 'Proposed feedback'
        self.goal = ''
        self.show_work = False
        self.answer = False
        self.rollout = False
        self.catalog = ''
        self.draft = ''
        self.composing = ''

    @property
    def pending(self):
        return self.stage in ('Proposed feedback', 'Approve post')

    @property
    def waiting(self):
        return bool(self.goal and not self.answer)

    def rows(self):
        return [
            ('Payments', self.stage, 'PR #42'),
            ('Web', 'Working' if self.rollout else 'Waiting', 'Rollout date'),
            ('Reports', 'Working', '3 of 5 tasks complete'),
            ('Docs', 'No agent', 'Preview open'),
            ('Payments', 'Idle', 'No assignment'),
            ('Catalog', 'Planning', 'Read-only') if self.catalog else ('Empty box', 'No projects', 'Start work'),
        ]

    def list_view(self, app, h):
        ink = app.ink
        app.box(2, h - 4, 'PROJECTS', '↑↓ Move   Enter Open')
        count = self.pending + self.waiting + (not self.rollout)
        groups = {
            0: f'Acme   acme-dev   4 projects   {count} need you',
            4: 'North   north-dev   1 project',
            5: 'Acme   acme-new   ' + ('1 project' if self.catalog else '0 projects'),
        }
        y = 2
        for n, (repo, status, task) in enumerate(self.rows()):
            if n in groups:
                y += 2
                app.put(y, 2, groups[n], ink.accent | B, app.width - 3)
            y += 1
            active = n == self.selected
            style = ink.choice if active else ink.panel
            app.put(y, 1, ('▸ ' if active else '  ').ljust(app.width - 2), style)
            app.put(y, 3, repo, style | B)
            app.put(y, 14, status, style if active else app.status_ink(status))
            if app.width >= 60:
                app.put(y, 35, task, style, app.width - 38)
            if not n and self.goal:
                y += 1
                app.put(y, 4, 'Codex c129  ·  ' + ('Waiting for answer' if self.waiting else 'Working'), ink.warning)
        app.put(h - 2, 0, '↑↓ Select   Enter Open   p Watch demo', ink.key)
        app.put(h - 1, 0, '0 Reset   ? Help   q Quit', ink.key)

    def content(self):
        """Return the exact target, details and actions for this screen."""
        if self.selected == 1:
            return (
                'Acme/web · acme-dev',
                [
                    'Planner   Claude 2cdd   main',
                    'To Claude 2cdd',
                    'Choose a rollout date.',
                    'Answer received. Working.' if self.rollout else 'First reply answers this question.',
                ],
                '' if self.rollout else 'r Reply',
            )
        if self.selected == 2:
            return (
                'Acme/reports · acme-dev',
                [
                    'Planner   Claude 36af   Idle',
                    'Seshat    Codex 326a    Working',
                    'Watch     3 of 5 tasks complete',
                    'One task in review. Check the CSV tests.',
                ],
                '',
            )
        if self.selected == 3:
            return 'Acme/docs · acme-dev', ['Preview   Terminal open', 'No agent'], ''
        if self.selected == 4:
            return 'North/payments · north-dev', ['Planner   Codex 5b02   Idle', 'No assignment'], ''
        if self.selected == 5:
            title = 'Acme · acme-new'
            if self.catalog:
                return (
                    title,
                    [
                        'Work     Your shell',
                        'Planner  Codex d712   read-only',
                        'Seshat   Reserved',
                        'Watch    Waiting for tasks',
                        '~/code/catalog  ·  main',
                        'Goal received once',
                        self.catalog,
                    ],
                    '',
                )
            lines = [
                'Start work   ·   No open projects',
                'Found ~/code/catalog  ·  main',
                'To Codex  ·  Acme account',
                'Open a read-only plan.',
            ]
            return title, [*lines, self.draft], 'y Start plan   n Cancel' if self.draft else 'g Start work'
        title = 'Acme/payments #42 · acme-dev'
        if self.draft or self.show_work:
            lines = ['Seshat   Codex c129   fix/retry', 'To Codex c129  ·  Acme account']
            if self.draft:
                return title, [*lines, 'Give work', self.draft], 'y Send   n Cancel'
            lines += ['Goal received', self.goal]
            if self.waiting:
                return (
                    title,
                    [*lines, 'Reuse the payments table?', 'First reply answers this question.'],
                    'r Reply  v View feedback',
                )
            return (
                title,
                [*lines, 'Answer received by Codex c129.', 'Working  ·  Checking retry limits'],
                'v View feedback',
            )
        lines = [
            'Planner   Claude 8a71   fix/retry',
            'Seshat    Codex c129    ' + ('Waiting' if self.waiting else 'Working' if self.goal else 'Idle'),
            'Watch     3 of 5 tasks complete',
            'To Claude 8a71',
            f'{self.stage}  ·  v{self.revision}',
        ]
        keys = ''
        if self.stage == 'Proposed feedback':
            keys = 'y Yes  n No  e Suggest changes'
        elif self.stage == 'Approve post':
            lines.append('Post to github.com/Acme/payments #42')
            keys = 'a Approve post  n Cancel'
        elif self.stage == 'Feedback posted':
            keys = 'f Follow up'
        if self.stage in ('Feedback posted', 'Follow-up received'):
            lines.append('GitHub review receipt 301')
        else:
            lines.append('Nothing posted yet.')
        lines.append(self.feedback)
        if self.goal:
            keys += '  v Work'
        elif self.stage != 'Approve post':
            keys += '  g Give work'
        return title, lines, keys

    def save(self, text):
        if self.composing == 'Suggest changes':
            self.feedback += '\n' + text
            self.revision += 1
        elif self.composing == 'Follow up':
            self.stage = 'Follow-up received'
        elif self.composing == 'Reply':
            if self.selected == 1:
                self.rollout = True
            else:
                self.answer = True
        else:
            self.draft = text
        self.composing = ''

    def key(self, app, k):
        if k == '?' or (k == '\x1b' and app.help):
            app.help = not app.help
        elif k in (c.KEY_UP, c.KEY_DOWN, 'j', 'k'):
            step = 1 if k in (c.KEY_DOWN, 'j') else -1
            if app.focus or app.help:
                app.scroll = max(0, min(app.limit, app.scroll + step))
            else:
                self.selected = (self.selected + step) % len(self.rows())
            return
        elif app.help:
            return
        elif k == '\x1b' and app.slack:
            app.slack = False
        elif k == '\x1b' and app.focus:
            app.focus = False
            self.draft = ''
        elif not app.focus:
            if k in ENTER:
                app.focus = True
            elif k in (c.KEY_HOME, c.KEY_END):
                self.selected = 0 if k == c.KEY_HOME else len(self.rows()) - 1
            elif k in ('p', '\x1b', '1', '2', '3', c.KEY_RIGHT, c.KEY_LEFT):
                app.projects = None
                app.switch({'1': 0, '2': 1, '3': 2, c.KEY_RIGHT: 2, c.KEY_LEFT: 0}.get(k, 0))
        elif k == 's':
            app.slack = not app.slack
        elif app.scroll < app.limit:
            return
        elif self.draft:
            if k == 'y':
                if self.selected == 5:
                    self.catalog = self.draft
                else:
                    self.goal = self.draft
                    self.show_work = True
            if k in ('n', 'y'):
                self.draft = ''
        elif not self.selected and self.goal and k == 'v':
            self.show_work = not self.show_work
        elif k == 'r' and (
            (self.selected == 1 and not self.rollout) or (not self.selected and self.show_work and self.waiting)
        ):
            self.composing = 'Reply'
        elif self.selected == 5 and not self.catalog and k == 'g':
            self.composing = 'Start work'
        elif not self.selected and not self.show_work:
            if k == 'g' and not self.goal and self.stage != 'Approve post':
                self.composing = 'Give work'
            elif self.stage == 'Proposed feedback' and k == 'e':
                self.composing = 'Suggest changes'
            elif self.stage == 'Proposed feedback' and k == 'y':
                self.stage = 'Approve post'
            elif self.pending and k == 'n':
                self.stage = 'Rejected'
            elif self.stage == 'Approve post' and k == 'a':
                self.stage = 'Feedback posted'
            elif self.stage == 'Feedback posted' and k == 'f':
                self.composing = 'Follow up'
        if self.composing:
            app.edit = ''
            app.cursor = 0
        app.scroll = 0


class Console:
    def __init__(self, screen):
        self.screen = screen
        self.ink = colors() if c.has_colors() and 'NO_COLOR' not in os.environ else QueueColors()
        self.tints = destination_colors()
        self.icons = True
        self.reset()

    def reset(self):
        self.projects = None
        self.roster_demo = Projects()
        self.items = examples()
        self.messages = {(n, 0): item for n, item in enumerate(self.items)}
        by_agent = {
            a.name: (host, n, a) for host, item in enumerate(self.items) for n, a in enumerate(sessions(item)) if n
        }
        for name, task in FOLLOW_UPS.items():
            host, n, agent = by_agent[name]
            self.messages[host, n] = replace(
                self.items[host],
                agent=name,
                summary=agent.job,
                reason=f'Follow-up for {self.items[host].repo_id} {self.items[host].pr} on {self.items[host].branch}.',
                task=task,
                slack_reply=False,
            )
        self.compact = False
        self.page = self.index = self.scroll = self.limit = 0
        self.focus = self.slack = self.help = self.small = False
        self.edit = None
        self.ask = False
        self.cursor = 0
        self.action = None
        self.session_index = 0
        self.starts = [0, 0, 0]
        self.capacity = 1

    @property
    def item(self):
        if self.page == 0:
            return self.messages[self.index, self.session_index]
        return self.items[self.index]

    def roster(self, host):
        agents = sessions(self.items[host])
        for n, agent in enumerate(agents):
            proposal = self.messages.get((host, n))
            if n and proposal and proposal.state == 'Working':
                agents[n] = Session(agent.name, 'Working', proposal.task)
        return agents

    def put(self, y, x, text, style, width=None):
        space = self.width - x if width is None else width
        self.screen.addstr(y, self.left + x, clip(text, space), style)

    def box(self, y, h, label, right=''):
        ink = self.ink
        w = self.width
        self.put(y, 0, '╭' + '─' * (w - 2) + '╮', ink.frame)
        self.put(y, 2, f' {label} ', ink.accent | B)
        if right and len(label) + len(right) + 10 <= w:
            self.put(y, w - len(right) - 4, f' {right} ', ink.option)
        for n in range(y + 1, y + h - 1):
            self.put(n, 0, '│' + ' ' * (w - 2) + '│', ink.frame)
            self.put(n, 1, ' ' * (w - 2), ink.panel)
        self.put(y + h - 1, 0, '╰' + '─' * (w - 2) + '╯', ink.frame)

    def header(self):
        ink = self.ink
        w = self.width
        if self.slack and not self.help:
            self.put(0, 0, 'PHONE PREVIEW', ink.key | B)
            self.put(0, w - 18, 'DEMO  ·  FAKE DATA', ink.key | B)
            self.put(1, 0, 'Personal Slack   /   #brain-dongle'.center(w), self.tints['Slack'])
            return
        self.put(0, 0, '◢  BRAIN DONGLE', ink.key | B)
        if w >= 68 and not self.projects:
            count = sum(i.state == 'Review' for i in self.messages.values())
            summary = f'{count} to review   ·   1 offline'
            if self.page == 1:
                live = self.live_agents()
                summary = f'{len(live)} live agents'
            if self.page == 2:
                online = sum(i.state != 'Offline' for i in self.items)
                summary = f'{online} online   ·   {len(self.items) - online} offline'
            self.put(0, 19, summary, ink.base)
        badge = 'DEMO  ·  FAKE DATA'
        self.put(0, w - len(badge), badge, ink.key | B)
        gap = (w - len(TABS) + 1) // len(TABS)
        for i, name in enumerate(TABS):
            style = ink.selected | B if i == self.page else ink.base
            self.put(1, i * (gap + 1), f'{i + 1} {name}'.center(gap), style)

    def badge(self, name):
        return (ICONS[name] + '  ' if self.icons else '') + name

    def window(self, total, selected, capacity):
        self.capacity = capacity
        start = min(self.starts[self.page], max(0, total - capacity))
        if selected is not None:
            start = max(selected - capacity + 1, min(selected, start))
        self.starts[self.page] = start
        return start, min(total, start + capacity)

    def inbox(self, h):
        ink, w = self.ink, self.width
        entries = list(self.messages.items())
        pos = list(self.messages).index((self.index, self.session_index))
        stride = 1 if self.compact else 3
        start, end = self.window(len(entries), pos, (h - 6) // stride)
        self.box(2, h - 4, 'INBOX', f'{start + 1}-{end} of {len(entries)}')
        for n, (_, item) in enumerate(entries[start:end]):
            y = 3 + n * stride
            selected = start + n == pos
            style = ink.choice if selected else ink.panel
            self.put(y, 1, ('▸ ' if selected else '  ').ljust(w - 2), style)
            company = item.repo_id if w >= 64 else item.company
            self.put(y, 3, company, style | B)
            x = 20 if w >= 64 else 10
            to = w - 23 if w >= 58 else w - 17
            subject = (f'v{item.revision}  ' if item.revision > 1 else '') + item.summary
            self.put(y, x, subject, style | B, to - x - 1)
            if item.service:
                label = 'To ' + self.badge(item.service) if w >= 58 else item.service
                self.put(y, to, label, self.tints[item.service])
            self.put(y, w - 2 - len(item.state), item.state, self.status_ink(item.state) | B)
            if not self.compact:
                self.put(y + 1, 1, ' ' * (w - 2), style)
                ref = (item.pr + '  ·  ') if w >= 64 else ''
                self.put(y + 1, 3, ref + (item.task or item.reason), style if selected else ink.option, w - 5)
                if n + start + 1 < end:
                    self.put(y + 2, 2, '─' * (w - 4), ink.frame)
        toggle = 'c Expanded' if self.compact else 'c Compact'
        self.put(h - 2, 0, '↑↓ Move   Enter Open   ' + toggle, ink.key | B)
        self.put(h - 2, w - 8, '[ ] Page', ink.key)
        self.put(h - 1, 0, 'p Projects   s Phone preview', ink.key)
        if w >= 61:
            self.put(h - 1, 30, 'i Icons  0 Reset', ink.key)
        self.put(h - 1, w - 14, '? Help  q Quit', ink.key | B)

    def status_ink(self, state):
        if state in ('Failed', 'Unknown', 'Offline'):
            return self.ink.flag
        if state in ('Review', 'Waiting', 'Later'):
            return self.ink.warning
        if state in ('Idle', '—'):
            return self.ink.option
        return self.ink.accent

    def live_agents(self):
        rows = [
            (host, n, agent)
            for host, item in enumerate(self.items)
            if item.state != 'Offline'
            for n, agent in enumerate(self.roster(host))
        ]

        return sorted(rows, key=lambda row: STATES.index(row[2].state))

    def choices(self):
        if self.page == 0:
            return list(self.messages)
        if self.page == 1:
            return [(host, n) for host, n, _ in self.live_agents()]
        return [(n, 0) for n in range(len(self.items))]

    def move_selection(self, step):
        choices = self.choices()
        current = (self.index, 0 if self.page == 2 else self.session_index)
        pos = choices.index(current) if current in choices else (-1 if step > 0 else 0)
        self.index, self.session_index = choices[(pos + step) % len(choices)]

    def switch(self, page):
        self.page = page
        self.focus = self.slack = False
        self.scroll = 0

    def live_counts(self, y):
        live = self.live_agents()
        x = 1
        for state in STATES:
            count = sum(agent.state == state for _, _, agent in live)
            text = f'{count} {state.lower()}'
            self.put(y, x, text, self.status_ink(state) | B)
            x += len(text) + 3

    def agent_list(self, y, h):
        # Reserve one line for the selected checkout and one for the key guide.
        live = self.live_agents()
        pos = next(
            (n for n, (host, index, _) in enumerate(live) if (host, index) == (self.index, self.session_index)), None
        )
        start, end = self.window(len(live), pos, h - y - 5)
        hint = f'↑↓ {pos + 1}/{len(live)}' if pos is not None else '↑↓ Select'
        self.box(y, h - y - 2, 'AGENTS', hint)
        w = self.width
        # Keep a task on every line. The selected checkout stays visible below.
        show_box = w >= 55
        show_repo = w >= 71
        show_icons = w >= 62
        agent_width = 16 if show_icons else 12
        box_width = 11 if show_box else 0
        repo_width = 16 if show_repo else 0
        x = 3 + agent_width
        task = x + 9 + box_width + repo_width
        ink = self.ink
        self.put(y + 1, 3, 'Agent', ink.option | B)
        self.put(y + 1, x, 'State', ink.option | B)
        if show_box:
            self.put(y + 1, x + 9, 'Box', ink.option | B)
        if show_repo:
            self.put(y + 1, x + 9 + box_width, 'Repository', ink.option | B)
        self.put(y + 1, task, 'Task', ink.option | B)
        for n, (host, _, agent) in enumerate(live[start:end]):
            item = self.items[host]
            row = y + n + 2
            selected = start + n == pos
            style = ink.choice if selected else ink.panel
            self.put(row, 1, ('▸ ' if selected else '  ').ljust(w - 2), style)
            tool, number = agent.name.split()
            label = self.badge(tool) + ' ' + number if show_icons else agent.name
            self.put(row, 3, label, self.tints[tool])
            self.put(row, x, agent.state, self.status_ink(agent.state) | B)
            if show_box:
                self.put(row, x + 9, item.host, style, box_width - 1)
            if show_repo:
                self.put(row, x + 9 + box_width, item.repo_id, style, repo_width - 1)
            self.put(row, task, agent.job, style, w - task - 2)
        i = self.item
        line = f'{i.host}  {i.repo_id}  {i.pr}  {i.branch}'
        if pos is None:
            line = f'{i.host} is offline. Select a live agent.'
        self.put(h - 2, 0, line, ink.key | B)

    def box_list(self, y, h):
        w = self.width
        fields = [('Box', 11), ('Company', 9), ('Agents', 8), ('State', 9)]
        if w >= 60:
            fields[3:3] = [('Working', 9), ('Waiting', 8)]
        if w >= 76:
            fields.append(('Last seen', 10))
        start, end = self.window(len(self.items), self.index, max(4, (h - 10) // 3))
        rows = []
        for n, item in enumerate(self.items[start:end], start):
            roster = self.roster(n)
            offline = item.state == 'Offline'
            values = [item.host, item.company, '—' if offline else str(len(roster))]
            if w >= 60:
                values.extend(
                    '—' if offline else str(sum(a.state == state for a in roster)) for state in ('Working', 'Waiting')
                )
            values.append('Offline' if offline else 'Online')
            if w >= 76:
                values.append('24m ago' if offline else 'Now')
            rows.append((n == self.index, values))
        self.box(y, len(rows) + 3, 'BOXES', f'↑↓ {self.index + 1}/{len(self.items)}   f Focus')
        extra, rem = divmod(w - 4 - sum(span for _, span in fields), len(fields))
        rows.insert(0, (False, [title for title, _ in fields]))
        for n, (selected, values) in enumerate(rows):
            style = self.ink.choice if selected else self.ink.panel
            row = y + n + 1
            self.put(row, 1, ('▸ ' if selected else '  ').ljust(w - 2), style)
            x = 3
            for col, ((_, size), value) in enumerate(zip(fields, values, strict=True)):
                span = size + extra + int(col < rem)
                tint = style
                if n == 0:
                    tint = self.ink.option | B
                elif value in ('Online', 'Offline'):
                    tint = self.status_ink(value) | B
                self.put(row, x, value, tint, span - 1)
                x += span
        return y + len(rows) + 2

    def agent_detail(self, y, h):
        i = self.item
        ink = self.ink
        if i.state == 'Offline':
            self.box(y, h, i.host, 'Offline')
            self.put(y + 1, 3, 'This box is offline.', ink.flag)
            self.put(y + 2, 3, '↑↓ Select a live agent or 3 for Boxes.', ink.panel)
            return
        a = self.roster(self.index)[self.session_index]
        self.box(y, h, a.name + '   /   ' + i.host, a.state)
        self.put(y + 1, 3, f'{i.repo_id}  ·  {i.pr}  ·  {i.branch}', ink.accent | B, self.width - 6)
        self.put(y + 2, 3, f'Checks {i.checks.lower()}  ·  ~/work/{i.repo}', self.status_ink(i.checks), self.width - 6)
        self.put(y + 3, 0, '├' + '─' * (self.width - 2) + '┤', ink.frame)
        self.put(y + 3, 2, ' Current task ' if a.state == 'Working' else ' Latest activity ', ink.accent | B)
        lines = list(wrapped(a.job, self.width - 6))
        for n, line in enumerate(lines[: h - 5]):
            self.put(y + 4 + n, 3, line.text, ink.panel)
        if h > len(lines) + 6:
            self.put(
                y + 5 + len(lines),
                3,
                'Account   ' + i.company.lower() + '-ryan  ·  ' + ('SSH' if i.company == 'North' else 'Herdr + SSH'),
                ink.option,
                self.width - 6,
            )

    def box_detail(self, y, h):
        ink = self.ink
        i = self.item
        roster = self.roster(self.index)
        offline = i.state == 'Offline'
        working = sum(agent.state == 'Working' for agent in roster)
        waiting = sum(agent.state == 'Waiting' for agent in roster)
        title = f'{i.host}   /   {i.company}'
        summary = (
            'Last seen 24m ago  ·  Activity unknown'
            if offline
            else (f'{len(roster)} agent{"s" if len(roster) != 1 else ""}  ·  {working} working  ·  {waiting} waiting')
        )
        self.box(y, h, title, 'Offline' if offline else 'Online')
        self.put(y + 1, 3, summary, ink.flag if offline else ink.accent | B, self.width - 6)
        transport = 'SSH only' if i.company == 'North' else 'SSH + Herdr'
        self.put(y + 2, 3, transport + '  ·  ' + i.repo_id, ink.panel, self.width - 6)
        capacity = h - 5
        start = max(0, min(self.session_index - capacity // 2, len(roster) - capacity))
        label = 'Last known agents' if offline else 'Agents'
        if len(roster) > capacity:
            label += f'   {start + 1}-{start + capacity} of {len(roster)}   Enter All'
        self.put(y + 3, 0, '├' + '─' * (self.width - 2) + '┤', ink.frame)
        self.put(y + 3, 2, ' ' + label + ' ', ink.accent | B)
        for n, agent in enumerate(roster[start : start + capacity]):
            row = y + 4 + n
            tool, number = agent.name.split()
            name = self.badge(tool) + ' ' + number if self.width >= 64 else agent.name
            left = 22 if self.width >= 64 else 16
            if start + n == self.session_index and not offline:
                self.put(row, 1, '▸', ink.accent)
            self.put(row, 3, name, self.tints[tool])
            self.put(row, left, agent.state, self.status_ink(agent.state) | B)
            self.put(row, left + 10, agent.job, ink.panel, self.width - left - 12)
        if len(roster) + 7 < h:
            self.put(y + 5 + len(roster), 3, 'Checkout   ' + i.target(), ink.option, self.width - 6)

    def overview(self, y, h):
        if self.page == 1:
            self.live_counts(2)
            if self.width >= 49:
                self.put(2, self.width - 10, 'p Projects', self.ink.key)
            if self.focus:
                self.agent_detail(3, h - 4)
            else:
                self.agent_list(3, h)
        else:
            if not self.focus:
                y = self.box_list(y, h)
            self.box_detail(y, h - 1 - y)
        if self.focus:
            keys = '←→ Tabs  ↑↓ Move  Esc Back'
        else:
            keys = '↑↓ Move  Enter Open  [ ] Page'
            if self.width >= 54:
                keys = '←→ Tabs  ' + keys
        self.put(h - 1, 0, keys, self.ink.key)
        self.put(h - 1, self.width - 14, '? Help  q Quit', self.ink.key | B)

    def recipient(self):
        item = self.item
        badge = self.badge(item.service)
        suffix = '  /  North  #release' if item.service == 'Slack' else '  ' + item.agent.split()[-1]
        return f'To {badge}{suffix}  ·  v{item.revision}', self.tints[item.service]

    def phone_thread(self):
        i, ink = self.item, self.ink
        lines = [('Brain Dongle   ·   10:42', ink.accent | B)]
        if self.restricted:
            alert = 'A decision needs your attention.' if i.state in ('Review', 'Later') else 'Decision closed.'
            lines.extend(
                [
                    (alert, ink.panel),
                    ('', ink.panel),
                    ('Why no details?', ink.warning | B),
                    (
                        'This company allows alerts only in personal Slack. Open the console to see the request.',
                        ink.option,
                    ),
                ]
            )
        elif i.state == 'Offline':
            lines.extend([(f'{i.company}  /  {i.host} is offline.', ink.panel), (i.reason, ink.option)])
        else:
            lines.extend(
                [
                    (f'{i.company}  ·  {i.repo} {i.pr}  ·  {i.summary}', ink.panel | B),
                    (
                        'Review this proposed instruction.' if i.state == 'Review' else 'Here is the last proposal.',
                        ink.panel,
                    ),
                    ('', ink.panel),
                    self.recipient(),
                    (i.target(), ink.accent),
                    (i.task, ink.panel),
                    ('', ink.panel),
                    (
                        'Edits also appear in the console.' if i.state == 'Review' else f'Console status  ·  {i.state}',
                        ink.option,
                    ),
                ]
            )
        return 'Thread  /  Nothing sends', lines

    def body(self, room):
        i = self.item
        ink = self.ink
        reply = i.slack_reply
        if self.projects:
            if self.help:
                return 'PROJECT HELP', [
                    ('↑↓ Select a project. Enter opens it.', ink.accent),
                    ('Payments · Give work to Codex, then press s and r to reply from personal Slack.', ink.panel),
                    ('e Suggest changes to Claude. Yes accepts a proposal. Only a posts the exact review.', ink.panel),
                    ('Start work · Select acme-new to plan a catalog update in a new workspace.', ink.panel),
                    ('Esc returns. Press p from Projects to leave these examples. Nothing sends.', ink.panel),
                ]
            title, contents, self.project_keys = self.projects.content()
            lines = [(line, ink.panel) for line in contents]
            if self.projects.composing == 'Give work':
                lines = [('To Codex c129  ·  Acme account', ink.panel), ('~/code/payments  ·  fix/retry', ink.panel)]
            for n, (line, _) in enumerate(lines[:4]):
                if line.startswith(('To Claude ', 'To Codex ')):
                    lines[n] = (line, self.tints[line.split()[1]])
            if self.edit is not None:
                lines.extend([(self.projects.composing, ink.accent), ('', ink.panel)])
            return title, lines
        if self.help and self.page:
            return 'AGENTS AND BOXES', [
                ('p   Projects   ·   Give work or start a plan', ink.accent | B),
                ('2   Agents   ·   Waiting first', ink.accent | B),
                ('[ Previous page    ] Next page. Home and End jump to the first and last agent.', ink.panel),
                ('One row per live session. Select it to see its repo, PR, branch and current task.', ink.panel),
                ('3   Boxes', ink.accent | B),
                (
                    'See the same sessions by machine. Offline boxes show their last known sessions separately.',
                    ink.panel,
                ),
                ('↑↓   Select    Enter   Focus', ink.accent | B),
                ('Switch tabs to follow a machine. Use 1 Inbox to review decisions.', ink.panel),
            ]
        if self.help:
            return 'KEY GUIDE', [
                ('p   Projects   ·   Give work or start a plan', ink.accent | B),
                ('←→ or 1-3   Switch tabs', ink.accent | B),
                ('Keep the same company selected across views. Use ↑↓ to change rows.', ink.panel),
                ('c   Compact or expanded inbox', ink.accent | B),
                ('[ Previous page    ] Next page. Enter opens a request. Esc returns to the same row.', ink.panel),
                ('Tab   Select an action', ink.accent | B),
                ('Use ←→ to choose. Press Enter to apply it or Esc to return to the request.', ink.panel),
                ('e   Edit the draft', ink.accent | B),
                ('Arrows move within the draft. Home and End jump to either end. Enter saves. Esc cancels.', ink.panel),
                ('Enter or f   Focus the selection', ink.accent | B),
                ('Use ↑↓ to scroll the full request. Esc returns to the list.', ink.panel),
                ('s   Phone preview of personal Slack', ink.accent | B),
                (
                    'Preview the selected decision. Nothing sends. Use e to edit the shared draft. Esc returns to the console.',
                    ink.panel,
                ),
                ('i   Toggle icons    a   Ask an agent', ink.accent | B),
                ('To shows who receives the draft. Amber is Claude, blue is Codex and purple is Slack.', ink.panel),
                ('y   Approve the displayed revision', ink.accent | B),
                ('The demo simulates one action. A company reply shows its exact destination first.', ink.panel),
                ('d   Deny    l   Later    r   Review again', ink.accent | B),
                ('Deny closes the request. Later holds it. Use r to review a held request.', ink.panel),
                ('0   Reset examples    q   Quit', ink.accent | B),
                ('This demo never connects to other machines or services.', ink.panel),
            ]
        if self.slack and self.edit is None:
            return self.phone_thread()
        title = f'{i.company}  /  {i.repo} {i.pr}'
        if self.edit is not None:
            title = 'Ask ' + i.agent if self.ask else 'Revise proposal'
        target = f'{i.company}  ·  {i.agent}' if self.slack else i.agent
        subtitle = i.summary
        if i.state == 'Offline':
            subtitle = 'Last known session  ·  Offline'
        lines = [(i.target(), ink.accent), (f'{target}  ·  {subtitle}', ink.panel | B)]
        if self.focus or self.slack or i.state == 'Offline' or (room >= 9 and self.width >= 70):
            lines.append((i.reason, ink.option))
        if i.state == 'Offline':
            return title, lines
        lines.append(self.recipient())
        if reply:
            lines.append(('From north-ryan  ·  Reply to thread 17', ink.option))
        lines.append((i.task if self.edit is None else '', ink.panel))
        if room >= 15 and not self.slack and self.edit is None and not self.session_index:
            activity = {
                'Acme': (
                    '10:32   Claude finished the first change',
                    '10:39   CI failed on upgrade',
                    '10:42   Watch proposed a follow-up',
                ),
                'North': (
                    '10:32   Taylor asked for an update',
                    '10:39   All checks passed',
                    '10:42   Codex drafted a reply',
                ),
                'Vale': (
                    '10:28   Codex finished the import fix',
                    '10:36   Checks passed',
                    '10:42   Reviewer requested a test',
                ),
            }.get(i.company, (i.summary,))
            lines.extend(
                [('', ink.panel), ('RECENT ACTIVITY', ink.accent | B), *((event, ink.option) for event in activity)]
            )
        return title, lines

    def editor_rows(self):
        assert self.edit is not None
        # Reserve one cell for the cursor after the last character.
        rows = list(wrapped(self.edit + ' ', self.width - 6))
        n = max(n for n, row in enumerate(rows) if row.offset <= self.cursor)
        return rows, n, self.cursor - rows[n].offset

    def edit_key(self, k):
        assert self.edit is not None
        text = self.edit
        n = self.cursor
        if k == '\x1b' or (k in ENTER and text.strip()):
            if self.projects:
                if k in ENTER:
                    self.projects.save(text.strip())
                self.projects.composing = ''
            elif k in ENTER and self.item.task != text.strip():
                self.item.task = text.strip()
                self.item.revision += 1
            self.edit = None
            self.ask = False
            self.scroll = 0
        elif k in (c.KEY_LEFT, c.KEY_RIGHT):
            self.cursor = max(0, min(len(text), n + (1 if k == c.KEY_RIGHT else -1)))
        elif k in (c.KEY_UP, c.KEY_DOWN):
            rows, line, col = self.editor_rows()
            target = line + (1 if k == c.KEY_DOWN else -1)
            if 0 <= target < len(rows):
                x = cells(rows[line].text[:col])
                row = rows[target]
                pos = 0
                while pos + 1 < len(row.text) and cells(row.text[: pos + 1]) <= x:
                    pos += 1
                self.cursor = row.offset + pos
        elif k in (c.KEY_HOME, c.KEY_END):
            self.cursor = 0 if k == c.KEY_HOME else len(text)
        elif k in (c.KEY_BACKSPACE, '\x7f', '\b') and n:
            self.edit = text[: n - 1] + text[n:]
            self.cursor -= 1
        elif k == c.KEY_DC:
            self.edit = text[:n] + text[n + 1 :]
        elif isinstance(k, str) and k.isprintable() and cells(text + k) <= 360:
            self.edit = text[:n] + k + text[n:]
            self.cursor += 1

    def detail(self, y, h):
        ink = self.ink
        title, parts = self.body(h - 2)
        state = '' if self.help or self.slack or self.projects else self.item.state
        self.box(y, h, title, state)
        lines = [(row.text, style) for text, style in parts for row in wrapped(text, self.width - 6)]
        caret = None
        if self.edit is not None:
            rows, n, col = self.editor_rows()
            lines.pop()
            caret = (len(lines) + n, cells(rows[n].text[:col]), rows[n].text[col])
            lines.extend((row.text, ink.panel) for row in rows)
            self.scroll = max(caret[0] - (h - 3), min(self.scroll, caret[0]))
        self.limit = max(0, len(lines) - (h - 2))
        self.scroll = min(self.scroll, self.limit)
        for n, (line, style) in enumerate(lines[self.scroll : self.scroll + h - 2]):
            if line.startswith('To ') and self.item.service and style == self.tints[self.item.service]:
                self.put(y + 1 + n, 0, '├' + '─' * (self.width - 2) + '┤', style)
                self.put(y + 1 + n, 2, ' ' + line + ' ', style)
            else:
                self.put(y + 1 + n, 3, line, style)
        if caret:
            line, x, ch = caret
            self.put(y + 1 + line - self.scroll, 3 + x, ch, ink.accent | c.A_REVERSE)
        if self.limit and self.edit is None:
            hint = (
                f' ↑↓ Scroll {self.scroll + 1}/{self.limit + 1} '
                if self.focus or self.help or self.slack
                else ' Enter Full request '
            )
            self.put(y + h - 1, self.width - len(hint) - 3, hint, ink.warning)

    @property
    def restricted(self):
        return self.slack and self.index == 1

    def actions(self):
        i = self.item
        if self.help:
            return 'Help', '↑↓ Scroll    Esc Back'
        if self.edit is not None:
            return 'Edit draft', 'Enter Save draft    Esc Cancel'
        if self.restricted:
            return 'Alert only', 'Esc Review in console'
        if i.state == 'Offline':
            return 'Offline', 'Waiting for a verified session'
        if i.state == 'Review':
            if self.scroll < self.limit and (self.focus or self.slack):
                return 'Review', '↓ Scroll to review the rest'
            if self.limit and not (self.focus or self.slack):
                return 'Review', 'Enter View full request'
            return 'Next action', ''
        return i.state, {
            'Working': 'Agent received the task once.',
            'Sent': 'Reply posted once in the demo.',
            'Denied': 'Closed. Nothing sent.',
            'Later': '[r] Review again',
        }[i.state]

    def draw(self) -> None:
        h, w = self.screen.getmaxyx()
        self.screen.erase()
        self.small = h < 22 or w < 48
        if self.small:
            self.screen.addstr(0, 0, 'Resize to 48x22  ·  q Quit'[: max(0, w - 1)], B)
            self.screen.refresh()
            return
        self.width = min(w - 4, 64 if self.slack and not self.help else 116)
        self.left = (w - self.width) // 2
        ink = self.ink
        for n in range(h):
            self.screen.addstr(n, 0, ' ' * (w - 1), ink.base)
        self.header()
        y = 3 if h >= 26 else 2
        if self.projects:
            if self.focus or self.help:
                self.detail(2, h - 5)
                actions = self.project_keys if not self.help else '↑↓ Scroll'
                if self.edit is not None:
                    actions = (
                        'Enter Send   Esc Cancel'
                        if self.projects.composing in ('Suggest changes', 'Reply', 'Follow up')
                        else 'Enter Review   Esc Cancel'
                    )
                elif self.scroll < self.limit:
                    actions = '↓ Scroll to review the rest'
                self.put(h - 3, 0, actions, ink.key | B)
                if self.edit is not None:
                    self.put(h - 2, 0, f'←→ ↑↓ Cursor   {cells(self.edit)}/360 cells', ink.key)
                    self.put(h - 1, 0, 'Esc Cancel', ink.key)
                else:
                    if not self.help:
                        self.put(h - 2, 0, 's Console' if self.slack else 's Phone preview', ink.key)
                    self.put(h - 1, 0, 'Esc Back    ? Help    q Quit', ink.key)
            else:
                self.projects.list_view(self, h)
            self.screen.refresh()
            return
        if self.page and not self.help:
            self.overview(y, h)
            self.screen.refresh()
            return
        if not (self.focus or self.slack or self.help or self.edit is not None):
            self.inbox(h)
            self.screen.refresh()
            return
        self.detail(y, h - 4 - y)
        title, actions = self.actions()
        if title != 'Next action':
            self.action = None
        hint = 'Tab Actions' if title == 'Next action' else ''
        if self.action is not None:
            hint = '←→ Pick   Enter Choose'
        self.box(h - 4, 3, title, hint)
        if title == 'Next action':
            x = 1
            for n, (key, label) in enumerate(ACTIONS):
                text = f'[{key}] {label}' if self.width >= 58 else f'{key} {label}'
                end = 1 + (n + 1) * (self.width - 2) // 4
                style = ink.choice | B if n == self.action else (ink.accent, ink.panel, ink.flag, ink.warning)[n]
                self.put(h - 3, x, text.center(end - x), style)
                x = end
        else:
            self.put(h - 3, 1, actions.center(self.width - 2), ink.choice | B)
        keys = 'Esc Back  s Phone preview'
        tail = '? Help  q Quit'
        if self.item.service in ('Claude', 'Codex') and self.item.state == 'Review' and self.width >= 64:
            keys += '  a Ask'
        if self.width >= 74:
            keys += '  i Icons'
        if self.width >= 84:
            keys += '  0 Reset'
        if self.slack:
            keys = 'Esc Console  ·  s Back'
        if self.action is not None:
            keys = '←→ Pick  Enter Choose  Esc Back'
            if self.width < 50:
                tail = '? Help'
        if self.help:
            keys = 'Esc Back'
        if self.edit is not None:
            keys = f'←→ ↑↓ Cursor   ·   {cells(self.edit)}/360 cells'
            if self.width >= 60:
                keys += '   Home/End  Del'
            tail = ''
        self.put(h - 1, 0, keys, ink.key)
        if tail:
            self.put(h - 1, self.width - len(tail), tail, ink.key | B)
        self.screen.refresh()

    def key(self, k: str | int) -> bool:
        i = self.item
        if self.small:
            return k != 'q'
        if self.edit is not None:
            self.edit_key(k)
            return True
        if self.projects:
            if k == '0':
                self.reset()
            elif k != 'q':
                self.projects.key(self, k)
            return k != 'q'
        if k == 'p' and not (self.help or self.slack or self.focus):
            self.projects = self.roster_demo
            self.switch(1)
            return True
        if k == '[':
            k = c.KEY_PPAGE
        elif k == ']':
            k = c.KEY_NPAGE
        if self.action is not None:
            if k in (c.KEY_LEFT, c.KEY_RIGHT, c.KEY_UP, c.KEY_DOWN):
                step = 1 if k in (c.KEY_RIGHT, c.KEY_DOWN) else -1
                self.action = (self.action + step) % len(ACTIONS)
                return True
            if k in ENTER:
                k = ACTIONS[self.action][0]
            self.action = None
            if k in ('\t', '\x1b'):
                return True
        elif k == '\t' and self.page == 0 and (self.focus or self.slack) and self.actions()[0] == 'Next action':
            self.action = 0
            return True
        if k == 'q':
            return False
        if k == '?' or (self.help and k == '\x1b'):
            self.help = not self.help
            self.scroll = 0
        elif k in (c.KEY_UP, c.KEY_DOWN, 'j', 'k'):
            step = 1 if k in (c.KEY_DOWN, 'j') else -1
            if self.help or (self.focus and self.page == 0) or self.slack:
                self.scroll = max(0, min(self.limit, self.scroll + step))
            else:
                self.move_selection(step)
        elif self.help:
            pass
        elif k in (c.KEY_HOME, c.KEY_END, c.KEY_NPAGE, c.KEY_PPAGE) and not self.focus and not self.slack:
            choices = self.choices()
            current = (self.index, 0 if self.page == 2 else self.session_index)
            pos = choices.index(current) if current in choices else 0
            target = {
                c.KEY_HOME: 0,
                c.KEY_END: len(choices) - 1,
                c.KEY_NPAGE: pos + self.capacity,
                c.KEY_PPAGE: pos - self.capacity,
            }[k]
            target = max(0, min(target, len(choices) - 1))
            self.index, self.session_index = choices[target]
            self.starts[self.page] = target
        elif k == 'i':
            self.icons = not self.icons
        elif k == '0':
            self.reset()
        elif k in (c.KEY_LEFT, c.KEY_RIGHT) and not self.slack:
            self.switch((self.page + (1 if k == c.KEY_RIGHT else -1)) % len(TABS))
        elif k in ('1', '2', '3'):
            self.switch(int(k) - 1)
        elif self.page != 0:
            if k in (*ENTER, 'f', '\x1b'):
                self.focus = k != '\x1b' and not self.focus
        elif k == 's' or (k == '\x1b' and self.slack):
            self.slack = not self.slack
            self.scroll = 0
        elif self.restricted:
            pass
        elif not self.slack and k in (*ENTER, 'f', '\x1b'):
            self.focus = not self.focus if k != '\x1b' else False
            self.scroll = 0
        elif not (self.focus or self.slack):
            if k == 'c':
                self.compact = not self.compact
            elif k == 'a' and i.state == 'Review' and i.service in ('Claude', 'Codex'):
                self.focus = self.ask = True
                self.edit = ''
                self.cursor = 0
        elif i.state == 'Later' and k == 'r':
            i.state = 'Review'
        elif i.state == 'Review':
            if k == 'e' or (k == 'a' and i.service in ('Claude', 'Codex')):
                self.ask = k == 'a'
                self.edit = '' if self.ask else i.task
                self.cursor = len(self.edit)
            elif k == 'y' and self.scroll == self.limit:
                i.state = 'Sent' if i.slack_reply else 'Working'
            elif k in ('d', 'l'):
                i.state = 'Denied' if k == 'd' else 'Later'
        return True


# Some terminals keep sending normal cursor keys after curses enables application mode.
ESC_KEYS = {
    'A': c.KEY_UP,
    'B': c.KEY_DOWN,
    'C': c.KEY_RIGHT,
    'D': c.KEY_LEFT,
    'H': c.KEY_HOME,
    'F': c.KEY_END,
    '1~': c.KEY_HOME,
    '3~': c.KEY_DC,
    '4~': c.KEY_END,
    '5~': c.KEY_PPAGE,
    '6~': c.KEY_NPAGE,
}


def read_key(screen):
    key = screen.get_wch()
    if key != '\x1b':
        return key
    # Curses already waited for the escape sequence. Inspect only buffered input.
    screen.nodelay(True)
    try:
        prefix = screen.get_wch()
        if prefix not in ('[', 'O'):
            if isinstance(prefix, str):
                c.unget_wch(prefix)
            else:
                c.ungetch(prefix)
            return key
        suffix = ''
        for _ in range(16):
            part = screen.get_wch()
            if not isinstance(part, str):
                return part
            suffix += part
            if '@' <= part <= '~':
                return ESC_KEYS.get(suffix, c.ERR)
        return c.ERR
    except c.error:
        return key
    finally:
        screen.nodelay(False)


def main(screen) -> None:
    screen.keypad(True)
    c.set_escdelay(35)
    try:
        c.curs_set(0)
    except c.error:
        pass
    app = Console(screen)
    while True:
        app.draw()
        if not app.key(read_key(screen)):
            return


if __name__ == '__main__':
    if not sys.stdin.isatty() or not sys.stdout.isatty() or os.getenv('TERM') in (None, 'dumb'):
        sys.exit('Open the console demo in an interactive terminal.')
    try:
        c.wrapper(main)
    except KeyboardInterrupt:
        pass
