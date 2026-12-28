"""Shared, storage-free Dreamer display for the local viewer and synthetic demo."""

import curses as c
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from unicodedata import category

from brain_dongle import tag_queue

VIEWS = ('watch', 'activity', 'morning')


def clean(value: object, limit: int = 240) -> str:
    """Keep each field on one line. Strip controls, direction overrides and invisible formats."""
    text = str(value) if value is not None else 'unknown'
    return ''.join(ch if ch.isprintable() and category(ch) != 'Me' else ' ' for ch in text[:limit])


@dataclass
class Row:
    id: int
    lines: list[str]
    details: list[str]


@dataclass
class Frame:
    heading: list[str]
    rows: list[Row]

    def plain(self, view: str, *, demo: bool = False) -> str:
        title = ('DEMO  ' if demo else '') + 'Dreamer  /  ' + view.title()
        return '\n'.join([title, *self.heading, *(line for row in self.rows for line in row.lines)])


class Unavailable(Exception):
    """A short public error, safe to print even when a database error contains private text."""


def batch(processed: int, planned: int | None, skips: int | None) -> str:
    total = f'{processed} / {planned}' if planned is not None else str(processed)
    split = f'    {processed - skips} reflected    {skips} screen skips' if skips is not None else ''
    return f'{total} processed{split}'


HELP = [
    '1 Watch    2 Activity    3 Morning    Tab cycles views',
    'Up/down or k/j picks a row. Enter opens details.',
    'Scroll with j/k or Page Up/Down. Esc goes back.',
    'Space pauses this display. Work continues.',
    '',
    'Example  A full batch can still have Decision work left.',
    'A stale report shows the last counts. It cannot prove failure.',
    'Activity includes manual changes. A hold needs a judge event.',
    'Morning shows the current queue even on an older run.',
]


