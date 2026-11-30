"""Проверенные рабочие даты и месячные нормы федерального календаря."""

from datetime import date

import pytest

from teamtime.calc.duration import HOUR
from teamtime.calc.production_calendar import production_day_seconds, production_month


@pytest.mark.parametrize(
    ("year", "workdays", "full_hours", "half_hours"),
    [
        (
            2026,
            (15, 19, 21, 22, 19, 21, 23, 21, 22, 22, 20, 22),
            (120, 152, 168, 175, 151, 167, 184, 168, 176, 176, 159, 176),
            (60, 76, 84, 87, 75, 83, 92, 84, 88, 88, 79, 88),
        ),
        (
            2027,
            (15, 19, 22, 22, 19, 21, 22, 22, 22, 21, 20, 22),
            (120, 151, 176, 175, 152, 167, 176, 176, 176, 168, 159, 176),
            (60, 75, 88, 87, 76, 83, 88, 88, 88, 84, 79, 88),
        ),
    ],
)
def test_verified_monthly_workday_counts_and_norms(year, workdays, full_hours, half_hours):
    for contract_hours, expected in [(160, full_hours), (80, half_hours)]:
        for month, hours in enumerate(expected, 1):
            days = production_month(year, month, contract_hours * HOUR)
            assert days is not None
            assert len(days) == workdays[month - 1]
            assert sum(days.values()) == hours * HOUR


@pytest.mark.parametrize(
    ("day", "hours"),
    [
        (date(2026, 1, 9), 0),
        (date(2026, 3, 9), 0),
        (date(2026, 5, 8), 3),
        (date(2026, 5, 11), 0),
        (date(2026, 12, 31), 0),
        (date(2027, 2, 20), 3),
        (date(2027, 2, 22), 0),
        (date(2027, 2, 23), 0),
        (date(2027, 5, 3), 0),
        (date(2027, 6, 14), 0),
        (date(2027, 11, 5), 0),
        (date(2027, 12, 30), 4),
    ],
)
def test_transfers_and_shortened_days(day, hours):
    assert production_day_seconds(day, 80 * HOUR) == hours * HOUR
