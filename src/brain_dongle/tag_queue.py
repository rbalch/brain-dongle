"""The practice Tag screen. Render only the selected private request."""

import curses as c
import re
from dataclasses import dataclass
from typing import NamedTuple
from unicodedata import east_asian_width

B = c.A_BOLD


@dataclass(frozen=True)
class QueueColors:
    base: int = 0
    key: int = B
    selected: int = c.A_REVERSE
    panel: int = 0
    frame: int = 0
    accent: int = B
    option: int = B
    choice: int = c.A_REVERSE
    flag: int = B
    warning: int = B


def colors():
    """Keep the panels neutral, including on 256-color terminals."""
    if c.COLORS < 256 or c.COLOR_PAIRS < 20:
        return QueueColors()
    direct = c.COLORS >= 1 << 24

    def pair(index, indexed, rgb):
        fg, bg = rgb if direct else indexed
        c.init_pair(index, fg, bg)
        return c.color_pair(index)

    # Use the grayscale ramp for large surfaces. The color cube has no dark,
    # low-saturation shades close to the direct-color backgrounds.
    return QueueColors(
        base=pair(10, (252, 233), (0xD4D7D0, 0x121413)),
        key=pair(11, (151, 233), (0xA4CBA6, 0x121413)),
        selected=pair(12, (151, 236), (0xB8DDB7, 0x253029)),
        panel=pair(13, (254, 234), (0xE4E5DE, 0x191B1A)),
        frame=pair(14, (245, 234), (0x858D85, 0x191B1A)),
        accent=pair(15, (151, 234), (0xA4CBA6, 0x191B1A)),
        option=pair(16, (250, 234), (0xC4C8BC, 0x191B1A)),
        choice=pair(17, (194, 237), (0xC2E3BD, 0x303C32)),
        flag=pair(18, (216, 234), (0xE9A873, 0x191B1A)),
        warning=pair(19, (222, 234), (0xE9CF83, 0x191B1A)),
    )


def cells(text):
    return sum(2 if east_asian_width(ch) in 'WF' else 1 for ch in text)


def clip(text, width):
    if cells(text) <= width:
        return text
    end = 0
    remaining = width - 1
    for ch in text:
        remaining -= cells(ch)
        if remaining < 0:
            break
        end += 1
    return text[:end] + '…'


class Row(NamedTuple):
    label: str
    text: str
    offset: int | None = None


def wrapped(text, width, label=None):
    """Keep source offsets, indentation and blank lines through soft wraps."""
    offset = 0
    for number, line in enumerate(text.split('\n'), 1):
        start = 0
        while True:
            end = start
            used = 0
            while end < len(line):
                used += cells(line[end])
                if used > width:
                    break
                end += 1
            if end < len(line):
                space = line.rfind(' ', start, end)
                if space > start + width // 3:
                    end = space + 1
            if label is None:
                yield Row('↳' if start else str(number), line[start:end], offset + start)
            else:
                yield Row(label, line[start:end])
                label = ''
            if end == len(line):
                break
            start = end
        offset += len(line) + 1


def queue(app, x, y, w, answers):
    color = app.queue_colors
    count = len(app.data.cases)
    first = max(0, min(app.index - 2, count - 5))
    right = x + w
    app.put(y, x + 2, '#     REQUEST', color.key)
    app.put(y, right - 24, 'SIZE          YOUR TAG', color.key)
    for i in range(first, min(count, first + 5)):
        y += 1
        current = i == app.index
        style = color.selected if current else color.base
        app.put(y, x, ('▌' if current else ' ').ljust(w), style)
        app.put(y, x + 2, f'{i + 1:02}', style, 5)
        preview, size = 'Private request', '—'
        if current or app.full_navigation:
            command = app.data.cases[i][2]
            preview = clip(' '.join(command.split()), w - 34)
            size = f'{len(command)} chars' if '\n' not in command else f'{command.count("\n") + 1} lines'
        app.put(y, x + 8, preview, style)
        app.put(y, right - 24, size, style, 12)
        app.put(y, right - 10, app.data.label[answers[i]] if i in answers else 'Open', style)
    return y + 2


def command_row(app, row, y, x, mark):
    color = app.queue_colors
    app.put(y, x, f'{row.label:>3} │', color.frame)
    x += 6
    app.put(y, x, row.text, color.panel)
    # Curses may combine glyphs or use different widths than Python.
    # Leave those rows intact instead of painting over the wrong cells.
    if not row.text.isascii():
        return
    for match in re.finditer(r'(?<!\S)(?:--?\S+|&&|\|\|)(?!\S)', row.text):
        ink = color.flag if match[0].startswith('-') else color.warning
        app.put(y, x + cells(row.text[: match.start()]), match[0], ink)
    if mark:
        start = max(0, mark[0] - row.offset)
        stop = min(len(row.text), mark[1] - row.offset)
        if start < stop:
            app.put(y, x + cells(row.text[:start]), row.text[start:stop], color.flag | c.A_REVERSE)


