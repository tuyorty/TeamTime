"""Приём сообщения: сохранить исходник, разобрать, сопоставить сотрудника, создать версии.

Одна точка входа для бота, импорта истории и демо-эмулятора. Идемпотентно по
``(chat_id, message_id)``: повтор того же текста ничего не меняет, новый текст — это правка.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import partial
from typing import Any

from asyncpg import UniqueViolationError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from teamtime.core import clock
from teamtime.core.logging import get_logger
from teamtime.db.models import (
    BotChat,
    Daily,
    DailyInterval,
    DailyTask,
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
    TopicBinding,
    TopicKind,
)
from teamtime.parsing import (
    PARSER_VERSION,
    Issue,
    MessageKind,
    ParseResult,
    ParseStatus,
    Severity,
    detect_kind,
    parse_message,
)
from teamtime.parsing.schedule import WEEKDAY_SHORT
from teamtime.parsing.types import ScheduleData
from teamtime.services import events
from teamtime.services.facts import (
    approved_plans,
    change_deadline,
    message_times,
    plan_history,
    plan_in_force,
    stated_at,
)
from teamtime.services.matching import (
    candidates_by_surname,
    employee_by_person,
    upsert_identity,
)
from teamtime.services.serialize import issue_to_json, result_to_json
from teamtime.services.settings import AppSettings, load_settings

log = get_logger(__name__)

TOPIC_TO_KIND = {TopicKind.SCHEDULE: MessageKind.SCHEDULE, TopicKind.DAILY: MessageKind.DAILY}
SCHEDULE_ASSIGNMENT = "schedule_admin_assigned"
DUPLICATE_DAILY = "duplicate_daily"


class StaleScheduleAssignmentError(ValueError):
    """У сотрудника уже есть более свежий план на эту неделю."""


def assigned_by_admin(row: ParseResultRow) -> bool:
    return any(issue["code"] == SCHEDULE_ASSIGNMENT for issue in row.issues)


@dataclass(frozen=True, slots=True)
class IncomingMessage:
    chat_id: int
    message_id: int
    text: str
    sent_at: datetime
    thread_id: int | None = None
    author_id: int | None = None
    author_name: str = ""
    author_username: str | None = None
    edited_at: datetime | None = None
    source: Source = Source.TELEGRAM
    chat_title: str = ""
    is_forum: bool = False
    topic_hint: MessageKind | None = None
    """Тип темы, если привязки нет (импорт: тема узнаётся по названию)."""


@dataclass(slots=True)
class IngestOutcome:
    skipped: str | None = None
    """Причина, по которой сообщение не сохранено (не наша тема и не похоже на шаблон)."""
    kind: MessageKind = MessageKind.UNKNOWN
    status: ParseStatus | None = None
    raw_message_id: int | None = None
    parse_result_id: int | None = None
    employee_id: int | None = None
    employee_name: str | None = None
    employee_unresolved: bool = False
    is_edit: bool = False
    changed: bool = True
    issues: list[Issue] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)
    dates: list[date] = field(default_factory=list)

    @property
    def needs_attention(self) -> bool:
        return self.kind is not MessageKind.UNKNOWN and (
            self.status is not ParseStatus.OK or self.employee_unresolved
        )

    @property
    def problems(self) -> list[Issue]:
        return [i for i in self.issues if i.severity is not Severity.INFO]


async def topic_binding(
    session: AsyncSession, chat_id: int, thread_id: int | None
) -> TopicBinding | None:
    return await session.scalar(
        select(TopicBinding).where(
            TopicBinding.chat_id == chat_id,
            TopicBinding.thread_id.is_(None)
            if thread_id is None
            else TopicBinding.thread_id == thread_id,
        )
    )


async def ingest(
    session: AsyncSession, msg: IncomingMessage, settings: AppSettings | None = None
) -> IngestOutcome:
    settings = settings or await load_settings(session)
    # Бот публичный: добавить его в свою группу может кто угодно. Из Telegram принимаем
    # только чаты, которые админ разрешил на сайте; импорт и эмулятор запускает сам админ.
    if msg.source is Source.TELEGRAM and not await chat_approved(session, msg.chat_id):
        return IngestOutcome(skipped="chat_not_approved")
    if msg.author_id is not None:
        removed = await session.scalar(
            select(TelegramIdentity.removed_at)
            .where(TelegramIdentity.telegram_user_id == msg.author_id)
            .with_for_update()
        )
        if removed is not None:
            return IngestOutcome(skipped="author_removed")
    binding = await topic_binding(session, msg.chat_id, msg.thread_id)
    hint = TOPIC_TO_KIND.get(binding.kind) if binding else msg.topic_hint

    raw = await session.scalar(
        select(RawMessage).where(
            RawMessage.chat_id == msg.chat_id, RawMessage.message_id == msg.message_id
        )
    )
    is_edit = msg.edited_at is not None
    if raw is None:
        if hint is None and detect_kind(msg.text) is MessageKind.UNKNOWN:
            return IngestOutcome(skipped="not_relevant")
        await _ensure_chat(session, msg)
        raw = RawMessage(
            chat_id=msg.chat_id,
            message_id=msg.message_id,
            thread_id=msg.thread_id,
            author_tg_id=msg.author_id,
            author_name=msg.author_name,
            sent_at=msg.sent_at,
            source=msg.source,
            latest_version=1,
        )
        session.add(raw)
        await session.flush()
        version = RawMessageVersion(
            raw_message_id=raw.id, version=1, text=msg.text, edited_at=msg.edited_at
        )
        session.add(version)
    else:
        latest = await session.scalar(
            select(RawMessageVersion).where(
                RawMessageVersion.raw_message_id == raw.id,
                RawMessageVersion.version == raw.latest_version,
            )
        )
        if latest is not None and latest.text == msg.text:
            return await _replay_outcome(session, raw)
        is_edit = True
        raw.latest_version += 1
        version = RawMessageVersion(
            raw_message_id=raw.id,
            version=raw.latest_version,
            text=msg.text,
            edited_at=msg.edited_at or clock.now(),
        )
        session.add(version)
    await session.flush()

    identity = None
    if msg.author_id is not None:
        identity = await upsert_identity(
            session, msg.author_id, msg.author_name, msg.author_username, msg.sent_at
        )
    outcome = await interpret(
        session,
        raw,
        version,
        settings,
        identity=identity,
        hint=hint,
        check_duplicate_daily=msg.source in {Source.TELEGRAM, Source.DEMO},
    )
    outcome.is_edit = is_edit
    log.info(
        "message.ingested",
        chat_id=msg.chat_id,
        message_id=msg.message_id,
        kind=outcome.kind.value,
        status=outcome.status.value if outcome.status else None,
        employee_id=outcome.employee_id,
        edit=is_edit,
    )
    return outcome


async def chat_approved(session: AsyncSession, chat_id: int) -> bool:
    chat = await session.get(BotChat, chat_id)
    return bool(chat and chat.approved)


async def _ensure_chat(session: AsyncSession, msg: IncomingMessage) -> None:
    chat = await session.get(BotChat, msg.chat_id)
    if chat is None:
        session.add(
            BotChat(
                chat_id=msg.chat_id,
                title=msg.chat_title,
                is_forum=msg.is_forum,
                approved=msg.source is not Source.TELEGRAM,
            )
        )
    elif msg.chat_title and chat.title != msg.chat_title:
        chat.title = msg.chat_title


async def _replay_outcome(session: AsyncSession, raw: RawMessage) -> IngestOutcome:
    """Повтор того же сообщения (ретрай, повторный импорт): вернуть прошлый итог без изменений."""
    row = await session.scalar(
        select(ParseResultRow)
        .join(RawMessageVersion, ParseResultRow.message_version_id == RawMessageVersion.id)
        .where(RawMessageVersion.raw_message_id == raw.id, ParseResultRow.is_latest)
    )
    if row is None:
        return IngestOutcome(raw_message_id=raw.id, changed=False)
    employee = await session.get(Employee, row.employee_id) if row.employee_id else None
    return IngestOutcome(
        kind=row.kind,
        status=row.status,
        raw_message_id=raw.id,
        parse_result_id=row.id,
        employee_id=row.employee_id,
        employee_name=employee.short_name if employee else None,
        employee_unresolved=row.employee_unresolved,
        changed=False,
        issues=[
            Issue(i["code"], Severity(i["severity"]), i["message"], i.get("line_no"), i.get("line"))
            for i in row.issues
        ],
    )


async def interpret(
    session: AsyncSession,
    raw: RawMessage,
    version: RawMessageVersion,
    settings: AppSettings,
    *,
    identity: TelegramIdentity | None = None,
    hint: MessageKind | None = None,
    actor: str = "bot",
    schedule_assignee: Employee | None = None,
    check_duplicate_daily: bool = False,
) -> IngestOutcome:
    """Разобрать версию сообщения и пересоздать производные версии плана или дейлика.

    Вызывается при приёме, правке и переразборе (например, после привязки аккаунта).
    """
    # При приёме отправитель уже заблокирован. Переразбор читает привязку, но не
    # захватывает отправителя после блокировки исходного сообщения.
    save_suggestion = identity is not None
    if schedule_assignee is None and identity is None and raw.author_tg_id is not None:
        identity = await session.scalar(
            select(TelegramIdentity)
            .where(TelegramIdentity.telegram_user_id == raw.author_tg_id)
            .execution_options(populate_existing=True)
        )
    # Сериализуем переразбор и решение администратора с новой правкой Telegram.
    await session.refresh(
        raw, attribute_names=["latest_version"], with_for_update={"key_share": True}
    )
    if version.version != raw.latest_version:
        return await _replay_outcome(session, raw)
    if hint is None:
        binding = await topic_binding(session, raw.chat_id, raw.thread_id)
        hint = TOPIC_TO_KIND.get(binding.kind) if binding else None

    result = parse_message(version.text, raw.sent_at, settings.tz, topic_hint=hint)
    write = partial(
        _interpret_result,
        session,
        raw,
        version,
        settings,
        result,
        identity,
        actor,
        schedule_assignee,
        save_suggestion,
        check_duplicate_daily,
    )
    if result.schedule is not None:
        return await write_version(session, write, constraint_name="employee_week_version")
    if result.daily is not None:
        return await write_version(session, write, constraint_name="employee_date_version")
    return await write()


async def _interpret_result(
    session: AsyncSession,
    raw: RawMessage,
    version: RawMessageVersion,
    settings: AppSettings,
    result: ParseResult,
    identity: TelegramIdentity | None,
    actor: str,
    schedule_assignee: Employee | None,
    save_suggestion: bool,
    check_duplicate_daily: bool,
) -> IngestOutcome:
    # Отзыв, переразбор и решение админа читают актуальный разбор под одним замком.
    version_ids = select(RawMessageVersion.id).where(RawMessageVersion.raw_message_id == raw.id)
    latest_rows = list(
        await session.scalars(
            select(ParseResultRow)
            .where(ParseResultRow.message_version_id.in_(version_ids), ParseResultRow.is_latest)
            .order_by(ParseResultRow.id.desc())
            .execution_options(populate_existing=True)
            .with_for_update(key_share=True)
        )
    )
    previous_parse = next(
        (row for row in latest_rows if row.message_version_id == version.id), None
    )

    outcome = IngestOutcome(kind=result.kind, raw_message_id=raw.id, issues=list(result.issues))
    if result.kind is MessageKind.UNKNOWN:
        for latest in latest_rows:
            latest.is_latest = False
        dates = await retract_derived(session, raw, keep_assigned_plans=True)
        row = _parse_row(version, result, None, unresolved=False, resolution=Resolution.IGNORED)
        session.add(row)
        await session.flush()
        outcome.parse_result_id = row.id
        outcome.status = result.status
        if dates:
            await events.notify(session, "inbox.changed", dates=[d.isoformat() for d in dates])
        return outcome

    # Для новой версии текста прежнее назначение не используется.
    assigned = schedule_assignee
    if (
        assigned is None
        and result.schedule is not None
        and previous_parse is not None
        and previous_parse.employee_id is not None
        and previous_parse.resolution is not Resolution.IGNORED
        and assigned_by_admin(previous_parse)
    ):
        assigned = await session.get(Employee, previous_parse.employee_id)

    if assigned is not None and (not assigned.is_active or result.schedule is None):
        assigned = None
    employee: Employee | None
    candidates: list[Employee]
    if assigned is not None:
        employee, candidates = assigned, []
        extra = [Issue(SCHEDULE_ASSIGNMENT, Severity.INFO, "Сотрудника подтвердил администратор")]
    else:
        employee, extra, candidates = await _resolve_employee(
            session, result, identity, save_suggestion=save_suggestion
        )
    outcome.issues.extend(extra)
    daily_version = None
    existing_daily = None
    if (
        employee is not None
        and result.daily is not None
        and _status(outcome.issues, has_data=True) is not ParseStatus.FAILED
    ):
        work_date = result.daily.work_date
        had_warning = previous_parse is not None and any(
            issue["code"] == DUPLICATE_DAILY for issue in previous_parse.issues
        )
        if (
            previous_parse is not None
            and had_warning
            and previous_parse.employee_id == employee.id
            and previous_parse.data == result_to_json(result)
        ):
            # Переразбор прежнего текста обновляет предупреждение без смены актуального факта.
            existing_daily = await session.scalar(
                select(Daily).where(
                    Daily.parse_result_id == previous_parse.id,
                    Daily.retracted_at.is_(None),
                    Daily.source != Source.MANUAL,
                )
            )
        # Номер читаем до поиска дубля: при параллельной вставке повторится и сама проверка.
        if existing_daily is None:
            daily_version = await next_version(
                session, Daily, Daily.employee_id == employee.id, Daily.work_date == work_date
            )
        newly_linked = (
            previous_parse is not None
            and previous_parse.employee_unresolved
            and raw.source in {Source.TELEGRAM, Source.DEMO}
        )
        if (check_duplicate_daily or had_warning or newly_linked) and await _has_other_daily(
            session, employee.id, work_date, raw.id
        ):
            outcome.issues.append(
                Issue(
                    DUPLICATE_DAILY,
                    Severity.WARNING,
                    f"Дейлик за {work_date:%d.%m.%Y} уже был. "
                    "Это сообщение записано новой версией. Часы из двух сообщений не складываются.",
                )
            )
    plan_version = None
    if employee is not None and result.schedule is not None:
        stated = version.edited_at or raw.sent_at
        schedule = result.schedule
        if _status(outcome.issues, has_data=True) is not ParseStatus.FAILED:
            plan_version = await next_plan_version(session, employee.id, schedule.week_start)
            # Если план появился после чтения номера версии, вставка встретит тот же номер.
            # Повтор сделки заново проверит свежесть до изменений в инбоксе.
            if assigned is not None and await _has_newer_plan(
                session, employee.id, schedule.week_start, stated, version.id
            ):
                if schedule_assignee is not None:
                    raise StaleScheduleAssignmentError(
                        "На эту неделю уже есть более свежее расписание сотрудника"
                    )
                return await _replay_outcome(session, raw)
        late = await late_change(
            session, employee.id, result.schedule, version.id, stated, settings
        )
        if late is not None:
            outcome.issues.append(late)
    outcome.candidates = [c.short_name for c in candidates]
    unresolved = employee is None
    status = _status(
        outcome.issues, has_data=result.schedule is not None or result.daily is not None
    )
    resolution = (
        Resolution.AUTO if status is ParseStatus.OK and not unresolved else Resolution.PENDING
    )
    if assigned is not None and resolution is Resolution.AUTO:
        resolution = Resolution.ACCEPTED
    if (
        previous_parse is not None
        and previous_parse.resolution in {Resolution.ACCEPTED, Resolution.FIXED}
        and employee is not None
        and previous_parse.employee_id == employee.id
        and status is not ParseStatus.FAILED
        and previous_parse.data == result_to_json(result)
    ):
        resolution = previous_parse.resolution
    row = _parse_row(
        version,
        result,
        employee,
        unresolved=unresolved,
        resolution=resolution,
        issues=outcome.issues,
        status=status,
    )
    if assigned is not None and resolution in {Resolution.ACCEPTED, Resolution.FIXED}:
        row.resolved_at = (previous_parse.resolved_at if previous_parse else None) or clock.now()
    # Ошибка в новой правке не стирает пригодное расписание. Дейлики отзываются как раньше.
    dates = [] if existing_daily is not None else await retract_derived(session, raw, plans=False)
    for latest in latest_rows:
        latest.is_latest = False
    session.add(row)
    await session.flush()
    outcome.parse_result_id = row.id
    outcome.status = status
    outcome.employee_unresolved = unresolved
    if employee is not None:
        outcome.employee_id = employee.id
        outcome.employee_name = employee.short_name
        if not assigned_by_admin(row):
            from teamtime.services.departments import assign_from_chat

            await assign_from_chat(session, employee, raw.chat_id, row.id)

    if employee is not None and status is not ParseStatus.FAILED:
        is_edit = version.version > 1 or version.edited_at is not None
        if result.schedule is not None:
            assert plan_version is not None
            dates.extend(
                await retract_derived(
                    session, raw, keep_assigned_plans=True, schedule_employee_id=employee.id
                )
            )
            plan = await create_plan_version(
                session,
                employee.id,
                result,
                version,
                row.id,
                raw.source,
                actor,
                plan_version=plan_version,
                edited=is_edit,
            )
            dates.extend(d.date for d in plan.days)
        elif result.daily is not None:
            if existing_daily is None:
                assert daily_version is not None
                await create_daily_version(
                    session, employee.id, result, version, row.id, raw.source, actor,
                    daily_version=daily_version, edited=is_edit, sent_at=raw.sent_at,
                )  # fmt: skip
            else:
                existing_daily.parse_result_id = row.id
            dates.append(result.daily.work_date)

    outcome.dates = sorted(set(dates))
    await events.notify(
        session,
        "inbox.changed" if assigned_by_admin(row) else "message.ingested",
        kind=result.kind.value,
        status=status.value,
        employee_id=outcome.employee_id,
        employee=outcome.employee_name,
        dates=[d.isoformat() for d in outcome.dates],
        edited=version.version > 1,
        parse_result_id=row.id,
    )
    return outcome


async def _has_other_daily(
    session: AsyncSession, employee_id: int, work_date: date, raw_message_id: int
) -> bool:
    """Проверить другую принятую публикацию, пропуская правки и ручные записи."""
    earlier = (
        select(Daily.id)
        .join(RawMessageVersion, Daily.source_version_id == RawMessageVersion.id)
        .where(
            Daily.employee_id == employee_id,
            Daily.work_date == work_date,
            Daily.retracted_at.is_(None),
            Daily.source != Source.MANUAL,
            RawMessageVersion.raw_message_id != raw_message_id,
        )
    )
    return bool(await session.scalar(select(earlier.exists())))


async def _has_newer_plan(
    session: AsyncSession,
    employee_id: int,
    week_start: date,
    sent_at: datetime,
    source_version_id: int,
) -> bool:
    plans = list(
        await session.scalars(
            select(SchedulePlan).where(
                SchedulePlan.employee_id == employee_id,
                SchedulePlan.week_start == week_start,
                SchedulePlan.retracted_at.is_(None),
            )
        )
    )
    times = await message_times(session, plans)
    return any(
        (stated_at(plan, times) or plan.created_at, plan.source_version_id or 0)
        > (sent_at, source_version_id)
        for plan in plans
    )


async def late_change(
    session: AsyncSession,
    employee_id: int,
    schedule: ScheduleData,
    version_id: int,
    stated: datetime,
    settings: AppSettings,
) -> Issue | None:
    """Проблема «поздняя правка», если план какого-то дня поменяли позже срока предупреждения.

    Сравнение с последней версией плана недели из другой версии сообщения: так переразбор того
    же текста снова находит позднюю правку и не теряет её из инбокса.
    """
    previous = await session.scalar(
        select(SchedulePlan)
        .outerjoin(ParseResultRow, SchedulePlan.parse_result_id == ParseResultRow.id)
        .where(
            SchedulePlan.employee_id == employee_id,
            SchedulePlan.iso_year == schedule.iso_year,
            SchedulePlan.iso_week == schedule.iso_week,
            or_(
                SchedulePlan.source == Source.MANUAL,
                ParseResultRow.id.is_(None),
                ParseResultRow.resolution != Resolution.IGNORED,
            ),
            or_(
                SchedulePlan.source_version_id.is_(None),
                SchedulePlan.source_version_id != version_id,
            ),
        )
        .order_by(SchedulePlan.version.desc())
        .limit(1)
        .options(selectinload(SchedulePlan.days))
    )
    if previous is None:
        return None  # первый план недели действует всегда
    older = [
        p
        for p in (await plan_history(session, [previous]))[previous.id]
        if p.source_version_id != version_id
    ]
    versions = [*older, previous]
    sent = await message_times(session, versions)
    approved = await approved_plans(session, versions)
    old_dates = {d.date for p in versions for d in p.days}
    new = {d.date: d for d in schedule.days}
    late: list[date] = []
    for day in sorted(old_dates | new.keys()):
        _, before, _ = plan_in_force(day, previous, older, settings, sent, approved)
        after = new.get(day)
        same = (
            before is not None
            and after is not None
            and before.kind is after.kind
            and [list(i) for i in before.intervals] == [[i.start, i.end] for i in after.intervals]
            and (before.kind.value == "work" or (before.note or None) == (after.note or None))
        )
        start = before.start_sec if before else None
        deadline = change_deadline(day, start, settings.plan_notice_hours, settings.tz)
        if not same and stated > deadline:
            late.append(day)
    if not late:
        return None
    days = ", ".join(f"{WEEKDAY_SHORT[d.weekday()]} {d:%d.%m}" for d in late)
    return Issue(
        "late_change",
        Severity.WARNING,
        f"Расписание на {days} изменено позже чем за {settings.plan_notice_hours} ч до начала дня: "
        "до подтверждения админа действует прежний план",
    )


def _status(issues: list[Issue], *, has_data: bool) -> ParseStatus:
    severities = {i.severity for i in issues}
    if not has_data or Severity.ERROR in severities:
        return ParseStatus.FAILED
    if Severity.WARNING in severities:
        return ParseStatus.PARTIAL
    return ParseStatus.OK


def _parse_row(
    version: RawMessageVersion,
    result: ParseResult,
    employee: Employee | None,
    *,
    unresolved: bool,
    resolution: Resolution,
    issues: list[Issue] | None = None,
    status: ParseStatus | None = None,
) -> ParseResultRow:
    return ParseResultRow(
        message_version_id=version.id,
        parser_version=PARSER_VERSION,
        kind=result.kind,
        status=status or result.status,
        issues=[issue_to_json(i) for i in (issues if issues is not None else result.issues)],
        data=result_to_json(result),
        employee_id=employee.id if employee else None,
        employee_unresolved=unresolved,
        resolution=resolution,
        is_latest=True,
    )


async def _resolve_employee(
    session: AsyncSession,
    result: ParseResult,
    identity: TelegramIdentity | None,
    *,
    save_suggestion: bool,
) -> tuple[Employee | None, list[Issue], list[Employee]]:
    issues: list[Issue] = []
    linked = (
        await session.get(Employee, identity.employee_id)
        if identity and identity.employee_id and identity.removed_at is None
        else None
    )
    if linked is not None and not linked.is_active:
        linked = None

    if result.schedule is not None and result.schedule.person is not None:
        person = result.schedule.person
        employee = await employee_by_person(session, person)
        if employee is not None:
            if linked is None:
                if identity is not None and save_suggestion:
                    identity.suggested_employee_id = employee.id
                issues.append(
                    Issue("identity_not_linked", Severity.WARNING,
                          "Аккаунт отправителя не привязан к активному сотруднику. "
                          "Расписание не применено: администратор должен проверить привязку")
                )  # fmt: skip
                return None, issues, [employee]
            if linked.id != employee.id:
                issues.append(
                    Issue("posted_for_other", Severity.ERROR,
                          f"В расписании указан {employee.short_name}, "
                          f"но аккаунт отправителя привязан к {linked.short_name}. "
                          "Чужое расписание не записано")
                )  # fmt: skip
                return None, issues, []
            return employee, issues, []
        candidates = await candidates_by_surname(session, person.surname)
        if linked is not None:
            issues.append(
                    Issue("schedule_person_mismatch", Severity.ERROR,
                      f"ФИО «{person.raw}» не совпадает с привязкой отправителя "
                      f"{linked.short_name}. Расписание не записано")
            )  # fmt: skip
            return None, issues, candidates
        hint = f": возможно, {', '.join(c.short_name for c in candidates)}" if candidates else ""
        issues.append(
            Issue("employee_not_found", Severity.WARNING,
                  f"Сотрудник «{person.raw}» не найден в справочнике{hint}")
        )  # fmt: skip
        return None, issues, candidates

    if linked is not None:
        return linked, issues, []
    suggestion = (
        await session.get(Employee, identity.suggested_employee_id)
        if identity and identity.suggested_employee_id
        else None
    )
    who = f"«{identity.display_name}»" if identity else "отправителя"
    hint = f" Похоже на {suggestion.short_name}." if suggestion else ""
    issues.append(
        Issue("identity_not_linked", Severity.WARNING,
              f"Аккаунт {who} не привязан к сотруднику.{hint}")
    )  # fmt: skip
    return None, issues, [suggestion] if suggestion else []


async def retract_derived(
    session: AsyncSession,
    raw: RawMessage,
    *,
    plans: bool = True,
    keep_assigned_plans: bool = False,
    schedule_employee_id: int | None = None,
) -> list[date]:
    """Отозвать версии планов и дейликов, полученные из прошлых версий этого сообщения."""
    now = clock.now()
    version_ids = select(RawMessageVersion.id).where(RawMessageVersion.raw_message_id == raw.id)
    dates: list[date] = []
    plan_rows = (
        list(
            await session.scalars(
                select(SchedulePlan).where(
                    SchedulePlan.source_version_id.in_(version_ids),
                    SchedulePlan.retracted_at.is_(None),
                    SchedulePlan.source != Source.MANUAL,
                )
            )
        )
        if plans
        else []
    )
    assigned_parse_ids: set[int] = set()
    if keep_assigned_plans:
        other_plan_ids = {
            plan.parse_result_id
            for plan in plan_rows
            if plan.employee_id != schedule_employee_id and plan.parse_result_id is not None
        }
        if other_plan_ids:
            other_parses = await session.scalars(
                select(ParseResultRow).where(ParseResultRow.id.in_(other_plan_ids))
            )
            assigned_parse_ids = {row.id for row in other_parses if assigned_by_admin(row)}
    for plan in plan_rows:
        if plan.parse_result_id in assigned_parse_ids:
            continue
        plan.retracted_at = now
        dates.extend(d.date for d in await plan.awaitable_attrs.days)
    dailies = await session.scalars(
        select(Daily).where(Daily.source_version_id.in_(version_ids), Daily.retracted_at.is_(None))
    )
    for daily in dailies:
        daily.retracted_at = now
        dates.append(daily.work_date)
    return dates


async def next_version(session: AsyncSession, model: type[Any], *where: Any) -> int:
    current = await session.scalar(select(func.max(model.version)).where(*where))
    return (current or 0) + 1


async def next_plan_version(session: AsyncSession, employee_id: int, week_start: date) -> int:
    iso = week_start.isocalendar()
    return await next_version(
        session,
        SchedulePlan,
        SchedulePlan.employee_id == employee_id,
        SchedulePlan.iso_year == iso.year,
        SchedulePlan.iso_week == iso.week,
    )


async def write_version[T](
    session: AsyncSession, write: Callable[[], Awaitable[T]], *, constraint_name: str
) -> T:
    """Повторить запись, если другой источник занял тот же номер версии."""
    for attempt in range(3):
        try:
            async with session.begin_nested():
                return await write()
        except IntegrityError as exc:
            cause = exc.orig.__cause__ if exc.orig is not None else None
            if (
                not isinstance(cause, UniqueViolationError)
                or cause.constraint_name != constraint_name
                or attempt == 2
            ):
                raise
    raise AssertionError("Не удалось создать версию")


async def create_plan_version(
    session: AsyncSession,
    employee_id: int,
    result: ParseResult,
    version: RawMessageVersion | None,
    parse_result_id: int | None,
    source: Source,
    actor: str,
    *,
    plan_version: int,
    edited: bool = False,
) -> SchedulePlan:
    s = result.schedule
    assert s is not None
    plan = SchedulePlan(
        employee_id=employee_id,
        iso_year=s.iso_year,
        iso_week=s.iso_week,
        week_start=s.week_start,
        sprint_start=s.sprint_start,
        sprint_end=s.sprint_end,
        version=plan_version,
        source=source,
        source_version_id=version.id if version else None,
        parse_result_id=parse_result_id,
        created_by=actor,
        edited=edited,
        days=[
            PlanDay(
                date=d.date,
                kind=d.kind,
                start_sec=d.start,
                end_sec=d.end,
                planned_sec=d.planned_seconds,
                intervals=[[i.start, i.end] for i in d.intervals],
                note=d.note,
                note_has_time=d.note_has_time,
                raw_line=d.raw_line,
            )
            for d in s.days
        ],
        tasks=[SprintTask(position=n, text=t) for n, t in enumerate(s.tasks)],
    )
    session.add(plan)
    await session.flush()
    return plan


async def create_daily_version(
    session: AsyncSession,
    employee_id: int,
    result: ParseResult,
    version: RawMessageVersion | None,
    parse_result_id: int | None,
    source: Source,
    actor: str,
    *,
    daily_version: int,
    edited: bool = False,
    sent_at: datetime | None = None,
) -> Daily:
    d = result.daily
    assert d is not None
    daily = Daily(
        employee_id=employee_id,
        work_date=d.work_date,
        version=daily_version,
        efficiency=d.efficiency,
        source=source,
        source_version_id=version.id if version else None,
        parse_result_id=parse_result_id,
        created_by=actor,
        edited=edited,
        sent_at=sent_at,
        intervals=[
            DailyInterval(position=n, start_sec=i.start, end_sec=i.end)
            for n, i in enumerate(d.intervals)
        ],
        tasks=[DailyTask(position=n, text=t) for n, t in enumerate(d.tasks)],
    )
    session.add(daily)
    await session.flush()
    return daily
