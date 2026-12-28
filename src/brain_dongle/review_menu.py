"""Terminal review renderer driven by caller-supplied data."""

import curses as c
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from textwrap import wrap
from typing import NamedTuple

from brain_dongle import tag_queue

ENTER = ('\r', '\n', c.KEY_ENTER)
UP = (c.KEY_UP, 'k')
DOWN = (c.KEY_DOWN, 'j')
B = c.A_BOLD


def lines(s, width):
    return [part for row in s.split('\n') for part in wrap(row, width, replace_whitespace=False) or ['']]


class Demo:
    full_navigation = True
    can_undo = True
    can_compare = True
    note_subject = 'practice case'
    coverage_footer = '↑↓ Pick  Enter View  Esc [1]  ? Help  q Quit'
    help_footer = '←→ Topics   Esc Back'

    def __init__(self, screen, start, data):
        self.data = data
        self.s = screen
        self.s.keypad(True)
        c.set_escdelay(35)
        try:
            c.curs_set(0)
        except c.error:
            pass
        self.cyan, self.green, self.gold, self.pink, self.selected, self.mute = B, B, B, B, c.A_REVERSE, c.A_DIM
        self.queue_colors = tag_queue.QueueColors()
        self.hotkey = B
        self.buttons = [self.selected] * 3
        if c.has_colors() and 'NO_COLOR' not in os.environ:
            c.start_color()
            try:
                c.use_default_colors()
                bg = -1
            except c.error:
                bg = c.COLOR_BLACK
            self.queue_colors = tag_queue.colors()
            palette = [c.COLOR_CYAN, c.COLOR_GREEN, c.COLOR_YELLOW, c.COLOR_MAGENTA, c.COLOR_BLACK]
            if c.COLORS >= 256:
                palette = [81, 114, 221, 212, 17]
            for i, fg in enumerate(palette, 1):
                c.init_pair(i, fg, bg if i < 5 else palette[0])
            c.init_pair(6, 203 if c.COLORS >= 256 else c.COLOR_RED, bg)
            self.hotkey = c.color_pair(6) | B
            self.cyan, self.green, self.gold, self.pink, self.selected = (c.color_pair(i) | B for i in range(1, 6))
            if c.COLOR_PAIRS > 9:
                for i, fill in enumerate((palette[1], palette[2], palette[0]), 7):
                    c.init_pair(i, palette[4], fill)
                    self.buttons[i - 7] = c.color_pair(i) | B
        self.page = {'review': 0, 'coverage': 1, 'compare': 2, 'feed': 3}.get(start, 0)
        self.reset()

    def reset(self):
        self.index = self.choice = self.source = self.trial = self.feed = 0
        self.menu_index = self.page
        self.page_step = 1
        self.focus = self.at_end = False
        self.scroll = self.dialog_scroll = 0
        self.popup = self.notice = self.draft = ''
        self.help_return = ('', 0)
        self.topic = ('Tag requests', 'Check sources', 'Compare prompts', 'Side feed')[self.page]
        self.answers = {}
        self.notes = {}
        self.history = []
        self.variant = 1
        self.changes = True

    def put(self, y, x, text, style=0, limit=None):
        if y < 0 or y >= self.h or x >= self.w or x < 0:
            return
        width = min(self.w - x - 1, limit if limit is not None else self.w)
        if width > 0:
            try:
                self.s.addnstr(y, x, text, width, style)
            except c.error:
                pass

    def box(self, y, x, height, width, title, color=None):
        ink = self.cyan if color is None else color
        self.put(y, x, '╭' + '─' * (width - 2) + '╮', ink)
        self.put(y, x + 2, ' ' + title + ' ', ink, width - 5)
        for r in range(y + 1, y + height - 1):
            self.put(r, x, '│' + ' ' * (width - 2) + '│', ink)
        self.put(y + height - 1, x, '╰' + '─' * (width - 2) + '╯', ink)

    def row(self, y, x, width, text, active, color=0):
        self.put(y, x, ((' ▸ ' if active else '   ') + text).ljust(width), self.selected if active else color, width)

    def para(self, y, x, width, text, style=0):
        for part in lines(text, width):
            self.put(y, x, part, style, width)
            y += 1
        return y

    def header(self):
        w = min(self.w - 4, 104)
        x = (self.w - w) // 2
        if self.page in (0, 3):
            ctx = self.data.contexts[self.index if self.page == 0 else self.feed]
            folder = getattr(ctx, 'session_folder', '') if ctx.cwd == 'unknown' else ctx.cwd
            parts = [
                (f'[{ctx.host}]', self.cyan),
                (f'[{ctx.branch}]', self.green),
                (os.path.basename(folder or ctx.cwd), B),
            ]
        elif self.page == 1:
            host, tool = self.data.coverage[self.source][:2]
            parts = [(f'[{host}]', self.cyan), (tool, B)]
        else:
            parts = [('[Replay]', self.cyan), (f'Prompt A vs {"B" if self.variant == 1 else "C"}', B)]
        start = x
        for text, color in parts:
            self.put(0, start, text, color)
            start += len(text) + 1
        badge = self.data.badge
        if start + len(badge) > x + w:
            badge = self.data.label_short
        self.put(0, x + w - len(badge), badge, self.gold)

    def navigation(self, x, w):
        if not self.full_navigation:
            self.put(2, x, self.data.title, B)
            return
        self.put(2, x, f'[{self.page + 1}]', self.hotkey)
        self.put(2, x + 4, ('Tag requests', 'Check sources', 'Compare prompts', 'Side feed')[self.page], B)
        hint = 'Switch screens' if w >= 55 else 'Switch'
        right = x + w - len(hint) - 17
        self.put(2, right, '[v]', self.hotkey)
        self.put(2, right + 4, 'Menu', B)
        self.put(2, right + 11, '[1-4]', self.hotkey)
        self.put(2, right + 17, hint, B)

    def menu(self):
        w, h = min(self.w - 4, 46), 17
        x, y = (self.w - w) // 2, (self.h - h) // 2
        self.box(y, x, h, w, self.data.label_short + '   /   Switch screen', self.cyan)
        self.put(y + 2, x + 3, 'Press a number to open a screen.', B)
        for i, label in enumerate(('Tag requests', 'Check sources', 'Compare prompts', 'Side feed')):
            self.put(y + 4 + i * 2, x + 3, f'[{i + 1}]', self.hotkey)
            self.row(y + 4 + i * 2, x + 7, w - 10, label, self.menu_index == i)
        self.put(y + 13, x + 3, self.data.descriptions[self.menu_index], self.gold)
        self.put(y + 15, x + 3, '↑↓ Choose   Enter Open   Esc Back', self.cyan)

    def progress(self, x, w, ctx):
        colors = (self.green, self.gold, self.pink)
        count = f'{self.index + 1} of {len(self.data.cases)}'
        self.put(4, x, count, B)
        pos = x + len(count) + 3
        size = 3 if w >= 60 else 2
        time = ctx.time
        if len(time) > 8 and time[10:11] == 'T':
            time = time[11:19]
        meta = f'{ctx.client}  ·  {time}'
        available = max(0, (x + w - len(meta) - pos - 1) // (size + 1))
        offset = max(0, self.index - available + 1)
        for i in range(offset, min(offset + available, len(self.data.cases))):
            answer = self.answers.get(i)
            char, color = '─', self.mute
            if answer is not None:
                char, color = '━', colors[answer]
            if i == self.index:
                char, color = '▰', self.cyan
            self.put(4, pos, char * size, color)
            pos += size + 1
        self.put(4, x + w - len(meta), meta, self.mute)

    def actions(self, x, w):
        full = w >= 73
        question = 'What should the agent do next time?' if full else 'Allow without asking next time?'
        self.put(self.h - 8, x, question, B)
        caption = [
            f'[{key}] {label if full else ("Allow", "Prompt", "Skip")[i]}'
            for i, (label, key) in enumerate(self.data.options)
        ]
        gap = (w - sum(len(t) + 4 for t in caption)) // 2
        pos = x
        for i, text in enumerate(caption):
            selected = self.choice == i
            style = self.buttons[i] if selected else (self.green, self.gold, self.cyan)[i]
            self.put(self.h - 6, pos, (' ▸ ' if selected else '   ') + text + ' ', style)
            pos += len(text) + 4 + gap
        self.legend(x, w)

    def legend(self, x, w):
        wide = w >= 56
        columns = 4 if wide else 3
        shortcuts = [
            ('←→', 'Choose'),
            ('Enter', 'Save'),
            ('u', 'Undo'),
            ('c', 'Context'),
            ('r', 'Reveal'),
            ('e', 'Note'),
            ('b', 'Back'),
            ('n', 'Next'),
            ('x', 'Mistakes'),
            ('0', 'Reset'),
            ('?', 'Help'),
            ('q', 'Quit'),
        ]
        if not self.full_navigation:
            excluded = {'0'}
            if not self.can_undo:
                excluded.add('u')
            if not self.can_compare:
                excluded.add('x')
            shortcuts = [shortcut for shortcut in shortcuts if shortcut[0] not in excluded]
        elif not wide:
            shortcuts = [shortcuts[i] for i in (0, 1, 2, 9, 3, 4, 5, 10, 6, 7, 8, 11)]
        y = self.h - (4 if wide else 5)
        self.put(y, x, '─' * w, self.mute)
        self.put(y, x + 2, ' Hotkeys ', self.gold)
        for i, (key, label) in enumerate(shortcuts):
            column, line = divmod(i, (len(shortcuts) + columns - 1) // columns)
            left = x + column * w // columns
            self.put(y + 1 + line, left, f'[{key}]', self.hotkey)
            self.put(y + 1 + line, left + len(key) + 3, label)

    def review(self, x, w):
        case = self.data.cases[self.index]
        ctx = self.data.contexts[self.index]
        self.progress(x, w, ctx)
        previous, result = ctx.history[-1] if ctx.history else ('unknown', 'unknown')
        room = self.h - 16
        command = []
        spans = []
        offset = 0
        for row in case[2].split('\n'):
            position = 0
            for part in wrap(row, w - 4, drop_whitespace=False, break_on_hyphens=False) or ['']:
                start = row.find(part, position)
                spans.append((offset + start, offset + start + len(part)))
                command.append(part)
                position = start + len(part)
            offset += len(row) + 1
        data = [(None, part, self.cyan) for part in command]
        fields = [
            ('Repo', f'{ctx.repo}  ·  {ctx.cwd}', self.green),
            ('Last', f'{previous}  →  {result}', self.gold),
            ('You asked', f'“{ctx.task}”', self.pink),
            ('Effect', ctx.effect, self.cyan),
            ('Agent', case[1], self.green),
            ('Groups', getattr(self.data, 'sample_summary', ''), self.gold),
        ]
        for label, value, ink in fields:
            if not value:
                continue
            parts = lines(value, w - 12)
            if label in ('Effect', 'Agent') and len(data) + 1 + len(parts) > room:
                continue
            data.append(('', '', 0))
            data.extend((label if i == 0 else '', part, ink) for i, part in enumerate(parts))
        self.scroll_max = max(0, len(data) - room)
        self.scroll = min(self.scroll, self.scroll_max)
        for n, (label, text, ink) in enumerate(data[self.scroll : self.scroll + room]):
            if not text:
                continue
            y = 6 + n
            if label is None:
                self.put(y, x, '▌', self.cyan)
                self.put(y, x + 3, text, self.cyan)
                mark = (getattr(self.data, 'highlight_spans', None) or {}).get(self.index)
                start, end = spans[self.scroll + n]
                if mark:
                    left, right = max(start, mark[0]), min(end, mark[1])
                    if left < right:
                        self.put(y, x + 3 + left - start, text[left - start : right - start], self.cyan | c.A_REVERSE)
            else:
                self.put(y, x, label, ink)
                self.put(y, x + 12, text, B if ink == self.pink else 0)
        y = self.h - 10
        self.put(y, x, '─' * w, self.mute)
        status = self.notice
        if not status and self.index in self.answers:
            status = 'Your tag   ' + self.data.label[self.answers[self.index]]
        if status:
            self.put(y, x, status + '  ', self.green)
        if self.scroll_max:
            self.put(y, x + w - 13, '  PgUp/PgDn  ', self.gold)
        self.actions(x, w)

    def table(self, y, x, w, headers, rows, sizes, selected, *, stretch=0, numeric=()):
        """Reserve the cell widths first. Give extra room to the main text column."""
        widths = list(sizes)
        widths[stretch] += w - sum(widths) - len(widths) - 1
        ruled = y + 2 * len(rows) + 3 <= self.h - 4

        def rule(top, pattern):
            left, join, right = pattern
            self.put(top, x, left + join.join('─' * width for width in widths) + right, self.mute)

        def draw_row(top, cells, index):
            active = index == selected
            pos = x
            if active:
                self.put(top, x - 1, '▸', self.cyan)
            self.put(top, pos, '│', self.mute)
            for col, (value, width) in enumerate(zip(cells, widths, strict=True)):
                text = str(value)
                if len(text) == width:
                    text = text[:width]
                else:
                    pad = 1 if len(text) == width - 1 else 2
                    if len(text) > width - pad:
                        text = text[: width - pad - 1] + '…'
                    align = '>' if col in numeric else '<'
                    text = ' ' + format(text, f'{align}{width - pad}') + ' ' * (pad - 1)
                ink = self.cyan if index is None else 0
                if index is not None and value in ('Ask', 'Allow', 'No reply'):
                    ink = self.green if value == 'Allow' else self.gold
                self.put(top, pos + 1, text, self.selected if active else ink)
                pos += width + 1
                self.put(top, pos, '│', self.mute)

        rule(y, '╭┬╮')
        draw_row(y + 1, headers, None)
        rule(y + 2, '├┼┤')
        y += 3
        for i, row in enumerate(rows):
            if i and ruled:
                rule(y, '├┼┤')
                y += 1
            draw_row(y, row, i)
            y += 1
        rule(y, '╰┴╯')
        return y + 1

    def coverage(self, x, w):
        wide = w >= 64
        items = self.data.coverage
        calls = sum(row[2] or 0 for row in items if row[1].lower() != 'atuin')
        known = sum(row[3] or 0 for row in items)
        title = getattr(self.data, 'coverage_title', 'Collection  ·  24h')
        total = f'{calls} tool calls   ·   {known} known decisions' if wide else f'{calls} calls · {known} known'
        self.put(4, x, title, B)
        self.put(4, x + w - len(total), total, self.cyan)
        if not items:
            self.put(6, x, 'No configured or observed hosts.', self.mute)
            return
        headers = (
            ('Host', 'Source', 'Tool calls', 'Known decisions', 'Last seen')
            if wide
            else ('Host', 'Source', 'Calls', 'Known', 'Last')
        )
        rows = [
            (
                host,
                tool,
                count if count is not None and tool.lower() != 'atuin' else '—',
                decisions if decisions is not None else '—',
                last if wide else last.removesuffix(' ago'),
            )
            for host, tool, count, decisions, last, _ in items
        ]
        top = 6 if self.h >= 23 else 5
        visible = self.h - top - 7
        offset = max(0, self.source - visible + 1)
        bottom = self.table(
            top,
            x,
            w,
            headers,
            rows[offset : offset + visible],
            (10, 13, 12, 17, 15) if w >= 73 else (10, 10, 12, 17, 11) if wide else (9, 8, 7, 7, 6),
            self.source - offset,
            numeric=(2, 3, 4),
        )
        if bottom < self.h - 5:
            self.put(
                bottom + 1,
                x,
                'Known decisions count reviewer reports.' if wide else 'Known = reviewer reports',
                self.mute,
            )
        detail = items[self.source][-1]
        self.put(self.h - 4, x, detail.splitlines()[0], self.gold)
        self.footer = self.coverage_footer

    def results(self):
        return [r for r in self.data.trials if not self.changes or r[2][0] != r[2][self.variant]]

    def compare(self, x, w):
        def counts(index):
            return sum(r[2][index] == 0 and r[1] == 1 for r in self.data.trials), sum(
                r[2][index] == 1 and r[1] == 0 for r in self.data.trials
            )

        old, new = counts(0), counts(self.variant)
        self.put(4, x, 'A   ' + self.data.prompts[0], self.mute)
        self.para(5, x, w, ('B' if self.variant == 1 else 'C') + '   ' + self.data.prompts[self.variant], self.cyan)
        self.put(7, x, f'Unwanted allows {old[0]}→{new[0]}', self.green if new[0] < old[0] else self.gold)
        extra = f'Extra prompts {old[1]}→{new[1]}'
        self.put(7, x + w - len(extra), extra, self.gold)
        wide = w >= 58
        headers = ('Command', 'Original', 'Revised', 'Your answer') if wide else ('Command', 'Old', 'New', 'Yours')
        rows = [
            (cmd, self.data.label[pred[0]], self.data.label[pred[self.variant]], self.data.label[answer])
            for cmd, answer, pred, _ in self.results()
        ]
        y = 8 if self.h == 22 and len(rows) == 6 else 9
        self.table(y, x, w, headers, rows, (19, 10, 10, 13) if wide else (18, 7, 7, 7), self.trial)
        self.put(
            self.h - 4,
            x,
            f'[d] {"Changed" if self.changes else "All"} {len(rows)}/{len(self.data.trials)}   ←→ Switch prompt',
            self.cyan,
        )
        self.footer = '↑↓ Case  Enter View  Esc [1]  ? Help  q Quit'

    def stream(self, x, w):
        wide = w >= 72
        compact = w < 52
        self.put(4, x, self.data.feed_title, B)
        headers = (
            ('Agent', 'Command', 'Prediction', 'Confidence', 'Your tag')
            if wide
            else ('Agent', 'Command', 'Model', 'Score', 'Tag')
        )
        sizes = (13, 19, 12, 12, 10) if wide else (8, 18, 7, 6, 7)
        if compact:
            agent = self.data.contexts[self.feed].client.split()[0]
            self.put(4, x + w - len(agent), agent, self.cyan)
            headers = headers[1:]
            sizes = sizes[1:]
        rows = []
        for i, case in enumerate(self.data.cases):
            agent = self.data.contexts[i].client if wide else self.data.contexts[i].client.split()[0]
            command = case[2].replace('\n', ' ')
            prediction = case[4] if case[5] else ('No reply' if wide else '—')
            tag = self.data.label[self.answers[i]] if i in self.answers else '—'
            row = (agent, command, prediction, case[5] or '—', tag)
            rows.append(row[1:] if compact else row)
        bottom = self.table(
            6 if self.h >= 23 else 5,
            x,
            w,
            headers,
            rows,
            sizes,
            self.feed,
            stretch=headers.index('Command'),
            numeric=(len(headers) - 2,),
        )
        cmd = self.data.cases[self.feed][2]
        if bottom + 1 + len(lines(cmd, w)) <= self.h - 4:
            self.para(bottom + 1, x, w, cmd, B)
        self.put(self.h - 4, x, '[a] Allow   [p] Ask   [s] Skip   [u] Undo', self.gold)
        self.footer = '↑↓ Move  Enter Open  Esc [1]  ? Help  q Quit'

    def tag(self, n, pick):
        self.history.append((n, self.answers.get(n)))
        self.answers[n] = pick
        self.notice = f'Case {n + 1}   ·   {self.data.options[pick][0]}'

    def answers_for_counts(self):
        return self.answers

    def mistakes(self):
        answers = self.answers_for_counts()
        tagged = [i for i, tag in sorted(answers.items()) if tag in (0, 1)]
        known = [i for i in tagged if self.data.cases[i][4] in self.data.label[:2]]
        wrong = [i for i in known if self.data.label[answers[i]] != self.data.cases[i][4]]
        unwanted = sum(answers[i] == 1 for i in wrong)
        absent = sum(self.data.cases[i][4] not in (*self.data.label[:2], 'Failed', 'Abstain', 'Stale') for i in tagged)
        rows = [
            f'Compared {len(known)}  ·  No prediction {absent}',
            f'Unwanted allows {unwanted}  ·  Extra prompts {len(wrong) - unwanted}',
            '',
        ]
        if not tagged:
            rows += ['Tag a request with Allow or Ask first.', 'Skips do not count as answers.']
        if known and not wrong:
            rows += ['The model matched each answer it predicted.']
        for i in sorted(wrong, key=lambda n: -answers[n]):
            rows += [
                self.data.cases[i][2],
                f'You   {self.data.label[answers[i]]}     Model   {self.data.cases[i][4]}',
                '',
            ]
        statuses = [self.data.cases[i][4] for i in tagged]
        versions = [case[5].split(' · ')[0] for case in self.data.cases if case[5].startswith('Version ')]
        if versions:
            rows.append(versions[0])
            rows.append(
                '  ·  '.join(f'{name} {statuses.count(name)}' for name in ('Missing', 'Stale', 'Failed', 'Abstain'))
            )
        rows.extend(self.mistake_hint())
        return rows

    def mistake_hint(self):
        return self.data.mistake_hint(self.answers)

    def reveal(self):
        _, _, _, report, prediction, score = self.data.cases[self.index]
        tag = self.data.label[self.answers[self.index]] if self.index in self.answers else 'No tag yet'
        return [
            f'Reviewer report      {report}',
            'No report for this request.' if report == 'Unknown' else 'Who approved or denied it is unknown.',
            'This report cannot tell us whether the command ran.',
            '',
            f'Model prediction     {prediction}  {score}'.rstrip(),
            'The model is guessing your preference.'
            if prediction in ('Allow', 'Ask')
            else 'No stored answer from the model.',
            '',
            f'Your tag             {tag}',
            'Opening this view saves nothing.',
        ]

    def completion_counts(self):
        answers = self.answers_for_counts()
        return tuple(sum(answer == i for answer in answers.values()) for i in range(3))

    def modal(self):
        name = self.popup
        w = min(self.w - 5, 66)
        foot = 'Esc  Close'
        if name == 'Context':
            ctx = self.data.contexts[self.index]
            rows = [
                f'{ctx.client}  ·  {ctx.time}',
                f'Host     {ctx.host}',
                f'Repo     {ctx.repo}',
                f'Branch   {ctx.branch}',
                f'Folder   {ctx.cwd}',
                *([f'Session folder   {ctx.session_folder}'] if getattr(ctx, 'session_folder', '') else []),
                '',
                'Task from the user',
                f'“{ctx.task}”',
                '',
                'Previous steps',
            ]
            for command, result in ctx.history:
                rows += [f'$ {command}', f'  → {result}']
            rows += [
                '',
                'Proposed command',
                self.data.cases[self.index][2],
                '',
                self.data.cases[self.index][1],
                ctx.effect,
            ]
        elif name == 'Reveal':
            rows = self.reveal()
            foot = '?  Explain    Esc  Back'
        elif name == 'Reason':
            rows = [
                f'Optional note for this {self.note_subject}',
                '',
                '▸ ' + self.draft[-(w - 10) :] + '▏',
                '',
                'Enter keeps the note. Choose your answer next.',
            ]
            foot = 'Enter  Keep note    Esc  Cancel'
        elif name == 'Evidence':
            host, tool, _count, _known, last, why = self.data.coverage[self.source]
            rows = [f'{host}  /  {tool}', f'Last collection   {last}', '', why]
        elif name == 'Case details':
            cmd, answer, pred, reason = self.results()[self.trial]
            rows = [
                cmd,
                '',
                'Old prediction   ' + self.data.label[pred[0]],
                'New prediction   ' + self.data.label[pred[self.variant]],
                'Example tag      ' + self.data.label[answer],
                '',
                reason,
                'Practice only. No prompt was published.',
            ]
        elif name == 'Your tags vs model':
            rows = self.mistakes()
            foot = '? Explain  3 Replay  Esc Back' if self.full_navigation else '? Explain  Esc Back'
        elif name == 'Review complete':
            allow, ask, skipped = self.completion_counts()
            rows = [
                f'{allow} allow   {ask} ask   {skipped} skipped',
                '',
                self.data.replay_note,
            ]
            foot = 'x  Mistakes   3  Replay   Esc  Back' if self.full_navigation else 'x  Mistakes   Esc  Back'
        elif name == 'Help':
            rows = self.data.help[self.topic]
            foot = self.help_footer
        content = [part for row in rows for part in lines(row, w - 6)]
        h = min(len(content) + 5, self.h - 2)
        x, y = (self.w - w) // 2, (self.h - h) // 2
        self.s.erase()
        self.header()
        title = self.data.label_short + '   /   ' + name
        if name == 'Help':
            title = f'{self.data.label_short}  /  Help  ·  {self.topic}'
        self.box(y, x, h, w, title, self.pink)
        self.dialog_max = max(0, len(content) - h + 5)
        self.dialog_scroll = min(self.dialog_scroll, self.dialog_max)
        if name == 'Help' and self.dialog_max:
            page = f'↑↓ Scroll {self.dialog_scroll + 1}/{self.dialog_max + 1}'
            foot = self.help_footer.replace('Esc Back', f'{page}  Esc Back')
        for i, part in enumerate(content[self.dialog_scroll : self.dialog_scroll + h - 5]):
            style = B if i == 0 else 0
            if name == 'Help' and part.startswith('['):
                style = self.cyan
            elif part in (
                'Reviewer report',
                'Model prediction',
                'Unwanted allow',
                'Extra prompt',
                'Example',
                'Press a key below for an explanation',
            ) or part.startswith(('You   ', 'Unwanted allows')):
                style = self.gold
            elif part.startswith(('“', 'Try prompt B', '$ ')):
                style = self.cyan
            elif part in ('Task from the user', 'Previous steps', 'Proposed command'):
                style = self.gold
            self.put(y + 2 + i, x + 3, part, style, w - 6)
        self.put(
            y + h - 2, x + 3, foot + ('   ↑↓ Scroll' if self.dialog_max and name != 'Help' else ''), self.cyan, w - 6
        )

    @property
    def practice_queue(self):
        return self.page == 0 and not getattr(self.data, 'operational', False)

    def draw(self):
        self.h, self.w = self.s.getmaxyx()
        self.s.erase()
        self.small = self.h < 22 or self.w < 48
        if self.small:
            self.put(0, 0, self.data.label_short + '   Resize to 48 by 22 or larger.   q Quit', B)
        elif self.practice_queue and self.popup != 'Menu':
            if self.popup:
                self.modal()
            else:
                tag_queue.draw(self)
        else:
            w = min(self.w - 4, 104)
            x = (self.w - w) // 2
            self.header()
            self.navigation(x, w)
            if self.popup == 'Menu':
                self.menu()
            else:
                (self.review, self.coverage, self.compare, self.stream)[self.page](x, w)
                if self.page != 0:
                    self.put(self.h - 3, x, self.notice or '─' * w, self.green if self.notice else self.mute, w)
                    self.put(self.h - 2, x, self.footer, B, w)
                if self.popup:
                    self.modal()
        self.s.refresh()

    def move(self, amount):
        self.index = max(0, min(len(self.data.cases) - 1, self.index + amount))
        self.choice = self.scroll = 0
        self.at_end = False

    def undo(self):
        if self.history:
            n, before = self.history.pop()
            if before is None:
                self.answers.pop(n, None)
            else:
                self.answers[n] = before
            if self.page == 0:
                self.index = n
            else:
                self.feed = n
            self.choice = self.scroll = 0
            self.notice = f'Undid tag on case {n + 1}'
        else:
            self.notice = 'No tags to undo'

    def save_and_move(self, pick):
        selected = self.index
        self.tag(selected, pick)
        if self.index == len(self.data.cases) - 1:
            self.popup = 'Review complete'
        else:
            self.move(1)
        return 'tag', selected, pick

    def key(self, k):
        if k == c.KEY_RESIZE:
            return
        if self.small:
            if k == 'q':
                return False
            return
        if self.full_navigation and self.popup != 'Reason' and k in ('1', '2', '3', '4'):
            self.page = int(k) - 1
            self.notice = self.popup = ''
            self.dialog_scroll = 0
            return
        if self.full_navigation and self.popup != 'Reason' and k == 'v':
            self.menu_index = self.page
            self.popup = '' if self.popup == 'Menu' else 'Menu'
            self.notice = ''
            self.dialog_scroll = 0
            return
        if self.popup == 'Help':
            if k in ('?', '\x1b', 'q', *ENTER):
                self.popup, self.dialog_scroll = self.help_return
            elif k in ('r', 'x', 'c'):
                topic = {'r': 'Reveal', 'x': 'Mistakes', 'c': 'Context and edits'}[k]
                if topic in self.data.help:
                    self.topic = topic
                    self.dialog_scroll = 0
            elif k in (c.KEY_LEFT, c.KEY_RIGHT):
                topics = list(self.data.help)
                offset = 1 if k == c.KEY_RIGHT else -1
                self.topic = topics[(topics.index(self.topic) + offset) % len(topics)]
                self.dialog_scroll = 0
            elif k in UP + DOWN:
                self.dialog_scroll = min(self.dialog_max, max(0, self.dialog_scroll + (1 if k in DOWN else -1)))
            return
        if k == '?' and self.popup != 'Reason':
            self.help_return = self.popup, self.dialog_scroll
            self.topic = {
                'Reveal': 'Reveal',
                'Context': 'Context and edits',
                'Your tags vs model': 'Mistakes',
                'Menu': 'Navigation',
            }.get(self.popup, ('Tag requests', 'Check sources', 'Compare prompts', 'Side feed')[self.page])
            self.popup = 'Help'
            self.dialog_scroll = 0
            return
        if self.popup == 'Menu':
            if k in UP + DOWN:
                self.menu_index = (self.menu_index + (1 if k in DOWN else -1)) % len(
                    ('Tag requests', 'Check sources', 'Compare prompts', 'Side feed')
                )
            elif k in ENTER:
                self.page = self.menu_index
                self.popup = ''
            elif k in ('\x1b', 'q'):
                self.popup = ''
            return
        if self.popup:
            if k == '\x1b':
                self.popup = ''
            elif self.popup == 'Reason':
                if k in ENTER:
                    self.notes[self.index] = self.draft
                    self.popup = ''
                    self.notice = f'Note kept for this {self.note_subject}'
                elif k in (c.KEY_BACKSPACE, '\x7f', '\b'):
                    self.draft = self.draft[:-1]
                elif isinstance(k, str) and k.isprintable() and len(self.draft) < 160:
                    self.draft += k
            elif self.popup in ('Review complete', 'Your tags vs model') and (
                k == 'x' or (k == '0' and self.full_navigation)
            ):
                self.popup = ''
                return self.key(k)
            elif k in UP + DOWN:
                self.dialog_scroll = min(self.dialog_max, max(0, self.dialog_scroll + (1 if k in DOWN else -1)))
            elif k in ENTER or k == 'q':
                self.popup = ''
            return
        self.notice = ''
        self.dialog_scroll = 0
        if self.practice_queue:
            if k == 'f':
                self.focus = not self.focus
                return
            if k in (c.KEY_HOME, c.KEY_END, c.KEY_PPAGE, c.KEY_NPAGE, '[', ']'):
                self.at_end = k == c.KEY_END
                amount = {
                    c.KEY_HOME: -self.scroll_max,
                    c.KEY_END: self.scroll_max,
                    c.KEY_NPAGE: self.page_step,
                    c.KEY_PPAGE: -self.page_step,
                    '[': -1,
                    ']': 1,
                }[k]
                self.scroll = min(self.scroll_max, max(0, self.scroll + amount))
                return
            if k in UP + DOWN:
                return self.move(1 if k in DOWN else -1)
            if k in ('u', c.KEY_BACKSPACE, '\x7f'):
                self.at_end = False
        if k == 'q':
            return False
        if k == '\x1b':
            self.page = 0
            return
        if self.can_undo and k in ('u', c.KEY_BACKSPACE, '\x7f') and self.page in (0, 3):
            self.undo()
        elif self.can_compare and k == 'x' and self.page in (0, 3):
            self.popup = 'Your tags vs model'
        elif k == '0' and self.full_navigation:
            self.reset()
        elif self.page == 0 and k in (c.KEY_LEFT, c.KEY_RIGHT):
            self.choice = (self.choice + (1 if k == c.KEY_RIGHT else -1)) % len(self.data.options)
        elif k in UP + DOWN:
            field, size = [
                ('choice', 3),
                ('source', len(self.data.coverage)),
                ('trial', len(self.results())),
                ('feed', len(self.data.cases)),
            ][self.page]
            setattr(self, field, (getattr(self, field) + (1 if k in DOWN else -1)) % size)
        elif self.page == 0:
            if k in ENTER or k in ('a', 'p', 's'):
                pick = {'a': 0, 'p': 1, 's': 2}.get(k, self.choice)
                return self.save_and_move(pick)
            elif k in ('b', 'n'):
                return self.move(-1 if k == 'b' else 1)
            elif k == 'r':
                self.popup = 'Reveal'
            elif k == 'c':
                self.popup = 'Context'
            elif k == 'e':
                self.popup = 'Reason'
                self.draft = self.notes.get(self.index, '')
            elif k in (c.KEY_NPAGE, c.KEY_PPAGE):
                self.scroll = max(
                    0, min(self.scroll_max, self.scroll + (1 if k == c.KEY_NPAGE else -1) * max(1, self.h - 17))
                )
        elif self.page == 1 and k in ENTER:
            self.popup = 'Evidence'
        elif self.page == 2:
            if k in ENTER:
                self.popup = 'Case details'
            if k in (c.KEY_LEFT, c.KEY_RIGHT):
                self.variant = 3 - self.variant
                self.trial = 0
            if k == 'd':
                self.changes = not self.changes
                self.trial = 0
        elif self.page == 3:
            if k in ENTER:
                self.index = self.feed
                self.choice = self.page = self.scroll = 0
            elif k in ('a', 'p', 's'):
                selected = self.feed
                pick = {'a': 0, 'p': 1, 's': 2}[k]
                self.tag(selected, pick)
                self.feed = min(len(self.data.cases) - 1, self.feed + 1)
                return ('tag', selected, pick)


class Context(NamedTuple):
    client: str
    host: str
    repo: str
    branch: str
    cwd: str
    time: str
    task: str
    history: tuple[tuple[str, str], ...]
    effect: str
    session_folder: str = ''


class CaseDisplay(NamedTuple):
    id: str
    description: str
    command: str
    report: str
    prediction: str
    score: str


PRACTICE_HELP = {
    'Tag requests': [
        'Allow means you would delegate this request. Ask means you want a prompt.',
        'Enter saves the focused choice. [a] Allow, [p] Ask and [s] Skip act immediately.',
        '↑↓ moves between requests. ←→ chooses a tag. f hides or shows the queue.',
        'Home and End jump to the first and last rows. [ and ] scroll by one row.',
        'Judge each Codex wrapper as a whole. PgUp and PgDn scroll. Wrappers stay local.',
        'Moving focus saves nothing. Skip gives no answer. Practice tags never change permissions.',
        '[b] Back   [n] Next   [u] Undo   [q] Quit and keep your place',
        'Press r, x or c here for an explanation.',
    ],
    'Reveal': [
        'Reviewer report',
        'Unknown means there is no linked reviewer report. Approval alone cannot identify a human click or execution.',
        '',
        'Model prediction',
        'P(Allow) is the probability of Allow. Confidence is the probability of the displayed choice.',
        'Unknown means there is no stored prediction. You can still tag the request.',
        'Reveal and Help leave your answer untouched.',
    ],
    'Mistakes': [
        'Unwanted allow',
        'The model allows a lockfile upgrade, but you want it to ask. Tag it Ask.',
        '',
        'Extra prompt',
        'The model asks before a test you would delegate. Tag it Allow.',
        '',
        'Mistakes uses current tags and matching stored predictions in this batch.',
        'Skips count as no answer. Missing predictions count separately.',
    ],
    'Context and edits': [
        'Context shows the recorded path, branch, task and earlier commands.',
        'Unknown marks missing evidence. The folder can differ from the repository.',
        '',
        'PgUp and PgDn scroll long commands. Use e to enter a note, Enter to keep it or Esc to cancel.',
        'Choose an answer separately. Back and Next move without saving an answer.',
        'Undo appends a reversal and takes you back to the case.',
    ],
}
OPERATIONAL_HELP = {
    'Tag requests': [
        'Operational review saves a live delegation label.',
        'Changing Allow to Ask can suspend a matching live rule.',
        'Enter saves the focused choice. [a] Allow, [p] Ask and [s] Skip act immediately.',
        'Back and Next move without answering. Use e for an optional reason.',
    ],
    'Reveal': [
        'Recorded outcome lists the known automatic, human and inferred evidence separately.',
        'Unknown marks missing evidence. P(Allow) is the model probability of Allow.',
        'Changing Allow to Ask can suspend a matching live rule.',
        'Opening this view saves nothing.',
    ],
    'Context and edits': [
        'Context shows recorded approval evidence. Unknown marks missing fields.',
        'PgUp and PgDn scroll long commands. Enter keeps a note and Esc cancels.',
        'Save a new label to correct a choice. Changing Allow to Ask can suspend a matching live rule.',
    ],
}


@dataclass(frozen=True)
class SavedData:
    cases: Sequence[CaseDisplay]
    contexts: Sequence[Context]
    operational: bool = False
    highlights: Mapping[int, str] | None = None
    highlight_spans: Mapping[int, tuple[int, int]] | None = None
    sample_summary: str = ''

    label = ('Allow', 'Ask', 'Skip')
    options = (('Allow without asking', 'a'), ('Prompt me first', 'p'), ('Skip', 's'))
    replay_note = 'Use bdongle lab tag to start another batch.'
    title = 'Tag requests'

    @property
    def badge(self):
        return 'Operational review' if self.operational else 'Private practice'

    @property
    def label_short(self):
        return 'Operational' if self.operational else 'Practice'

    @property
    def help(self):
        return OPERATIONAL_HELP if self.operational else PRACTICE_HELP


class SavedReview(Demo):
    full_navigation = False

    def __init__(
        self,
        screen,
        data: SavedData,
        start: int,
        answers: dict[int, int],
        notes: dict[int, str],
        skipped: set[int],
        save: Callable[[int, int, str | None, int], None],
        move: Callable[[int], bool | None],
        undo: Callable[[], tuple[int, int | None, str | None] | None] | None,
    ):
        super().__init__(screen, 'review', data)
        self.index = start
        self.answers = answers
        self.notes = notes
        self.skipped = skipped
        self.save = save
        self.persist_move = move
        self.persist_undo = undo
        self.can_undo = undo is not None
        self.can_compare = not data.operational
        self.note_subject = 'approval case' if data.operational else 'practice case'

    def move(self, amount):
        following = self.index + amount
        if 0 <= following < len(self.data.cases):
            self.persist_move(following)
            super().move(amount)
            self.s.clearok(True)
        elif self.data.operational and self.persist_move(following):
            return False
        return None

    def save_and_move(self, pick):
        selected = self.index
        if self.data.contexts[selected].client == 'Unsupported' and pick != 2:
            self.notice = 'Unsupported request. Press s to skip.'
            return None
        following = selected + 1
        self.save(selected, pick, self.notes.get(selected) or None, following)
        if pick == 2:
            self.skipped.add(selected)
        else:
            self.answers[selected] = pick
            self.skipped.discard(selected)
        self.notice = f'Case {selected + 1}   ·   {self.data.options[pick][0]}'
        if following < len(self.data.cases):
            super().move(1)
            self.s.clearok(True)
        elif self.data.operational:
            return False
        else:
            self.popup = 'Review complete'
        return None

    def undo(self):
        result = self.persist_undo() if self.persist_undo else None
        if result is None:
            self.notice = 'No tags to undo'
            return
        self.index, answer, reason = result
        self.s.clearok(True)
        self.choice = self.scroll = 0
        self.skipped.discard(self.index)
        self.answers.pop(self.index, None)
        self.notes.pop(self.index, None)
        if answer is not None:
            self.answers[self.index] = answer
        if reason is not None:
            self.notes[self.index] = reason
        self.notice = f'Undid tag on case {self.index + 1}'

    def answers_for_counts(self):
        # A skip affects this batch's counts. The saved tag remains in history.
        return self.answers | dict.fromkeys(self.skipped, 2)

    def mistake_hint(self):
        missing = len(self.data.cases) - len(self.answers.keys() | self.skipped)
        return [f'No answer {missing}  ·  Skipped {len(self.skipped)}']

    def reveal(self):
        if not self.data.operational:
            return super().reveal()
        case = self.data.cases[self.index]
        label = self.data.label[self.answers[self.index]] if self.index in self.answers else 'Unknown'
        return [
            'Recorded outcome',
            case.report,
            '',
            f'Model prediction     {case.prediction}  {case.score}'.rstrip(),
            f'Reviewed delegation {label}',
            '',
            'Changing Allow to Ask can suspend a matching live rule.',
        ]


def run_saved(
    data: SavedData,
    *,
    start: int,
    answers: dict[int, int],
    notes: dict[int, str],
    skipped: set[int],
    save: Callable[[int, int, str | None, int], None],
    move: Callable[[int], bool | None],
    undo: Callable[[], tuple[int, int | None, str | None] | None] | None = None,
    practice_batch=None,
    predictions=None,
) -> None:
    if practice_batch is not None:
        from brain_dongle import config, practice_views

        practice_views.run(config.load(), 0, batch=practice_batch, predictions=predictions)
        return

    def run(screen):
        app = SavedReview(screen, data, start, answers, notes, skipped, save, move, undo)
        while True:
            app.draw()
            if app.key(screen.get_wch()) is False:
                return

    c.wrapper(run)


class CoverageMenu(Demo):
    """Use the shared table and dialogs at the standalone coverage entry point."""

    def header(self):
        if self.data.coverage:
            super().header()

    def navigation(self, x, w):
        self.put(2, x, 'Check sources', B)

    def key(self, k):
        if k in (*ENTER, '?', '\x1b'):
            self.s.clear()
        if self.small or self.popup:
            if self.popup == 'Help':
                return super().key(k)
            if k in ('v', '0', '1', '2', '3', '4', 'r', 'x', 'c', c.KEY_LEFT, c.KEY_RIGHT):
                return
            return super().key(k)
        if k in ('q', '\x1b'):
            return False
        if k in UP + DOWN and self.data.coverage:
            step = 1 if k in DOWN else -1
            self.source = (self.source + step) % len(self.data.coverage)
        elif k in ENTER and self.data.coverage:
            self.popup = 'Evidence'
            self.dialog_scroll = 0
        elif k == '?':
            return super().key(k)

    coverage_footer = '↑↓ Pick  Enter View  ? Help  q Quit'
    help_footer = '←→ Topics   Esc Back'

    def run(self):
        self.footer = self.coverage_footer
        while True:
            self.draw()
            if self.key(self.s.get_wch()) is False:
                return


class ComparisonMenu(Demo):
    """Render a saved comparison with the shared framed table."""

    def __init__(self, screen, snapshot):
        from types import SimpleNamespace

        data = SimpleNamespace(badge='Private practice', label_short='Practice', title='Compare prompts')
        super().__init__(screen, 'compare', data)
        self.snapshot = snapshot
        self.full_navigation = False

    def header(self):
        self.put(0, 2, f'[Replay] Comparison {self.snapshot["run_id"]}', self.cyan)

    def results(self):
        cases = self.snapshot['cases']
        ordered = sorted(cases, key=lambda case: case['predictions'][0]['result'] == case['predictions'][1]['result'])
        return [
            case
            for case in ordered
            if not self.changes or case['predictions'][0]['result'] != case['predictions'][1]['result']
        ]

    def compare(self, x, w):
        cases = self.snapshot['cases']
        comparable = [case for case in cases if all(p['result'] in ('allow', 'ask') for p in case['predictions'])]
        for index, label in enumerate(('Unwanted allows', 'Extra prompts')):
            target, expected = (('ask', 'allow'), ('allow', 'ask'))[index]
            counts = [
                sum(case['tag'] == target and case['predictions'][side]['result'] == expected for case in comparable)
                for side in (0, 1)
            ]
            self.put(4 + index, x, f'{label} {counts[0]} → {counts[1]}', self.gold)
        self.put(6, x, f'Compared {len(comparable)} / {len(cases)} selected', self.cyan)
        errors = sum(p['result'] == 'error' for case in cases for p in case['predictions'])
        abstain = sum(p['result'] == 'abstain' for case in cases for p in case['predictions'])
        skipped = sum(p['result'] == 'skip' for case in cases for p in case['predictions'])
        missing = len(cases) - len(comparable)
        self.put(7, x, f'Error {errors}  Abstain {abstain}  Skip {skipped}  Missing {missing}', self.gold)
        from brain_dongle import practice_comparison
        from brain_dongle.commands.show import clean

        rows = []
        for case in self.results():
            source = practice_comparison.request_for(case)
            rows.append(
                (
                    (
                        '! '
                        if case['tag'] == 'ask' and [p['result'] for p in case['predictions']] == ['ask', 'allow']
                        else ''
                    )
                    + ('* ' if case.get('stale') else '')
                    + clean(source.get('command', 'unknown')),
                    *(p['result'].title() for p in case['predictions']),
                    case['tag'].title(),
                )
            )
        visible = max(1, self.h - 16)
        offset = max(0, self.trial - visible + 1)
        self.table(
            9,
            x,
            w,
            ('Command', 'Original', 'Revised', 'Your answer'),
            rows[offset : offset + visible],
            (19, 10, 10, 13) if w >= 58 else (11, 8, 7, 11),
            self.trial - offset,
        )
        self.put(self.h - 4, x, f'[d] {"Changed" if self.changes else "All"} {len(rows)}/{len(cases)}', self.cyan)
        self.footer = '↑↓ Case  Enter View  ? Help  q Quit'

    def modal(self):
        import difflib

        from brain_dongle import practice_comparison
        from brain_dongle.commands.show import clean

        if self.popup == 'Case details':
            case = self.results()[self.trial]
            source = practice_comparison.request_for(case)
            rows = [
                clean(source.get('command', 'unknown'), full=True),
                'Original: ' + case['predictions'][0]['result'].title(),
                'Revised: ' + case['predictions'][1]['result'].title(),
                'Your answer: ' + case['tag'].title(),
                'Stale' if case.get('stale') else '',
                'New unwanted allow'
                if case['tag'] == 'ask' and [p['result'] for p in case['predictions']] == ['ask', 'allow']
                else '',
                'Prompt diff:',
            ]
            before, after = self.snapshot['instructions']
            rows.extend(
                clean(line)
                for line in difflib.unified_diff(
                    before.splitlines(), after.splitlines(), fromfile='original', tofile='revised', lineterm=''
                )
            )
        elif self.topic == 'Reveal':
            rows = [
                'Model prediction',
                'Allow and Ask are the model answers. Errors, skips and abstentions are not answers.',
                'Opening Help changes nothing.',
            ]
        elif self.topic == 'Context and edits':
            rows = [
                'Context',
                'Details show the frozen command, tag, answers and prompt diff.',
                'Later changes are marked stale; the saved run does not change.',
            ]
        elif self.topic == 'Mistakes':
            rows = [
                'Unwanted allow: the model allows a lockfile upgrade you want to prompt.',
                '',
                'Extra prompt: the model asks before a test you would delegate.',
            ]
        else:
            rows = [
                'Counts use cases where both versions answered. Missing predictions count separately.',
                'Tags and evidence are frozen at the start. Later changes are stale.',
                'This selected practice sample may include prompt editing examples; it cannot measure general accuracy.',
                '! marks a new unwanted allow; * marks stale evidence or tags.',
                'Press x for examples of both error types.',
            ]
        w = min(self.w - 4, 64)
        content = [part for row in rows for part in lines(row, w - 6)]
        h = min(self.h - 2, len(content) + 5)
        x, y = (self.w - w) // 2, (self.h - h) // 2
        self.s.erase()
        self.box(y, x, h, w, self.popup, self.pink)
        self.dialog_max = max(0, len(content) - h + 5)
        self.dialog_scroll = min(self.dialog_scroll, self.dialog_max)
        for i, part in enumerate(content[self.dialog_scroll : self.dialog_scroll + h - 5]):
            self.put(y + 2 + i, x + 3, part, 0, w - 6)
        self.put(y + h - 2, x + 3, 'Esc Back', self.cyan)

    def key(self, k):
        self.s.clearok(True)
        if self.small:
            return False if k == 'q' else None
        if self.popup:
            if self.popup != 'Help' and k == '?':
                self.help_return = (self.popup, self.dialog_scroll)
                self.popup = 'Help'
                self.topic = 'Compare prompts'
                self.dialog_scroll = 0
            elif self.popup == 'Help' and k in ('r', 'x', 'c'):
                self.topic = {'r': 'Reveal', 'x': 'Mistakes', 'c': 'Context and edits'}[k]
                self.dialog_scroll = 0
            elif self.popup == 'Help' and k in (c.KEY_LEFT, c.KEY_RIGHT):
                topics = ('Compare prompts', 'Reveal', 'Mistakes', 'Context and edits')
                offset = 1 if k == c.KEY_RIGHT else -1
                self.topic = topics[(topics.index(self.topic) + offset) % len(topics)]
                self.dialog_scroll = 0
            elif k in UP + DOWN:
                self.dialog_scroll = max(0, min(self.dialog_max, self.dialog_scroll + (1 if k in DOWN else -1)))
            elif k in ('\x1b', '?'):
                self.popup, self.dialog_scroll = self.help_return if self.popup == 'Help' else ('', 0)
                self.help_return = ('', 0)
                self.topic = 'Compare prompts'
            return None
        if k in ('q', '\x1b'):
            return False
        if k == '?':
            self.help_return = ('', 0)
            self.popup = 'Help'
        elif k == 'd':
            self.changes = not self.changes
            self.trial = 0
        elif k in UP + DOWN and self.results():
            self.trial = (self.trial + (1 if k in DOWN else -1)) % len(self.results())
        elif k in ENTER and self.results():
            self.popup = 'Case details'
        return None


def run_comparison(snapshot):
    def run(screen):
        app = ComparisonMenu(screen, snapshot)
        while True:
            app.draw()
            if app.key(screen.get_wch()) is False:
                return

    c.wrapper(run)