def actions(app, x, w, y):
    color = app.queue_colors
    full = w >= 72
    title = 'What should the agent do next time?' if w >= 64 else 'Next time'
    height = app.h - y - 1
    app.box(y, x, height, w, title, color.option)
    if w >= 72:
        app.put(y, x + w - 26, ' ←→ choose   Enter save ', color.option)
    for i, (label, key) in enumerate(app.data.options):
        if not full:
            label = ('Allow', 'Prompt', 'Skip')[i]
        active = app.choice == i
        text = ('▸ ' if active else '  ') + f'[{key}] {label}'
        width = (w - 2) // 3
        left = x + 1 + i * width
        if full and width < 26:
            left += (0, 4, 4)[i]
            width += (4, 0, -4)[i]
        app.put(y + height // 2, left, text.center(width), color.choice if active else color.option, width)
    keys = [
        ('↑↓', 'Move'),
        *([('f', 'Focus' if not app.focus else 'List')] if app.has_queue else []),
        ('u', 'Undo'),
        ('c', 'Context'),
        ('e', 'Note'),
        ('r', 'Reveal'),
        ('x', 'Mistakes'),
        ('b/n', 'Back/Next'),
    ]
    if app.full_navigation:
        keys.append(('0', 'Reset'))
    pos = x
    app.put(app.h - 1, pos, 'Hotkeys', color.key)
    pos += 9
    for key, label in keys:
        if pos + len(key) + len(label) + 2 > x + w - 14:
            continue
        app.put(app.h - 1, pos, key, color.key | B)
        app.put(app.h - 1, pos + len(key) + 1, label, color.base)
        pos += len(key) + len(label) + 3
    app.put(app.h - 1, x + w - 14, '? Help  q Quit', color.key)


def draw(app):
    color = app.queue_colors
    w = min(app.w - 4, 180)
    x = (app.w - w) // 2
    for y in range(app.h):
        app.put(y, 0, ' ' * (app.w - 1), color.base)
    total = len(app.data.cases)
    count = f'{app.index + 1} of {total}'
    badge = app.data.badge if w >= 70 else app.data.label_short
    app.put(0, x, badge, color.key | B)
    title = '◢  BRAIN DONGLE   /   Tag requests' if w >= 70 else 'Tag requests'
    app.put(0, x + len(badge) + 3, title, color.base | B)
    app.put(0, x + w - len(count), count, color.base)
    end = app.h - (6 if app.h >= 32 else 4)
    y = 2 if app.h >= 28 else 1
    answers = app.answers_for_counts()
    app.has_queue = w >= 74 and end - y >= 20 and total > 1
    if not app.focus and app.has_queue:
        y = queue(app, x, y, w, answers)

    ctx = app.data.contexts[app.index]
    case = app.data.cases[app.index]
    folder = ctx.cwd
    if folder == 'unknown' and getattr(ctx, 'session_folder', ''):
        folder = 'session ' + ctx.session_folder
    scope = f'{ctx.host}  ·  {ctx.branch}  ·  {folder}'
    time = ctx.time[11:19] if ctx.time[10:11] == 'T' else ctx.time
    meta = f'{ctx.client}  ·  {time}'
    inside = w - 5
    top = y + 3
    room = end - top - 1
    rows = list(wrapped(case[2].expandtabs(), inside - 6))
    command_height = len(rows)
    previous = ' → '.join(ctx.history[-1]) if ctx.history else 'unknown'
    fields = [
        ('You asked', ctx.task),
        ('Effect', ctx.effect),
        ('Last', previous),
        ('Agent', case[1]),
        ('Repo', ctx.repo),
        ('Groups', getattr(app.data, 'sample_summary', '')),
    ]
    for label, text in fields:
        if text:
            rows.append(Row('', ''))
            rows.extend(wrapped(text.expandtabs(), inside - 12, label))
    split = len(rows) + 2 <= room
    if split:
        if cells(meta) + 19 > w:
            app.box(y, x, command_height + 4, w, clip(meta, w - 6), color.frame)
        else:
            app.box(y, x, command_height + 4, w, 'COMMAND', color.frame)
            app.put(y, x + w - 4 - cells(meta), ' ' + meta + ' ', color.frame)
        second = top + command_height + 2
        app.box(second, x, end - second, w, 'REQUEST', color.frame)
    else:
        app.box(y, x, end - y, w, clip(meta, w - 6), color.frame)
    scope_rows = list(wrapped(scope, inside, ''))
    app.put(y + 1, x + 2, scope_rows[0].text, color.accent)
    if len(scope_rows) > 1:
        app.put(y + 2, x + 2, clip(''.join(row.text for row in scope_rows[1:]), inside), color.accent)
    app.scroll_max = max(0, len(rows) - room)
    app.page_step = max(1, room - 2)
    app.scroll = app.scroll_max if app.at_end else min(app.scroll, app.scroll_max)
    bottom_hint = False
    if app.scroll_max:
        hint = f' PgUp/PgDn {app.scroll + 1}-{app.scroll + room}/{len(rows)} '
        if cells(meta) + len(hint) + 8 <= w:
            app.put(y, x + w - len(hint) - 2, hint, color.warning)
        else:
            bottom_hint = True
            app.put(end - 1, x + w - 12, ' PgUp/PgDn ', color.warning)
    mark = (getattr(app.data, 'highlight_spans', None) or {}).get(app.index)
    for position, row in enumerate(rows[app.scroll : app.scroll + room], top):
        n = position
        if split and n == top + command_height:
            continue
        if split and n > top + command_height:
            n += 2
        app.put(n, x + 1, ' ' * (w - 2), color.panel)
        if row.offset is not None:
            command_row(app, row, n, x + 2, mark)
        else:
            app.put(n, x + 2, row.label, color.warning if row.label == 'Effect' else color.accent | B)
            app.put(n, x + 14, row.text, color.panel)
    status = app.notice
    if not status and app.index in answers:
        status = 'Your tag   ' + app.data.label[answers[app.index]]
    if status:
        app.put(end - 1, x + 2, ' ' + clip(status, w - (17 if bottom_hint else 6)) + ' ', color.accent)
    if w >= 60 and not bottom_hint and cells(status) + 30 <= w:
        app.put(end - 1, x + w - 26, f' [v] Menu   [1-{len(app.screens)}] Switch ', color.frame)
    actions(app, x, w, end)
