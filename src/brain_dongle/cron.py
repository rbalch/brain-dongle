"""Five-field cron patterns (minute hour day-of-month month day-of-week), used to say when not to pull a host.

Supports `*`, numbers, names (jan-dec, sun-sat), ranges `a-b`, steps `*/n` and `a-b/n`, and lists `a,b`.
Day of week 0 and 7 are both Sunday. As in cron, when both day fields are restricted a time matches if either does.
"""

from dataclasses import dataclass
from datetime import datetime

MONTHS = {
    name: i
    for i, name in enumerate(
        ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'], start=1
    )
}
DAYS = {name: i for i, name in enumerate(['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'])}

# (low, high, names) per field, in cron order
FIELDS = (
    (0, 59, {}),
    (0, 23, {}),
    (1, 31, {}),
    (1, 12, MONTHS),
    (0, 7, DAYS),
)


@dataclass(frozen=True)
class Cron:
    text: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0 = Sunday; a 7 in the pattern is stored as 0
    days_star: bool
    weekdays_star: bool

    def matches(self, when: datetime) -> bool:
        """True when `when` (read as wall-clock time in its own zone) falls inside the pattern."""
        if when.minute not in self.minutes or when.hour not in self.hours or when.month not in self.months:
            return False
        day = when.day in self.days
        weekday = (when.isoweekday() % 7) in self.weekdays
        if self.days_star or self.weekdays_star:
            return day and weekday
        return day or weekday


def _value(token: str, names: dict[str, int], text: str) -> int:
    lowered = token.lower()
    if lowered in names:
        return names[lowered]
    if not (token.isascii() and token.isdigit()):
        raise ValueError(f'cron pattern {text!r}: bad value {token!r}')
    return int(token)


def _field(part: str, low: int, high: int, names: dict[str, int], text: str) -> frozenset[int]:
    found: set[int] = set()
    for item in part.split(','):
        span, _, step_text = item.partition('/')
        step = 1
        if '/' in item:
            if not (step_text.isascii() and step_text.isdigit()) or int(step_text) == 0:
                raise ValueError(f'cron pattern {text!r}: bad step in {item!r}')
            step = int(step_text)
        if span == '*':
            start, end = low, high
        elif '-' in span:
            a, _, b = span.partition('-')
            start, end = _value(a, names, text), _value(b, names, text)
        else:
            start = _value(span, names, text)
            end = high if step_text else start  # `5/10` means from 5 to the top, every 10
        if not low <= start <= end <= high:
            raise ValueError(f'cron pattern {text!r}: {item!r} is outside {low}-{high} or backwards')
        found.update(range(start, end + 1, step))
    return frozenset(found)


def parse(text: str) -> Cron:
    """Parse a five-field cron pattern; raises ValueError on anything else."""
    parts = text.split()
    if len(parts) != 5:
        raise ValueError(f'cron pattern {text!r}: needs 5 fields (minute hour day month weekday), got {len(parts)}')
    minutes, hours, days, months, weekdays = (
        _field(part, low, high, names, text) for part, (low, high, names) in zip(parts, FIELDS, strict=True)
    )
    return Cron(
        text=text,
        minutes=minutes,
        hours=hours,
        days=days,
        months=months,
        weekdays=frozenset(0 if d == 7 else d for d in weekdays),
        days_star=parts[2].startswith('*'),
        weekdays_star=parts[4].startswith('*'),
    )
