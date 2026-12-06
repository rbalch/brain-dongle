from datetime import datetime

import pytest

from brain_dongle import cron

SAT = datetime(2026, 12, 5, 1, 0)  # a Saturday, 01:00
SUN = datetime(2026, 12, 6, 23, 59)
MON = datetime(2026, 12, 7, 1, 0)


@pytest.mark.parametrize('text', ['* * * * sat,sun', '* * * * 6,0', '* * * * 6-7', '* * * * SAT,7'])
def test_weekend(text: str) -> None:
    pattern = cron.parse(text)
    assert pattern.matches(SAT)
    assert pattern.matches(SUN)
    assert not pattern.matches(MON)


def test_hours_minutes_steps() -> None:
    pattern = cron.parse('*/15 1-3 * * *')
    assert pattern.matches(datetime(2026, 12, 7, 2, 30))
    assert not pattern.matches(datetime(2026, 12, 7, 2, 31))
    assert not pattern.matches(datetime(2026, 12, 7, 4, 0))
    assert cron.parse('5/20 * * * *').minutes == {5, 25, 45}


def test_day_and_weekday_either_matches() -> None:
    pattern = cron.parse('* * 1 * mon')  # the 1st, or any Monday
    assert pattern.matches(MON)
    assert pattern.matches(datetime(2026, 12, 1, 9, 0))  # a Tuesday
    assert not pattern.matches(datetime(2026, 12, 2, 9, 0))


def test_month_names() -> None:
    pattern = cron.parse('* * * dec *')
    assert pattern.matches(MON)
    assert not pattern.matches(datetime(2026, 11, 7, 1, 0))


@pytest.mark.parametrize(
    'text',
    [
        '* * * *',
        '* * * * * *',
        '60 * * * *',
        '* 24 * * *',
        '* * 0 * *',
        '* * * * 8',
        '*/0 * * * *',
        '5-1 * * * *',
        '* * * * xyz',
        '-1 * * * *',
        '* * * * mon-',
        '*/ * * * *',
        '² * * * *',
    ],
)
def test_bad_patterns(text: str) -> None:
    with pytest.raises(ValueError, match='cron pattern'):
        cron.parse(text)