class Viewer:
    def __init__(self, read: Callable[[str], Frame], view: str = 'watch', *, demo: bool = False):
        self.read = read
        self.view = view
        self.demo = demo
        self.paused = self.detail = self.help = False
        self.offset = self.index = self.max_scroll = 0
        self.notice = self.error = ''
        self.frame = Frame([], [])
        self.due = 0.0

    def refresh(self):
        selected = self.frame.rows[self.index].id if self.frame.rows else None
        try:
            frame = self.read(self.view)
        except Unavailable as exc:
            self.error = f'Out of date · {exc} · Retrying'
        else:
            self.frame = frame
            self.error = ''
            self.index = 0
            if selected is not None:
                for i, row in enumerate(frame.rows):
                    if row.id == selected:
                        self.index = i
                        break
                else:
                    self.notice = 'Selected record left this view'
                    self.detail = False
                    self.offset = 0
        self.due = time.monotonic() + (1 if self.demo else 5)

    def key(self, key):
        if key == 'q':
            return False
        if key == ' ':
            self.paused = not self.paused
            self.due = 0
        elif key in ('1', '2', '3', '\t'):
            i = (VIEWS.index(self.view) + 1) % 3 if key == '\t' else int(key) - 1
            self.view = VIEWS[i]
            self.frame = Frame([], [])
            self.help = self.detail = False
            self.notice = ''
            self.offset = self.index = 0
            self.refresh()
        elif key == '?':
            self.help = not self.help
            self.offset = 0
        elif key == '\x1b':
            if self.help:
                self.help = False
            elif self.detail:
                self.detail = False
            elif self.demo:
                return False
            self.offset = 0
        elif key in (c.KEY_DOWN, c.KEY_UP, 'j', 'k', c.KEY_NPAGE, c.KEY_PPAGE):
            step = 1 if key in (c.KEY_DOWN, 'j', c.KEY_NPAGE) else -1
            if self.help or self.detail:
                step *= 10 if key in (c.KEY_NPAGE, c.KEY_PPAGE) else 1
                self.offset = max(0, min(self.offset + step, self.max_scroll))
            elif self.frame.rows:
                self.notice = ''
                self.index = max(0, min(self.index + step, len(self.frame.rows) - 1))
        elif key in ('\n', '\r', c.KEY_ENTER) and self.frame.rows and not self.help:
            self.detail = True
            self.notice = ''
        return True

    def draw(self, screen, colors):
        h, w = screen.getmaxyx()
        screen.erase()
        width = min(w - 2, 104)
        x = (w - width) // 2

        def put(y, text, style=colors.panel):
            try:
                screen.addstr(y, x, tag_queue.clip(text, width), style)
            except c.error:
                pass  # A resize can happen between getmaxyx and addstr.

        title = 'DEMO · Dreamer' if self.demo else 'Dreamer'
        if h < 22 or w < 70:
            put(0, f'{title}  Resize to 70 x 22  q Quit')
            screen.refresh()
            return
        tabs = '   '.join(
            f'[{i} {v.title()}]' if self.view == v else f' {i} {v.title()} ' for i, v in enumerate(VIEWS, 1)
        )
        put(0, f'{title}    {tabs}' + ('  PAUSED' if self.paused else ''), colors.key)
        put(1, self.error or self.notice, colors.warning)
        bottom = h - 4
        inner = width - 4

        def line(y, text='', style=colors.panel):
            clipped = tag_queue.clip(text, inner)
            put(y, '│ ' + clipped + ' ' * (inner - tag_queue.cells(clipped)) + ' │', style)

        label = 'Help' if self.help else 'Details' if self.detail else self.view.title()
        put(2, '╭─ ' + label + ' ' + '─' * (width - len(label) - 5) + '╮', colors.frame)
        put(bottom, '╰' + '─' * (width - 2) + '╯', colors.frame)
        y = 3
        if self.help or self.detail:
            if self.help:
                source = HELP + (['p/n or left/right changes the Watch example. r restarts it.'] if self.demo else [])
            else:
                item = self.frame.rows[self.index]
                source = [*item.lines, '', *item.details]
            lines = [part.text for text in source for part in tag_queue.wrapped(text, inner)]
            self.max_scroll = max(0, len(lines) - (bottom - y))
            self.offset = min(self.offset, self.max_scroll)
            for text in lines[self.offset : self.offset + bottom - y]:
                line(y, text)
                y += 1
            hint = f'↑↓ j/k Scroll   PgUp/PgDn   Esc Back    {self.offset + 1}/{self.max_scroll + 1}'
        else:
            for text in self.frame.heading:
                line(y, text, colors.accent)
                y += 1
            for i, row in enumerate(self.frame.rows):
                active = i == self.index
                for j, text in enumerate(row.lines):
                    if y < bottom:
                        line(
                            y,
                            ('▸ ' if active and j == 0 else '  ') + text,
                            colors.choice if active and j == 0 else colors.panel,
                        )
                        y += 1
            hint = '↑↓ j/k Select   Enter Details   Tab Switch'
            if self.demo and self.view == 'watch':
                hint = '←→ p/n Example   r Restart   Enter Details   Esc Back'
        while y < bottom:
            line(y)
            y += 1
        put(h - 3, hint, colors.key)
        put(h - 2, ('Space Resume' if self.paused else 'Space Pause') + '    1-3 Views    ? Help    q Quit', colors.key)
        screen.refresh()

    def run(self, screen):
        screen.keypad(True)
        c.set_escdelay(35)
        try:
            c.curs_set(0)
        except c.error:
            pass
        colors = tag_queue.colors() if 'NO_COLOR' not in os.environ and c.has_colors() else tag_queue.QueueColors()
        screen.timeout(500)
        try:
            while True:
                if not self.paused and time.monotonic() >= self.due:
                    self.refresh()
                self.draw(screen, colors)
                try:
                    key = screen.get_wch()
                except c.error:
                    continue
                if not self.key(key):
                    return
        finally:
            screen.timeout(-1)
