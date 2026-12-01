"""Ручные правки админа и сотрудника (через бота). Каждая правка — новая версия + аудит.

Исходные сообщения не трогаются: правка создаёт версию с ``source = manual``, а прошлая
версия остаётся в истории.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import partial
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from teamtime.calc import StatusKind
from teamtime.calc.month import KOPECK
from teamtime.core import clock
from teamtime.db.models import (
    Daily,
    DailyInterval,
    DailyTask,
    DayStatus,
    Employee,
    ParseResultRow,
    PlanDay,
    RawMessage,
    RawMessageVersion,
    Resolution,
    SchedulePlan,
    Source,
    SprintTask,
    TelegramIdentity,
)
from teamtime.parsing import (
    Interval,
    MessageKind,
    ParseStatus,
    PlanDayKind,
    parse_schedule,
    person_key,
)
from teamtime.parsing.schedule import NAME_RE
from teamtime.services import audit, events
from teamtime.services.facts import current_dailies, current_plans
from teamtime.services.ingest import (
    IngestOutcome,
    StaleScheduleAssignmentError,
    interpret,
    next_plan_version,
    next_version,
    retract_derived,
    write_version,
)
from teamtime.services.matching import employee_by_person
from teamtime.services.serialize import result_to_json
from teamtime.services.settings import AppSettings


class EditError(ValueError):
    """Ошибка правки, текст показывается пользователю."""


class StaleInboxError(EditError):
    """Инбокс изменился после открытия карточки."""


class _Keep:
    """Маркер «оставить как в текущей версии»."""


KEEP = _Keep()


def _daily_snapshot(d: Daily | None) -> dict[str, Any] | None:
    if d is None:
        return None
    return {
        "version": d.version,
        "intervals": [[i.start_sec, i.end_sec] for i in d.intervals],
        "efficiency": d.efficiency,
        "interval_efficiencies": [i.efficiency for i in d.intervals],
        "tasks": [t.text for t in d.tasks],
    }


def _check_intervals(intervals: list[tuple[int, int]]) -> list[Interval]:
    if not intervals:
        raise EditError("Нужен хотя бы один интервал")
    result = []
    for a, b in intervals:
        if not (0 <= a < 86400 and 0 <= b <= 86400):
            raise EditError("Время должно быть в пределах суток")
        if a == b:
            raise EditError("Интервал нулевой длины")
        result.append(Interval(a, b))
    return result


async def current_daily(session: AsyncSession, employee_id: int, day: date) -> Daily | None:
    found = await current_dailies(session, day, day, [employee_id])
    return found[0] if found else None


async def set_daily(
    session: AsyncSession,
    *,
    employee_id: int,
    work_date: date,
    intervals: list[tuple[int, int]] | None = None,
    efficiency: int | _Keep | None = KEEP,
    tasks: list[str] | None = None,
    actor: str,
    reason: str = "",
    parse_result_id: int | None = None,
    interval_efficiencies: list[int | None] | None = None,
) -> Daily:
    """Новая ручная версия дейлика. Не переданные поля берутся из текущей версии."""
    previous = await current_daily(session, employee_id, work_date)
    if intervals is None and isinstance(efficiency, _Keep) and previous is not None:
        interval_efficiencies = [i.efficiency for i in previous.intervals]
    if intervals is None:
        if previous is None:
            raise EditError("Дейлика за этот день нет: укажите интервалы")
        intervals = [(i.start_sec, i.end_sec) for i in previous.intervals]
    checked = _check_intervals(intervals)
    if interval_efficiencies is not None and (
        len(interval_efficiencies) != len(checked)
        or any(e is not None and not 0 <= e <= 100 for e in interval_efficiencies)
    ):
        raise EditError("Укажите эффективность 0–100% для каждого интервала")
    if isinstance(efficiency, _Keep):
        efficiency = previous.efficiency if previous else None
    if efficiency is not None and not 0 <= efficiency <= 100:
        raise EditError("Эффективность — от 0 до 100%")
    if tasks is None:
        tasks = [t.text for t in previous.tasks] if previous else []

    daily = Daily(
        employee_id=employee_id,
        work_date=work_date,
        version=await next_version(
            session, Daily, Daily.employee_id == employee_id, Daily.work_date == work_date
        ),
        efficiency=efficiency,
        source=Source.MANUAL,
        source_version_id=previous.source_version_id if previous else None,
        parse_result_id=parse_result_id or (previous.parse_result_id if previous else None),
        created_by=actor,
        sent_at=previous.sent_at if previous else None,
        intervals=[
            DailyInterval(
                position=n,
                start_sec=i.start,
                end_sec=i.end,
                efficiency=interval_efficiencies[n] if interval_efficiencies else None,
            )
            for n, i in enumerate(checked)
        ],
        tasks=[DailyTask(position=n, text=t) for n, t in enumerate(tasks)],
    )
    session.add(daily)
    await session.flush()
    await audit.record(
        session,
        actor=actor,
        action="daily.set",
        entity_type="daily",
        entity_id=daily.id,
        employee_id=employee_id,
        before=_daily_snapshot(previous),
        after={"date": work_date.isoformat(), **(_daily_snapshot(daily) or {})},
        reason=reason,
    )
    await events.notify(
        session,
        "daily.changed",
        employee_id=employee_id,
        dates=[work_date.isoformat()],
        actor=actor,
    )
    return daily


async def retract_daily(
    session: AsyncSession, *, employee_id: int, work_date: date, actor: str, reason: str = ""
) -> None:
    previous = await current_daily(session, employee_id, work_date)
    if previous is None:
        raise EditError("Дейлика за этот день нет")
    # Все действующие версии, а не только последнюю: иначе после отзыва ручной правки
    # таблица откатилась бы к дейлику из Telegram, и факт дня остался бы на месте.
    now = clock.now()
    for daily in await session.scalars(
        select(Daily).where(
            Daily.employee_id == employee_id,
            Daily.work_date == work_date,
            Daily.retracted_at.is_(None),
        )
    ):
        daily.retracted_at = now
    await audit.record(
        session, actor=actor, action="daily.retract", entity_type="daily", entity_id=previous.id,
        employee_id=employee_id, before=_daily_snapshot(previous), after=None, reason=reason,
    )  # fmt: skip
    await events.notify(
        session, "daily.changed", employee_id=employee_id, dates=[work_date.isoformat()]
    )


async def set_plan_day(
    session: AsyncSession,
    *,
    employee_id: int,
    day: date,
    kind: PlanDayKind | None,
    intervals: list[tuple[int, int]] | None = None,
    note: str | None = None,
    actor: str,
    reason: str = "",
    fix_parse_id: int | None = None,
) -> SchedulePlan:
    """Новая ручная версия плана недели, где изменён один день. ``kind=None`` убирает день."""
    return await write_version(
        session,
        partial(
            _set_plan_day,
            session,
            employee_id,
            day,
            kind,
            intervals,
            note,
            actor,
            reason,
            fix_parse_id,
        ),
        constraint_name="employee_week_version",
    )


async def _set_plan_day(
    session: AsyncSession,
    employee_id: int,
    day: date,
    kind: PlanDayKind | None,
    intervals: list[tuple[int, int]] | None,
    note: str | None,
    actor: str,
    reason: str,
    fix_parse_id: int | None,
) -> SchedulePlan:
    from teamtime.services.facts import load_cells
    from teamtime.services.settings import load_settings

    # Личная правка бота и разбор сообщения сначала блокируют запись инбокса,
    # затем создают версию плана недели.
    fixed = await _lock_current_parse(session, fix_parse_id) if fix_parse_id is not None else None
    week_start = day - timedelta(days=day.weekday())
    iso = week_start.isocalendar()
    plan_version = await next_plan_version(session, employee_id, week_start)
    plans = await current_plans(session, week_start, week_start + timedelta(days=6), [employee_id])
    previous = next((p for p in plans if p.week_start == week_start), None)
    cells = await load_cells(
        session,
        await load_settings(session),
        week_start,
        week_start + timedelta(days=6),
        [employee_id],
    )

    checked: list[Interval] = []
    if kind is PlanDayKind.WORK:
        checked = _check_intervals(intervals or [])

    def copy_day(d: PlanDay) -> PlanDay:
        return PlanDay(
            date=d.date, kind=d.kind, start_sec=d.start_sec, end_sec=d.end_sec,
            planned_sec=d.planned_sec, intervals=list(d.intervals), note=d.note,
            note_has_time=d.note_has_time, raw_line=d.raw_line,
        )  # fmt: skip

    # Ручная правка одного дня не одобряет поздние изменения остальных дней недели.
    days = [
        copy_day(cell.plan_day)
        for cell in cells.values()
        if cell.day != day and cell.plan_day is not None
    ]
    if kind is not None:
        days.append(
            PlanDay(
                date=day,
                kind=kind,
                start_sec=checked[0].start if checked else None,
                end_sec=checked[-1].end if checked else None,
                planned_sec=sum(i.duration for i in checked) if checked else None,
                intervals=[[i.start, i.end] for i in checked],
                note=note,
                note_has_time=False,
                raw_line="",
            )
        )
    days.sort(key=lambda d: d.date)
    plan = SchedulePlan(
        employee_id=employee_id,
        iso_year=iso.year,
        iso_week=iso.week,
        week_start=week_start,
        sprint_start=previous.sprint_start if previous else week_start,
        sprint_end=previous.sprint_end if previous else week_start + timedelta(days=5),
        version=plan_version,
        source=Source.MANUAL,
        source_version_id=previous.source_version_id if previous else None,
        parse_result_id=previous.parse_result_id if previous else None,
        created_by=actor,
        days=days,
        tasks=[
            SprintTask(position=t.position, text=t.text)
            for t in (previous.tasks if previous else [])
        ],
    )
    session.add(plan)
    await session.flush()
    before_day = cells[(employee_id, day)].plan_day
    await audit.record(
        session,
        actor=actor,
        action="plan_day.set",
        entity_type="schedule_plan",
        entity_id=plan.id,
        employee_id=employee_id,
        before={
            "date": day.isoformat(),
            "kind": before_day.kind.value,
            "intervals": before_day.intervals,
            "note": before_day.note,
        }
        if before_day
        else None,
        after={
            "date": day.isoformat(),
            "kind": kind.value if kind else None,
            "intervals": [[i.start, i.end] for i in checked],
            "note": note,
        },
        reason=reason,
    )
    await events.notify(session, "plan.changed", employee_id=employee_id, dates=[day.isoformat()])
    if fixed is not None:
        await _resolve_parse(session, fixed, Resolution.FIXED, actor=actor)
    return plan


async def set_status(
    session: AsyncSession,
    *,
    employee_id: int,
    day: date,
    kind: StatusKind | None,
    note: str = "",
    actor: str,
    reason: str = "",
) -> DayStatus | None:
    """Поставить или снять статус дня. Прошлый статус отзывается, история остаётся."""
    previous = await session.scalar(
        select(DayStatus).where(
            DayStatus.employee_id == employee_id,
            DayStatus.date == day,
            DayStatus.retracted_at.is_(None),
        )
    )
    if previous is not None:
        previous.retracted_at = clock.now()
        await session.flush()
    status = None
    if kind is not None:
        status = DayStatus(
            employee_id=employee_id, date=day, kind=kind, note=note, created_by=actor
        )
        session.add(status)
        await session.flush()
    await audit.record(
        session,
        actor=actor,
        action="status.set" if kind else "status.clear",
        entity_type="day_status",
        entity_id=status.id if status else (previous.id if previous else ""),
        employee_id=employee_id,
        before={"date": day.isoformat(), "kind": previous.kind.value, "note": previous.note}
        if previous
        else None,
        after={"date": day.isoformat(), "kind": kind.value, "note": note} if kind else None,
        reason=reason,
    )
    await events.notify(session, "status.changed", employee_id=employee_id, dates=[day.isoformat()])
    return status


async def set_status_range(
    session: AsyncSession,
    *,
    employee_id: int,
    start: date,
    end: date,
    kind: StatusKind | None,
    note: str = "",
    actor: str,
    reason: str = "",
) -> int:
    if end < start:
        raise EditError("Конец периода раньше начала")
    if (end - start).days > 62:
        raise EditError("Период длиннее двух месяцев: разбейте на части")
    n = 0
    day = start
    while day <= end:
        await set_status(
            session,
            employee_id=employee_id,
            day=day,
            kind=kind,
            note=note,
            actor=actor,
            reason=reason,
        )
        day += timedelta(days=1)
        n += 1
    return n


# --- сотрудники ----------------------------------------------------------------------------


def short_name_key(short_name: str) -> str:
    m = NAME_RE.match(short_name.strip())
    if not m:
        raise EditError("Краткое имя должно быть как в расписании: «Иванов И.И.»")
    return person_key(m["surname"], m["i1"] + (m["i2"] or ""))


def _employee_snapshot(e: Employee) -> dict[str, Any]:
    return {
        "full_name": e.full_name,
        "short_name": e.short_name,
        "position": e.position,
        "department": e.department,
        "phone": e.phone,
        "about": e.about,
        "expertise": e.expertise,
        "help_with": e.help_with,
        "has_photo": bool(e.avatar_url),
        "monthly_norm_minutes": e.monthly_norm_minutes,
        "hourly_rate": str(e.hourly_rate),
        "fixed_salary": str(e.fixed_salary) if e.fixed_salary is not None else None,
        "color": e.color,
        "is_active": e.is_active,
    }


async def save_employee(
    session: AsyncSession, data: dict[str, Any], *, actor: str, employee: Employee | None = None
) -> Employee:
    from teamtime.services.history import default_effective_month, record_terms, salary_for
    from teamtime.services.settings import load_settings

    data = dict(data)
    effective_from = data.pop("terms_effective_from", None)
    salary = data.pop("fixed_salary", None)
    if "hourly_rate" in data:
        data["hourly_rate"] = Decimal(str(data["hourly_rate"])).quantize(
            KOPECK, rounding=ROUND_HALF_UP
        )
    edited_terms = {"monthly_norm_minutes", "hourly_rate"} & data.keys()
    if salary is not None:
        edited_terms.add("fixed_salary")
    key = short_name_key(data["short_name"])
    clash = await session.scalar(select(Employee).where(Employee.match_key == key))
    if clash is not None and (employee is None or clash.id != employee.id):
        raise EditError(f"Сотрудник с ключом «{data['short_name']}» уже есть: {clash.full_name}")
    before = _employee_snapshot(employee) if employee else None
    if employee is None:
        employee = Employee(match_key=key, **data)
        session.add(employee)
    else:
        employee.fixed_salary = salary_for(employee)
        for field, value in data.items():
            setattr(employee, field, value)
        employee.match_key = key
    await session.flush()
    employee.fixed_salary = salary.quantize(KOPECK) if salary is not None else salary_for(employee)
    try:
        await record_terms(
            session,
            employee,
            before,
            effective_from or default_effective_month(await load_settings(session)),
            actor,
            edited_terms=edited_terms,
        )
    except ValueError as exc:
        raise EditError(str(exc)) from exc
    await audit.record(
        session,
        actor=actor,
        action="employee.update" if before else "employee.create",
        entity_type="employee",
        entity_id=employee.id,
        employee_id=employee.id,
        before=before,
        after=_employee_snapshot(employee),
    )
    await events.notify(session, "employee.changed", employee_id=employee.id)
    return employee


@dataclass(slots=True)
class DeleteReport:
    dailies: int
    plans: int


async def delete_employee(session: AsyncSession, employee: Employee, *, actor: str) -> DeleteReport:
    """Удалить сотрудника вместе с его планами, дейликами и статусами дней.

    Исходные сообщения остаются: они неизменяемы. Привязанные аккаунты Telegram и разборы
    сообщений отвязываются (ON DELETE SET NULL), поэтому новые сообщения от этих людей снова
    попадут в инбокс. Удаляем одним запросом, чтобы каскады отработала сама база.
    """
    dailies = await session.scalar(
        select(func.count()).select_from(Daily).where(Daily.employee_id == employee.id)
    )
    plans = await session.scalar(
        select(func.count())
        .select_from(SchedulePlan)
        .where(SchedulePlan.employee_id == employee.id)
    )
    report = DeleteReport(dailies=dailies or 0, plans=plans or 0)
    await audit.record(
        session,
        actor=actor,
        action="employee.delete",
        entity_type="employee",
        entity_id=employee.id,
        before={**_employee_snapshot(employee), "dailies": report.dailies, "plans": report.plans},
    )
    employee_id = employee.id
    session.expunge(employee)
    await session.execute(delete(Employee).where(Employee.id == employee_id))
    await events.notify(session, "employee.changed", employee_id=employee_id)
    return report


# --- привязка аккаунтов и инбокс -----------------------------------------------------------


@dataclass(slots=True)
class ReprocessReport:
    reprocessed: int
    outcomes: list[IngestOutcome]


async def reprocess_author(
    session: AsyncSession, telegram_user_id: int, settings: AppSettings, *, actor: str
) -> ReprocessReport:
    """Переразобрать сообщения автора, ожидающие привязки сотрудника."""
    rows = await session.execute(
        select(RawMessage, RawMessageVersion)
        .join(RawMessageVersion, RawMessageVersion.raw_message_id == RawMessage.id)
        .join(ParseResultRow, ParseResultRow.message_version_id == RawMessageVersion.id)
        .where(
            RawMessage.author_tg_id == telegram_user_id,
            RawMessageVersion.version == RawMessage.latest_version,
            ParseResultRow.is_latest,
            ParseResultRow.employee_unresolved,
            ParseResultRow.resolution == Resolution.PENDING,
        )
        .order_by(RawMessage.sent_at)
    )
    outcomes = [
        await interpret(session, raw, ver, settings, actor=actor) for raw, ver in rows.all()
    ]
    return ReprocessReport(len(outcomes), outcomes)


async def link_identity(
    session: AsyncSession,
    identity_id: int,
    employee_id: int | None,
    settings: AppSettings,
    *,
    actor: str,
) -> ReprocessReport:
    identity = await session.scalar(
        select(TelegramIdentity).where(TelegramIdentity.id == identity_id).with_for_update()
    )
    if identity is None:
        raise EditError("Аккаунт не найден")
    if identity.removed_at is not None:
        raise EditError("Сначала восстановите удалённый аккаунт")
    if employee_id is not None and await session.get(Employee, employee_id) is None:
        raise EditError("Сотрудник не найден")
    before = {"employee_id": identity.employee_id}
    identity.employee_id = employee_id
    identity.linked_at = clock.now() if employee_id else None
    if employee_id:
        identity.suggested_employee_id = None
    await session.flush()
    await audit.record(
        session, actor=actor, action="identity.link", entity_type="telegram_identity",
        entity_id=identity.id, employee_id=employee_id, before=before,
        after={"employee_id": employee_id, "telegram_user_id": identity.telegram_user_id},
    )  # fmt: skip
    report = ReprocessReport(0, [])
    if employee_id:
        report = await reprocess_author(session, identity.telegram_user_id, settings, actor=actor)
    await events.notify(session, "identity.changed", employee_id=employee_id)
    return report


async def resolve_parse(
    session: AsyncSession, parse_id: int, resolution: Resolution, *, actor: str, reason: str = ""
) -> ParseResultRow:
    row = await _lock_current_parse(session, parse_id)
    return await _resolve_parse(session, row, resolution, actor=actor, reason=reason)


async def _lock_current_parse(session: AsyncSession, parse_id: int) -> ParseResultRow:
    row = await session.scalar(
        select(ParseResultRow)
        .where(ParseResultRow.id == parse_id, ParseResultRow.is_latest)
        .options(selectinload(ParseResultRow.version))
        .execution_options(populate_existing=True)
        .with_for_update(key_share=True)
    )
    if row is not None:
        return row
    if await session.get(ParseResultRow, parse_id) is not None:
        raise EditError("У сообщения уже есть новый разбор или правка. Обновите инбокс")
    raise EditError("Запись инбокса не найдена")


async def _resolve_parse(
    session: AsyncSession,
    row: ParseResultRow,
    resolution: Resolution,
    *,
    actor: str,
    reason: str = "",
) -> ParseResultRow:
    if resolution in {Resolution.ACCEPTED, Resolution.FIXED} and any(
        issue["code"] in {"posted_for_other", "schedule_person_mismatch"}
        or (row.kind is MessageKind.SCHEDULE and issue["code"] == "identity_not_linked")
        for issue in row.issues
    ):
        raise EditError(
            "Сначала проверьте привязку отправителя и ФИО, затем переразберите сообщение"
        )
    if row.kind is MessageKind.SCHEDULE:
        await _resolve_schedule(session, row, resolution)
    elif resolution is Resolution.IGNORED:
        raw = await session.get(RawMessage, row.version.raw_message_id)
        assert raw is not None
        await retract_derived(session, raw, keep_assigned_plans=True)
    before = {"resolution": row.resolution.value}
    row.resolution = resolution
    row.resolved_at = clock.now()
    await audit.record(
        session, actor=actor, action=f"inbox.{resolution.value}", entity_type="parse_result",
        entity_id=row.id, employee_id=row.employee_id, before=before,
        after={"resolution": resolution.value}, reason=reason,
    )  # fmt: skip
    await events.notify(session, "inbox.changed", parse_result_id=row.id)
    return row


async def assign_schedule(
    session: AsyncSession,
    parse_id: int,
    employee_id: int,
    settings: AppSettings,
    *,
    actor: str,
    reason: str,
) -> ParseResultRow:
    """Подтвердить адресата текущей версии расписания, отвергнутой из-за ФИО."""
    reason = reason.strip()
    if not reason:
        raise EditError("Укажите причину назначения расписания")
    raw = await session.scalar(
        select(RawMessage)
        .join(RawMessageVersion, RawMessageVersion.raw_message_id == RawMessage.id)
        .join(ParseResultRow, ParseResultRow.message_version_id == RawMessageVersion.id)
        .where(ParseResultRow.id == parse_id)
        .execution_options(populate_existing=True)
        .with_for_update(of=RawMessage, key_share=True)
    )
    if raw is None:
        raise EditError("Запись инбокса не найдена")
    row = await session.scalar(
        select(ParseResultRow)
        .where(ParseResultRow.id == parse_id, ParseResultRow.is_latest)
        .options(selectinload(ParseResultRow.version))
        .execution_options(populate_existing=True)
        .with_for_update(key_share=True)
    )
    if (
        row is None
        or row.resolution is not Resolution.PENDING
        or row.version.version != raw.latest_version
    ):
        raise StaleInboxError("Запись изменилась. Обновите инбокс")
    if (
        row.kind is not MessageKind.SCHEDULE
        or not row.employee_unresolved
        or not any(
            issue["code"] in {"posted_for_other", "schedule_person_mismatch"}
            for issue in row.issues
        )
    ):
        raise EditError("Назначение доступно только для расписания с несовпадением ФИО")
    result = parse_schedule(row.version.text, raw.sent_at, settings.tz)
    if (
        result.schedule is None
        or result.schedule.person is None
        or result.status is ParseStatus.FAILED
    ):
        raise EditError("Расписание содержит ошибки. Исправьте текст и переразберите сообщение")
    if result_to_json(result) != row.data:
        raise StaleInboxError("Текущий разбор отличается от показанного. Переразберите сообщение")
    employee = await session.get(Employee, employee_id)
    if employee is None or not employee.is_active:
        raise EditError("Выберите активного сотрудника")
    named = await employee_by_person(session, result.schedule.person)
    if named is not None and named.id != employee.id:
        raise EditError("Выберите сотрудника, чьё ФИО указано в расписании")
    version = row.version
    try:
        outcome = await interpret(
            session, raw, version, settings, actor=actor, schedule_assignee=employee
        )
    except StaleScheduleAssignmentError as exc:
        raise StaleInboxError(str(exc)) from exc
    assert outcome.parse_result_id is not None
    assigned = await session.get(ParseResultRow, outcome.parse_result_id)
    assert assigned is not None
    await audit.record(
        session,
        actor=actor,
        action="inbox.schedule_assign",
        entity_type="parse_result",
        entity_id=assigned.id,
        employee_id=employee.id,
        before={"parse_result_id": parse_id, "issues": [issue["code"] for issue in row.issues]},
        after={
            "employee_id": employee.id,
            "employee": employee.short_name,
            "raw_message_id": raw.id,
            "message_version": version.version,
            "author": raw.author_name,
            "resolution": assigned.resolution.value,
        },
        reason=reason,
    )
    return assigned


async def _resolve_schedule(
    session: AsyncSession, row: ParseResultRow, resolution: Resolution
) -> None:
    """Решение касается выбранной правки, а не всех расписаний исходного сообщения."""
    plans = list(
        await session.scalars(
            select(SchedulePlan).where(
                SchedulePlan.parse_result_id == row.id, SchedulePlan.source != Source.MANUAL
            )
        )
    )
    if resolution in {Resolution.ACCEPTED, Resolution.PENDING}:
        if not plans and resolution is Resolution.ACCEPTED:
            raise EditError("Расписание не разобрано. Исправьте сообщение и переразберите его")
        for plan in plans:
            plan.retracted_at = None
    elif resolution is Resolution.IGNORED:
        for plan in plans:
            plan.retracted_at = clock.now()
            previous = await session.scalar(
                select(SchedulePlan)
                .join(RawMessageVersion, SchedulePlan.source_version_id == RawMessageVersion.id)
                .join(ParseResultRow, SchedulePlan.parse_result_id == ParseResultRow.id)
                .where(
                    RawMessageVersion.raw_message_id == row.version.raw_message_id,
                    SchedulePlan.employee_id == plan.employee_id,
                    SchedulePlan.week_start == plan.week_start,
                    SchedulePlan.version < plan.version,
                    SchedulePlan.source_version_id != plan.source_version_id,
                    ParseResultRow.resolution != Resolution.IGNORED,
                    SchedulePlan.source != Source.MANUAL,
                )
                .order_by(SchedulePlan.version.desc())
                .limit(1)
            )
            if previous is not None:
                previous.retracted_at = None


async def resolve_daily_inbox(
    session: AsyncSession, employee_id: int, day: date, *, actor: str, reason: str = ""
) -> int:
    """Ручная правка дня закрывает ждущие дейлики сотрудника за этот день: данные уже верны."""
    rows = await session.scalars(
        select(ParseResultRow.id).where(
            ParseResultRow.is_latest.is_(True),
            ParseResultRow.kind == MessageKind.DAILY,
            ParseResultRow.resolution == Resolution.PENDING,
            ParseResultRow.employee_id == employee_id,
            ParseResultRow.data["work_date"].astext == day.isoformat(),
        )
    )
    ids = list(rows)
    for parse_id in ids:
        await resolve_parse(session, parse_id, Resolution.FIXED, actor=actor, reason=reason)
    return len(ids)


async def reparse(
    session: AsyncSession, parse_id: int, settings: AppSettings, *, actor: str
) -> IngestOutcome:
    raw = await session.scalar(
        select(RawMessage)
        .join(RawMessageVersion, RawMessageVersion.raw_message_id == RawMessage.id)
        .join(ParseResultRow, ParseResultRow.message_version_id == RawMessageVersion.id)
        .where(ParseResultRow.id == parse_id)
    )
    if raw is None:
        raise EditError("Запись не найдена")
    latest = await session.scalar(
        select(RawMessageVersion).where(
            RawMessageVersion.raw_message_id == raw.id,
            RawMessageVersion.version == raw.latest_version,
        )
    )
    assert latest is not None
    return await interpret(session, raw, latest, settings, actor=actor)


async def reparse_pending(session: AsyncSession, settings: AppSettings, *, actor: str) -> int:
    """Переразобрать всё, что ждёт решения. Возвращает, сколько записей ушло из инбокса."""
    ids = list(
        await session.scalars(
            select(ParseResultRow.id).where(
                ParseResultRow.is_latest,
                ParseResultRow.kind != MessageKind.UNKNOWN,
                ParseResultRow.resolution == Resolution.PENDING,
            )
        )
    )
    left = 0
    for parse_id in ids:
        outcome = await reparse(session, parse_id, settings, actor=actor)
        if not outcome.needs_attention:
            left += 1
    await audit.record(
        session,
        actor=actor,
        action="inbox.reparse_all",
        entity_type="inbox",
        entity_id=0,
        after={"total": len(ids), "resolved": left},
    )
    await events.notify(session, "inbox.changed")
    return left
