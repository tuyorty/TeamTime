"""Отчёты для экранов: сегодня, неделя, месяц, сотрудник, планы.

Здесь только сборка: все правила расчёта живут в ``teamtime.calc``.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from teamtime.calc import STATUS_LABELS, DayState, MonthSummary, StatusKind, summarize_month
from teamtime.calc.day import BUSINESS_TRIP_CREDIT_SECONDS
from teamtime.calc.duration import truncate_seconds
from teamtime.core import clock
from teamtime.db.models import (
    Daily,
    DayStatus,
    Employee,
    EmployeeTerms,
    ParseResultRow,
    PlanDay,
    RawMessage,
    RawMessageVersion,
    Resolution,
    SchedulePlan,
    Source,
    TelegramIdentity,
)
from teamtime.parsing import MessageKind, PlanDayKind
from teamtime.parsing.text import format_seconds
from teamtime.schemas import (
    DayCellOut,
    DayTotals,
    Deviation,
    EmployeeBrief,
    EmployeeDetailOut,
    EmployeeOut,
    FactOut,
    FeedItem,
    IdentityOut,
    LateDay,
    LatenessOverrideOut,
    MonthHistoryPoint,
    MonthOut,
    MonthRow,
    MonthSummaryOut,
    NoShowInfo,
    NoteItem,
    PenaltyScaleOut,
    PlanOut,
    PlanRow,
    PlansOut,
    PlanVersionOut,
    SourceRef,
    Streaks,
    TodayOut,
    TodayRow,
    Totals,
    UpcomingAbsenceOut,
    WeekOut,
    WeekPlanInfo,
    WeekPoint,
    WeekRow,
    WeekTasks,
)
from teamtime.services.facts import (
    DayCell,
    active_employees,
    date_range,
    employees_for_period,
    load_cells,
    today_local,
)
from teamtime.services.fund_time_view import adapt
from teamtime.services.highlights import highlights_for
from teamtime.services.history import salary_for, settings_at, terms_at
from teamtime.services.settings import AppSettings

MONTHS = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)  # fmt: skip
MONTHS_GENITIVE = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)  # fmt: skip


def week_label(iso_week: int) -> str:
    return f"{iso_week} неделя"


def month_label(year: int, month: int) -> str:
    return f"{MONTHS[month - 1]} {year}"


def iso_week_start(iso_year: int, iso_week: int) -> date:
    return date.fromisocalendar(iso_year, iso_week, 1)


# --- ячейки --------------------------------------------------------------------------------


def plan_out(day: PlanDay) -> PlanOut:
    return PlanOut(
        kind=day.kind,
        start=day.start_sec,
        end=day.end_sec,
        planned_sec=day.planned_sec,
        intervals=[(a, b) for a, b in day.intervals],
        note=day.note,
        note_has_time=day.note_has_time,
        raw_line=day.raw_line,
    )


def fact_out(daily: Daily, result_sec: int | None, arrival_start: int | None = None) -> FactOut:
    intervals = [(i.start_sec, i.end_sec) for i in daily.intervals]
    return FactOut(
        start=arrival_start if arrival_start is not None else intervals[0][0],
        end=intervals[-1][1],
        intervals=intervals,
        worked_sec=sum((b - a) if b >= a else 86400 - a + b for a, b in intervals),
        efficiency=daily.efficiency,
        result_sec=result_sec,
        tasks=[t.text for t in daily.tasks],
        edited=daily.edited,
        sent_at=daily.sent_at,
        source=daily.source,
    )


def cell_out(cell: DayCell) -> DayCellOut:
    r = cell.result
    plan, daily = cell.plan, cell.daily
    raw_result = r.fact.effective_seconds if r.fact is not None else None
    return DayCellOut(
        date=cell.day,
        state=r.state,
        status=r.status,
        status_label=STATUS_LABELS[r.status] if r.status else None,
        status_note=cell.status.note
        if cell.status
        else r.plan.note
        if r.status and r.plan
        else None,
        plan=plan_out(cell.plan_day) if cell.plan_day else None,
        fact=fact_out(
            daily, truncate_seconds(raw_result) if raw_result is not None else None, r.arrival_start
        )
        if daily
        else None,
        worked_sec=r.worked,
        result_sec=truncate_seconds(r.result) if r.result is not None else None,
        trip_credit_sec=BUSINESS_TRIP_CREDIT_SECONDS
        if r.status is StatusKind.BUSINESS_TRIP
        else None,
        trip_daily_review=r.trip_daily_review,
        late_sec=r.late,
        early_leave_sec=r.early_leave,
        undertime_sec=r.undertime,
        no_plan=r.no_plan,
        flags=[*r.flags, *(["plan_late_edit"] if cell.late_edit else [])],
        no_show=NoShowInfo.model_validate(cell.no_show) if cell.no_show else None,
        can_confirm_no_show=cell.can_confirm_no_show,
        automatic_late_sec=cell.automatic_late_sec,
        lateness_override=LatenessOverrideOut.model_validate(cell.lateness_override)
        if cell.lateness_override
        else None,
        source=SourceRef(
            plan_id=plan.id if plan and cell.plan_day else None,
            plan_version=plan.version if plan and cell.plan_day else None,
            plan_message_version_id=plan.source_version_id if plan and cell.plan_day else None,
            plan_raw_message_id=plan.source_version.raw_message_id
            if plan and cell.plan_day and plan.source_version
            else None,
            daily_id=daily.id if daily else None,
            daily_version=daily.version if daily else None,
            daily_message_version_id=daily.source_version_id if daily else None,
            daily_raw_message_id=daily.source_version.raw_message_id
            if daily and daily.source_version
            else None,
        ),
    )


def totals(cells: Iterable[DayCell]) -> Totals:
    t = Totals()
    for c in cells:
        r = c.result
        if r.worked is not None:
            t.worked_sec += r.worked
        if r.result is not None:
            t.result_sec += truncate_seconds(r.result)  # для недели достаточно усечения по дням
        if r.planned:
            t.planned_sec += r.planned
        if r.late:
            t.late_sec += r.late
            t.late_count += 1
        t.early_count += 1 if r.early_leave else 0
        t.undertime_count += 1 if r.undertime else 0
        t.days_worked += r.state is DayState.WORKED
        t.days_missing += r.state is DayState.MISSING
        t.days_no_plan += r.no_plan
    return t


def day_totals(day: date, cells: Sequence[DayCell]) -> DayTotals:
    return DayTotals(
        date=day,
        worked_sec=sum(c.result.worked or 0 for c in cells),
        planned_count=sum(1 for c in cells if c.result.planned),
        worked_count=sum(1 for c in cells if c.result.state is DayState.WORKED),
        late_count=sum(1 for c in cells if c.result.late),
        missing_count=sum(1 for c in cells if c.result.state is DayState.MISSING),
        absence_count=sum(1 for c in cells if c.result.state is DayState.ABSENCE),
    )


def brief(e: Employee) -> EmployeeBrief:
    return EmployeeBrief.model_validate(e)


def employee_out(employee: Employee, terms: EmployeeTerms | None = None) -> EmployeeOut:
    conditions = terms if terms is not None else employee
    return EmployeeOut.model_validate(employee).model_copy(
        update={
            "monthly_norm_minutes": conditions.monthly_norm_minutes,
            "hourly_rate": conditions.hourly_rate,
            "fixed_salary": salary_for(conditions),
        }
    )


# --- неделя --------------------------------------------------------------------------------


async def plan_versions_count(
    session: AsyncSession, keys: Iterable[tuple[int, int, int]]
) -> dict[tuple[int, int, int], int]:
    keys = list(keys)
    if not keys:
        return {}
    rows = await session.execute(
        select(SchedulePlan.employee_id, SchedulePlan.iso_year, SchedulePlan.iso_week).where(
            SchedulePlan.employee_id.in_({k[0] for k in keys}),
            SchedulePlan.iso_week.in_({k[2] for k in keys}),
        )
    )
    counts: dict[tuple[int, int, int], int] = defaultdict(int)
    for row in rows:
        counts[(row[0], row[1], row[2])] += 1
    return counts


async def week_report(
    session: AsyncSession,
    settings: AppSettings,
    iso_year: int,
    iso_week: int,
    *,
    employee_ids: list[int] | None = None,
) -> WeekOut:
    start = iso_week_start(iso_year, iso_week)
    days = list(date_range(start, start + timedelta(days=6)))
    employees = await employees_for_period(session, days[0], days[-1])
    if employee_ids is not None:
        employees = [employee for employee in employees if employee.id in employee_ids]
    cells = await load_cells(session, settings, days[0], days[-1], [e.id for e in employees])
    versions = await plan_versions_count(session, [(e.id, iso_year, iso_week) for e in employees])

    rows: list[WeekRow] = []
    for e in employees:
        ecells = [cells[(e.id, d)] for d in days]
        plan = next((c.latest_plan for c in ecells if c.latest_plan is not None), None)
        rows.append(
            WeekRow(
                employee=brief(e),
                cells=[cell_out(c) for c in ecells],
                totals=totals(ecells),
                plan=WeekPlanInfo(
                    plan_id=plan.id,
                    version=plan.version,
                    versions=versions.get((e.id, iso_year, iso_week), 1),
                    edited=plan.edited or plan.version > 1,
                    tasks=[t.text for t in plan.tasks],
                    sprint_start=plan.sprint_start,
                    sprint_end=plan.sprint_end,
                )
                if plan
                else None,
            )
        )
    return WeekOut(
        iso_year=iso_year,
        iso_week=iso_week,
        label=week_label(iso_week),
        week_start=start,
        days=days,
        rows=rows,
        day_totals=[day_totals(d, [cells[(e.id, d)] for e in employees]) for d in days],
        totals=totals(cells.values()),
        today=today_local(settings),
        highlights=await highlights_for(
            session,
            settings,
            cells.values(),
            {e.id: brief(e) for e in employees},
            today_local(settings),
        ),
    )


# --- месяц ---------------------------------------------------------------------------------


def summary_out(m: MonthSummary) -> MonthSummaryOut:
    return MonthSummaryOut(
        worked_sec=truncate_seconds(m.worked),
        result_sec=truncate_seconds(m.result),
        late_total_sec=truncate_seconds(m.late_total),
        late_count=m.late_count,
        penalty_sec=truncate_seconds(m.penalty),
        total_sec=truncate_seconds(m.total),
        norm_sec=truncate_seconds(m.norm),
        contract_norm_sec=truncate_seconds(m.contract_norm),
        base_norm_sec=truncate_seconds(m.base_norm),
        norm_basis=m.norm_basis,
        norm_reduction_sec=truncate_seconds(m.norm_reduction),
        norm_working_days=m.norm_working_days,
        norm_excluded_days=m.norm_excluded_days,
        norm_progress=round(m.norm_progress, 4),
        overtime_sec=truncate_seconds(m.overtime),
        bonus=m.bonus,
        hourly_rate=m.hourly_rate,
        days_worked=m.days_worked,
        days_missing=m.days_missing,
        days_no_plan=m.days_no_plan,
        days_without_efficiency=m.days_without_efficiency,
        statuses={k.value: v for k, v in m.statuses.items()},
    )


def summarize(
    employee: Employee,
    cells: Iterable[DayCell],
    settings: AppSettings,
    terms: EmployeeTerms | None = None,
) -> MonthSummary:
    return summarize_month(
        (c.result for c in cells),
        norm=(terms.monthly_norm_minutes if terms else employee.monthly_norm_minutes) * 60,
        hourly_rate=Decimal(terms.hourly_rate if terms else employee.hourly_rate),
        scale=settings.penalty.scale(),
        rules=settings.day_rules(),
    )


def month_bounds(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def _weeks(cells: Sequence[DayCell]) -> list[WeekPoint]:
    by_week: dict[int, list[DayCell]] = defaultdict(list)
    for c in cells:
        by_week[c.day.isocalendar().week].append(c)
    points = []
    for week, wcells in sorted(by_week.items(), key=lambda kv: kv[1][0].day):
        t = totals(wcells)
        points.append(
            WeekPoint(
                iso_week=week,
                label=week_label(week),
                worked_sec=t.worked_sec,
                result_sec=t.result_sec,
                late_sec=t.late_sec,
            )
        )
    return points


def scale_out(settings: AppSettings) -> PenaltyScaleOut:
    scale = settings.penalty.scale()
    return PenaltyScaleOut(
        soft_limit_h=float(scale.soft_limit_h),
        hard_limit_h=float(scale.hard_limit_h),
        quad_coef=float(scale.quad_coef),
        hard_value_h=float(scale.hard_value_h),
        tail_slope=float(scale.tail_slope),
        problems=scale.validate(),
    )


async def month_report(
    session: AsyncSession,
    settings: AppSettings,
    year: int,
    month: int,
    *,
    history: int = 6,
    employee_ids: list[int] | None = None,
) -> MonthOut:
    first, last = month_bounds(year, month)
    employees = await employees_for_period(session, first, last)
    if employee_ids is not None:
        employees = [employee for employee in employees if employee.id in employee_ids]
    ids = [e.id for e in employees]
    rules = await settings_at(session, settings, first)
    conditions = await terms_at(session, ids, first)
    cells = await load_cells(session, settings, first, last, ids)
    days = list(date_range(first, last))

    rows: list[MonthRow] = []
    deviations: list[Deviation] = []
    for e in employees:
        ecells = [cells[(e.id, d)] for d in days]
        summary = summarize(e, ecells, rules, conditions.get(e.id))
        late_days = [
            LateDay(
                date=c.day,
                late_sec=c.result.late,
                plan_start=(
                    c.no_show.intervals[0][0]
                    if c.no_show and "no_show_confirmed" in c.result.flags
                    else c.result.plan.start or 0
                    if c.result.plan
                    else 0
                ),
                fact_start=c.result.arrival_start,
                no_show="no_show_confirmed" in c.result.flags,
            )
            for c in ecells
            if c.result.late
        ]
        rows.append(
            MonthRow(
                employee=employee_out(e, conditions.get(e.id)),
                summary=await adapt(session, e.id, first, summary_out(summary)),
                late_days=late_days,
                weeks=_weeks(ecells),
            )
        )
        for c in ecells:
            r = c.result
            for kind, value in (
                ("late", r.late),
                ("early_leave", r.early_leave),
                ("undertime", r.undertime),
            ):
                if value:
                    deviations.append(
                        Deviation(employee=brief(e), date=c.day, kind=kind, value_sec=value)
                    )
            if r.state is DayState.MISSING:
                deviations.append(
                    Deviation(employee=brief(e), date=c.day, kind="missing_daily", value_sec=None)
                )
    deviations.sort(key=lambda d: (d.value_sec is None, -(d.value_sec or 0), d.date))

    history_points: list[MonthHistoryPoint] = []
    y, m = year, month
    months: list[tuple[int, int]] = []
    for _ in range(history):
        months.append((y, m))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    first_data = await session.scalar(
        select(func.min(Daily.work_date)).where(Daily.retracted_at.is_(None))
    )
    for hy, hm_ in reversed(months):
        if (
            first_data
            and (hy, hm_) < (first_data.year, first_data.month)
            and (hy, hm_)
            != (
                year,
                month,
            )
        ):
            continue
        if (hy, hm_) == (year, month):
            summaries = [r.summary for r in rows]
        else:
            hf, hl = month_bounds(hy, hm_)
            hemployees = await employees_for_period(session, hf, hl)
            if employee_ids is not None:
                hemployees = [employee for employee in hemployees if employee.id in employee_ids]
            hconditions = await terms_at(session, [e.id for e in hemployees], hf)
            hrules = await settings_at(session, settings, hf)
            hcells = await load_cells(session, settings, hf, hl, [e.id for e in hemployees])
            summaries = [
                await adapt(
                    session,
                    e.id,
                    hf,
                    summary_out(
                        summarize(
                            e,
                            [hcells[(e.id, d)] for d in date_range(hf, hl)],
                            hrules,
                            hconditions.get(e.id),
                        )
                    ),
                )
                for e in hemployees
            ]
        history_points.append(
            MonthHistoryPoint(
                year=hy,
                month=hm_,
                label=f"{MONTHS[hm_ - 1][:3]} {str(hy)[2:]}",
                worked_sec=sum(s.worked_sec for s in summaries),
                result_sec=sum(s.result_sec for s in summaries),
                total_sec=sum(s.total_sec for s in summaries),
                penalty_sec=sum(s.penalty_sec for s in summaries),
                norm_sec=sum(s.norm_sec for s in summaries),
            )
        )

    return MonthOut(
        year=year,
        month=month,
        label=month_label(year, month),
        first_day=first,
        last_day=last,
        rows=rows,
        scale=scale_out(rules),
        history=history_points,
        deviations=deviations[:20],
        complete=today_local(settings) > last,
        highlights=await highlights_for(
            session,
            settings,
            cells.values(),
            {e.id: brief(e) for e in employees},
            today_local(settings),
        ),
    )


# --- сегодня -------------------------------------------------------------------------------


def _presence(cell: DayCell, now_sec: int) -> str:
    if "no_show_confirmed" in cell.result.flags:
        return "absent"
    status = cell.result.status
    if status is StatusKind.OFF:
        return "off"
    if status is not None and status.cancels_plan:
        return "absent"
    plan = cell.result.plan
    if cell.result.state is DayState.OFF or (plan and plan.kind is PlanDayKind.OFF):
        return "off"
    if plan is None or not plan.has_time or cell.result.planned is None:
        return "remote" if status is StatusKind.REMOTE else "no_plan"
    assert plan.start is not None
    assert plan.end_abs is not None
    if now_sec < plan.start:
        return "expected_later"
    if now_sec < plan.end_abs:
        return "remote" if status is StatusKind.REMOTE else "on_site"
    return "left"


def feed_summary(row: ParseResultRow) -> str:
    data = row.data or {}
    if row.status.value == "failed":
        first = next((i["message"] for i in row.issues if i["severity"] == "error"), "не разобрано")
        return f"Не разобрано: {first[0].lower()}{first[1:]}"
    if row.kind is MessageKind.DAILY and data:
        d = date.fromisoformat(data["work_date"])
        spans = "; ".join(f"{format_seconds(a)}–{format_seconds(b)}" for a, b in data["intervals"])
        eff = f", e {data['efficiency']}%" if data.get("efficiency") is not None else ""
        return f"Дейлик за {d.day} {MONTHS_GENITIVE[d.month - 1]}: {spans}{eff}"
    if row.kind is MessageKind.SCHEDULE and data:
        return f"Расписание на {data['iso_week']} неделю"
    return "Сообщение"


async def feed(
    session: AsyncSession, limit: int = 20, kind: MessageKind | None = None
) -> list[FeedItem]:
    rows = await session.execute(
        select(ParseResultRow, RawMessageVersion, RawMessage)
        .join(RawMessageVersion, ParseResultRow.message_version_id == RawMessageVersion.id)
        .join(RawMessage, RawMessageVersion.raw_message_id == RawMessage.id)
        .where(ParseResultRow.is_latest, ParseResultRow.kind != MessageKind.UNKNOWN)
        .where(ParseResultRow.kind == kind if kind is not None else true())
        .order_by(
            func.coalesce(RawMessageVersion.edited_at, RawMessage.sent_at).desc(),
            ParseResultRow.id.desc(),
        )
        .limit(limit)
        .options(selectinload(ParseResultRow.employee))
    )
    return [
        FeedItem(
            id=pr.id,
            at=ver.edited_at or raw.sent_at,
            kind=pr.kind,
            status=pr.status,
            resolution=pr.resolution,
            employee=brief(pr.employee) if pr.employee else None,
            author_name=raw.author_name,
            summary=feed_summary(pr),
            edited=ver.version > 1,
            raw_message_id=raw.id,
        )
        for pr, ver, raw in rows
    ]


async def today_report(
    session: AsyncSession, settings: AppSettings, day: date | None = None
) -> TodayOut:
    now_local = clock.now().astimezone(settings.tz)
    day = day or now_local.date()
    now_sec = (
        now_local.hour * 3600 + now_local.minute * 60
        if day == now_local.date()
        else (86400 if day < now_local.date() else 0)
    )
    employees = (
        await active_employees(session)
        if day >= now_local.date()
        else await employees_for_period(session, day, day)
    )
    ids = [e.id for e in employees]
    week_start = day - timedelta(days=day.weekday())
    cells = await load_cells(session, settings, week_start, week_start + timedelta(days=6), ids)

    rows = []
    counts: dict[str, int] = defaultdict(int)
    for e in employees:
        cell = cells[(e.id, day)]
        presence = _presence(cell, now_sec)
        awaiting_daily = bool(
            cell.result.planned
            and cell.daily is None
            and "no_show_confirmed" not in cell.result.flags
        )
        overdue = awaiting_daily and (
            presence == "left" or (cell.result.state is DayState.PENDING and day < now_local.date())
        )
        rows.append(
            TodayRow(
                employee=brief(e),
                cell=cell_out(cell),
                presence=presence,
                daily_overdue=overdue,
                tasks=[t.text for t in cell.latest_plan.tasks] if cell.latest_plan else [],
            )
        )
        counts[presence] += 1
        counts["planned"] += 1 if cell.result.planned else 0
        counts["dailies"] += 1 if cell.daily else 0
        counts["late"] += 1 if cell.result.late else 0
        counts["awaiting_daily"] += int(awaiting_daily)
    counts["total"] = len(employees)
    worked = sum(cells[(e.id, day)].result.worked or 0 for e in employees)
    pulse = [
        day_totals(d, [cells[(e.id, d)] for e in employees])
        for d in date_range(week_start, week_start + timedelta(days=6))
    ]
    return TodayOut(
        date=day,
        now_sec=now_sec,
        rows=rows,
        counts=dict(counts),
        worked_sec=worked,
        feed=await feed(session, kind=MessageKind.SCHEDULE),
        week_pulse=pulse,
    )


# --- сотрудник -----------------------------------------------------------------------------


def _streaks(cells: Sequence[DayCell]) -> Streaks:
    on_time = best = 0
    for c in cells:
        if "no_show_confirmed" in c.result.flags:
            on_time = 0
            continue
        if c.result.state is not DayState.WORKED:
            continue
        on_time = 0 if c.result.late else on_time + 1
        best = max(best, on_time)
    dailies = 0
    for c in reversed(cells):
        if c.result.state is DayState.WORKED:
            dailies += 1
        elif c.result.state is DayState.MISSING or "no_show_confirmed" in c.result.flags:
            break
    return Streaks(current_on_time=on_time, best_on_time=best, current_dailies=dailies)


async def employee_report(
    session: AsyncSession,
    settings: AppSettings,
    employee: Employee,
    start: date | None = None,
    end: date | None = None,
) -> EmployeeDetailOut:
    today = today_local(settings)
    end = end or today
    # По умолчанию показываем текущий календарный месяц до выбранной даты.
    start = start or end.replace(day=1)
    summary_day = start if (start.year, start.month) == (end.year, end.month) else today
    month_first, month_last = month_bounds(summary_day.year, summary_day.month)
    lo, hi = min(start, month_first), max(end, month_last)
    all_cells = await load_cells(session, settings, lo, hi, [employee.id])
    cells = [all_cells[(employee.id, d)] for d in date_range(start, end)]
    month_cells = [all_cells[(employee.id, d)] for d in date_range(month_first, month_last)]
    conditions = await terms_at(session, [employee.id], month_first)
    month_rules = await settings_at(session, settings, month_first)
    current_summary = summarize(employee, month_cells, month_rules, conditions.get(employee.id))
    future_statuses = list(
        await session.scalars(
            select(DayStatus)
            .where(
                DayStatus.employee_id == employee.id,
                DayStatus.date >= today,
                DayStatus.date <= today + timedelta(days=366),
                DayStatus.retracted_at.is_(None),
                DayStatus.kind.in_(
                    [
                        StatusKind.VACATION,
                        StatusKind.BUSINESS_TRIP,
                        StatusKind.SICK,
                        StatusKind.DAYOFF,
                        StatusKind.ABSENT,
                    ]
                ),
            )
            .order_by(DayStatus.date)
        )
    )
    upcoming = None
    if future_statuses:
        first_absence = future_statuses[0]
        last_absence = first_absence.date
        for following in future_statuses[1:]:
            if following.kind != first_absence.kind or following.date != last_absence + timedelta(
                days=1
            ):
                break
            last_absence = following.date
        upcoming = UpcomingAbsenceOut(
            start=first_absence.date,
            end=last_absence,
            kind=first_absence.kind.value,
            label=STATUS_LABELS[first_absence.kind],
            note=first_absence.note,
        )

    arrivals = [c.result.arrival_start for c in cells if c.result.arrival_start is not None]
    late_minutes = [
        (c.result.arrival_start - c.result.plan.start) // 60
        for c in cells
        if c.result.arrival_start is not None
        and c.result.plan
        and c.result.plan.start is not None
        and c.result.planned
    ]

    tasks_by_week: dict[tuple[int, int], WeekTasks] = {}
    for c in cells:
        iso = c.day.isocalendar()
        wt = tasks_by_week.setdefault(
            (iso.year, iso.week),
            WeekTasks(
                iso_year=iso.year,
                iso_week=iso.week,
                label=week_label(iso.week),
                planned=[t.text for t in c.latest_plan.tasks] if c.latest_plan else [],
                done=[],
            ),
        )
        if not wt.planned and c.latest_plan:
            wt.planned = [t.text for t in c.latest_plan.tasks]
        if c.daily and c.daily.tasks:
            wt.done.append((c.day, [t.text for t in c.daily.tasks]))

    notes: list[NoteItem] = []
    for c in cells:
        if c.plan_day and c.plan_day.note:
            notes.append(NoteItem(date=c.day, kind="plan_note", text=c.plan_day.note))
        if c.status:
            notes.append(
                NoteItem(
                    date=c.day,
                    kind="status",
                    text=c.status.note or STATUS_LABELS[c.status.kind],
                    status=c.status.kind,
                )
            )

    identities = await session.scalars(
        select(TelegramIdentity)
        .where(TelegramIdentity.employee_id == employee.id)
        .options(
            selectinload(TelegramIdentity.employee),
            selectinload(TelegramIdentity.suggested_employee),
        )
    )
    return EmployeeDetailOut(
        employee=employee_out(employee, conditions.get(employee.id)),
        upcoming_absence=upcoming,
        identities=[IdentityOut.model_validate(i) for i in identities],
        start=start,
        end=end,
        days=[cell_out(c) for c in cells],
        totals=totals(cells),
        avg_start_sec=sum(arrivals) // len(arrivals) if arrivals else None,
        arrivals=arrivals,
        late_minutes=late_minutes,
        streaks=_streaks(cells),
        weeks=_weeks(cells),
        tasks=sorted(tasks_by_week.values(), key=lambda w: (w.iso_year, w.iso_week), reverse=True),
        notes=sorted(notes, key=lambda n: n.date, reverse=True),
        month=await adapt(session, employee.id, month_first, summary_out(current_summary)),
    )


# --- планы ---------------------------------------------------------------------------------


def plan_version_out(plan: SchedulePlan, stated: datetime | None = None) -> PlanVersionOut:
    return PlanVersionOut(
        id=plan.id,
        version=plan.version,
        created_at=plan.created_at,
        stated_at=plan.created_at if plan.source is Source.MANUAL else stated,
        source_message_version=plan.source_version.version if plan.source_version else None,
        source=plan.source,
        created_by=plan.created_by,
        edited=plan.edited,
        retracted=plan.retracted_at is not None,
        days=[(d.date, plan_out(d)) for d in plan.days],
        tasks=[t.text for t in plan.tasks],
        message_version_id=plan.source_version_id,
        raw_message_id=plan.source_version.raw_message_id if plan.source_version else None,
    )


async def plans_report(
    session: AsyncSession, settings: AppSettings, iso_year: int, iso_week: int
) -> PlansOut:
    start = iso_week_start(iso_year, iso_week)
    days = list(date_range(start, start + timedelta(days=6)))
    employees = await employees_for_period(session, days[0], days[-1])
    plans = await session.scalars(
        select(SchedulePlan)
        .where(SchedulePlan.iso_year == iso_year, SchedulePlan.iso_week == iso_week)
        .order_by(SchedulePlan.employee_id, SchedulePlan.version)
        .options(
            selectinload(SchedulePlan.days),
            selectinload(SchedulePlan.tasks),
            selectinload(SchedulePlan.source_version),
        )
    )
    by_emp: dict[int, list[SchedulePlan]] = defaultdict(list)
    for p in plans:
        by_emp[p.employee_id].append(p)
    from teamtime.services.facts import message_times

    times = await message_times(session, [p for versions in by_emp.values() for p in versions])
    cells = await load_cells(session, settings, days[0], days[-1], [e.id for e in employees])
    from teamtime.services.history import calculation_versions, settings_on

    rules = await calculation_versions(session, days[-1])
    required_days = [
        day
        for day in days
        if day.weekday() not in settings_on(settings, rules, day).weekly_off
        and day not in settings_on(settings, rules, day).holidays
    ]

    rows = []
    for e in employees:
        versions = by_emp.get(e.id, [])
        current = next((p for p in reversed(versions) if p.retracted_at is None), None)
        ecells = [cells[(e.id, d)] for d in days]
        rows.append(
            PlanRow(
                employee=brief(e),
                current=plan_version_out(
                    current,
                    times.get(current.source_version_id) if current.source_version_id else None,
                )
                if current
                else None,
                versions=[
                    plan_version_out(
                        p, times.get(p.source_version_id) if p.source_version_id else None
                    )
                    for p in versions
                ],
                done_tasks=[t.text for c in ecells if c.daily for t in c.daily.tasks],
                days_with_daily=sum(1 for c in ecells if c.daily),
                days_planned=sum(1 for c in ecells if c.result.planned),
            )
        )
    return PlansOut(
        iso_year=iso_year,
        iso_week=iso_week,
        label=week_label(iso_week),
        week_start=start,
        days=days,
        rows=rows,
        required_days=required_days,
    )


async def pending_inbox_count(session: AsyncSession) -> int:
    return (
        await session.scalar(
            select(func.count())
            .select_from(ParseResultRow)
            .where(ParseResultRow.is_latest, ParseResultRow.resolution == Resolution.PENDING)
        )
        or 0
    )
