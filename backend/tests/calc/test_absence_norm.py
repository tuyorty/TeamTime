"""Снижение нормы по рабочему календарю без уменьшения договорного оклада."""

from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from teamtime.calc import DayRules, DayState, StatusKind, compute_day, summarize_month
from teamtime.calc.day import TripDailyReview
from teamtime.services.finance import amounts
from tests.calc.helpers import fact, note, work

RULES = DayRules(weekly_off=frozenset({5, 6}))
TODAY = date(2026, 3, 1)


def day(n, status=None, daily=None, rules=RULES, plan=None):
    return compute_day(date(2026, 2, n), plan or work("10:00-18:00"), daily, status, rules, TODAY)


def test_two_weeks_reduce_calendar_norm_without_changing_salary():
    days = [day(n, StatusKind.VACATION) for n in range(2, 16)]
    days += [day(n, daily=fact("10:00-15:00")) for n in [16, 17, 18, 19, 20, 24, 25, 26, 27]]
    summary = summarize_month(days, norm=80 * 3600, hourly_rate=Decimal(500), rules=RULES)
    assert summary.norm_basis == "production_calendar"
    assert summary.contract_norm == 80 * 3600
    assert summary.base_norm == 76 * 3600
    assert (summary.norm, summary.norm_reduction) == (36 * 3600, 40 * 3600)
    assert (summary.norm_excluded_days, summary.norm_working_days) == (10, 19)
    assert summary.worked == summary.result == summary.total == 45 * 3600
    assert summary.overtime == 9 * 3600
    pay = amounts(summary, Decimal(0))
    assert pay.salary == Decimal("40000.00")
    assert pay.overtime_pay == Decimal("4500.00")


def test_custom_contract_uses_team_working_days_and_holidays():
    rules = DayRules(weekly_off=RULES.weekly_off, holidays=frozenset({date(2026, 2, 2)}))
    summary = summarize_month(
        [day(n, StatusKind.VACATION, rules=rules) for n in range(1, 16)],
        norm=60 * 3600,
        hourly_rate=Decimal(500),
        rules=rules,
    )
    assert summary.norm_basis == "contract"
    assert summary.base_norm == summary.contract_norm == 60 * 3600
    assert (summary.norm_excluded_days, summary.norm_working_days) == (9, 19)
    assert summary.norm == Fraction(60 * 3600 * 10, 19)


def test_only_vacation_reduces_norm_once_per_working_date():
    days = [
        day(2, StatusKind.VACATION),
        day(2, StatusKind.VACATION),
        day(3, StatusKind.BUSINESS_TRIP),
    ]
    days += [
        day(n, s)
        for n, s in enumerate(
            [
                StatusKind.SICK,
                StatusKind.DAYOFF,
                StatusKind.OFF,
                StatusKind.ABSENT,
                StatusKind.REMOTE,
            ],
            4,
        )
    ]
    days += [day(9, plan=note("отпуск"))]
    summary = summarize_month(days, norm=80 * 3600, hourly_rate=Decimal(500), rules=RULES)
    assert summary.norm_excluded_days == 2
    assert summary.norm == 68 * 3600


@pytest.mark.parametrize(
    ("contract_hours", "base_hours", "vacation_hours", "effective_hours"),
    [(160, 159, 31, 128), (80, 79, 15, 64)],
)
def test_vacation_excludes_exact_calendar_hours_with_short_day_and_holiday(
    contract_hours, base_hours, vacation_hours, effective_hours
):
    days = [
        compute_day(date(2026, 11, n), None, None, StatusKind.VACATION, RULES, date(2026, 12, 1))
        for n in range(2, 9)
    ]
    summary = summarize_month(days, norm=contract_hours * 3600, hourly_rate=Decimal(500))
    assert summary.base_norm == base_hours * 3600
    assert summary.norm_reduction == vacation_hours * 3600
    assert summary.norm == effective_hours * 3600
    assert (summary.norm_excluded_days, summary.norm_working_days) == (4, 20)


@pytest.mark.parametrize("efficiency", [None, 85])
def test_trip_adds_credit_to_source_fact_without_reducing_norm(efficiency):
    daily = fact("12:00-19:00", e=efficiency)
    trip = compute_day(
        date(2026, 2, 2),
        work("10:00-18:00"),
        daily,
        StatusKind.BUSINESS_TRIP,
        RULES,
        TODAY,
        trip_daily_review=TripDailyReview.ACCEPTED,
    )
    assert trip.fact is daily
    assert trip.state is DayState.ABSENCE
    credited = 8 * 3600 + 7 * 36 * (efficiency or 0)
    assert trip.worked == 15 * 3600 and trip.result == credited
    assert trip.planned is trip.late is trip.early_leave is trip.undertime is None
    assert "business_trip_credited" in trip.flags
    assert ("no_efficiency" in trip.flags) == (efficiency is None)
    summary = summarize_month([trip], norm=80 * 3600, hourly_rate=Decimal(500), rules=RULES)
    assert summary.worked == 15 * 3600
    assert summary.result == summary.total == credited
    assert summary.norm == summary.base_norm == 76 * 3600
    assert summary.norm_reduction == summary.norm_excluded_days == 0
    assert summary.days_worked == 0 and summary.days_without_efficiency == (efficiency is None)
    restored = day(2, daily=daily)
    assert restored.worked == 7 * 3600
    assert restored.late == 2 * 3600


def test_full_month_absence_has_zero_norm_and_full_salary():
    summary = summarize_month(
        [day(n, StatusKind.VACATION) for n in range(1, 29)],
        norm=80 * 3600,
        hourly_rate=Decimal(500),
        rules=RULES,
    )
    assert summary.norm == summary.overtime == summary.bonus == 0
    assert summary.norm_progress == 1
    assert amounts(summary, Decimal(0)).salary == Decimal("40000.00")


def test_calendar_without_working_days_does_not_divide_by_zero():
    rules = DayRules(weekly_off=frozenset(range(7)))
    summary = summarize_month(
        [day(2, StatusKind.VACATION)], norm=3600, hourly_rate=Decimal(500), rules=rules
    )
    assert summary.norm == summary.contract_norm == 3600
    assert summary.norm_working_days == summary.norm_excluded_days == 0


def test_unsupported_year_uses_contract_and_trip_does_not_reduce_it():
    today = date(2028, 2, 1)
    days = [
        compute_day(date(2028, 1, n), None, None, status, RULES, today)
        for n, status in [(3, StatusKind.VACATION), (4, StatusKind.BUSINESS_TRIP)]
    ]
    summary = summarize_month(days, norm=80 * 3600, hourly_rate=Decimal(500), rules=RULES)
    assert summary.norm_basis == "contract"
    assert summary.norm_reduction == Fraction(80 * 3600, 21)
    assert summary.norm_excluded_days == 1


def test_summary_rejects_days_from_different_months():
    march = compute_day(date(2026, 3, 1), None, None, None, RULES, TODAY)
    with pytest.raises(ValueError, match="одного месяца"):
        summarize_month([day(2), march], norm=3600, hourly_rate=Decimal(500), rules=RULES)
