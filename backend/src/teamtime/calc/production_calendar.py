"""Федеральный производственный календарь для стандартной пятидневки.

Праздники — ст. 112 ТК РФ, сокращение рабочего дня — ст. 95 ТК РФ и приказ № 588н.
Переносы — постановления Правительства РФ:
24.09.2025 № 1466 — https://publication.pravo.gov.ru/document/0001202509240023
17.09.2026 № 1187 — https://publication.pravo.gov.ru/document/0001202609180037
"""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from teamtime.calc.duration import HOUR, Seconds

_SHIFT_HOURS: dict[Seconds | int, int] = {160 * HOUR: 8, 80 * HOUR: 4}

_HOLIDAYS = frozenset(
    {(1, day) for day in range(1, 9)} | {(2, 23), (3, 8), (5, 1), (5, 9), (6, 12), (11, 4)}
)


@dataclass(frozen=True, slots=True)
class _YearOverrides:
    days_off: frozenset[tuple[int, int]]
    shortened: frozenset[tuple[int, int]]
    working_weekends: frozenset[tuple[int, int]] = frozenset()


_VERIFIED_YEARS = {
    2026: _YearOverrides(
        days_off=frozenset({(1, 9), (3, 9), (5, 11), (12, 31)}),
        shortened=frozenset({(4, 30), (5, 8), (6, 11), (11, 3)}),
    ),
    2027: _YearOverrides(
        days_off=frozenset({(2, 22), (5, 3), (5, 10), (6, 14), (11, 5), (12, 31)}),
        shortened=frozenset({(2, 20), (4, 30), (6, 11), (11, 3)}),
        working_weekends=frozenset({(2, 20)}),
    ),
}


def production_day_seconds(day: date, contract_norm: Seconds | int) -> int | None:
    """Длительность рабочего дня, 0 для выходного, None вне проверенного календаря."""
    shift_hours = _SHIFT_HOURS.get(contract_norm)
    overrides = _VERIFIED_YEARS.get(day.year)
    if shift_hours is None or overrides is None:
        return None
    month_day = (day.month, day.day)
    if month_day in _HOLIDAYS or month_day in overrides.days_off:
        return 0
    if day.weekday() >= 5 and month_day not in overrides.working_weekends:
        return 0
    return (shift_hours - (month_day in overrides.shortened)) * HOUR


def production_month(year: int, month: int, contract_norm: Seconds | int) -> dict[date, int] | None:
    """Рабочие даты месяца и их длительности в секундах для нормы 160 или 80 часов."""
    if year not in _VERIFIED_YEARS or contract_norm not in _SHIFT_HOURS:
        return None
    result = {}
    for number in range(1, monthrange(year, month)[1] + 1):
        day = date(year, month, number)
        seconds = production_day_seconds(day, contract_norm)
        if seconds:
            result[day] = seconds
    return result
