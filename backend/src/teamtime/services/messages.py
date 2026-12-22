"""Исходные сообщения и инбокс: показать источник, версии и разборы."""

from __future__ import annotations

from datetime import date

from sqlalchemy import Integer, func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from teamtime.db.models import (
    Daily,
    DayStatus,
    Employee,
    ParseResultRow,
    RawMessage,
    RawMessageVersion,
    Resolution,
    TripDailyDecision,
)
from teamtime.parsing import MessageKind, ParseStatus
from teamtime.schemas import (
    EmployeeBrief,
    InboxItem,
    InboxOut,
    IssueOut,
    MessageOut,
    MessageVersionOut,
    ParseResultOut,
    TripDailyInboxItem,
)
from teamtime.services import trip_dailies
from teamtime.services.matching import candidates_by_surname
from teamtime.services.schedule_changes import schedule_change_preview
from teamtime.services.settings import load_settings


def telegram_link(raw: RawMessage) -> str | None:
    """Ссылка t.me/c/… работает для участников приватной группы-форума."""
    if raw.chat_id >= 0 or raw.source.value not in {"telegram", "import"}:
        return None
    internal = str(raw.chat_id).removeprefix("-100")
    thread = f"/{raw.thread_id}" if raw.thread_id else ""
    return f"https://t.me/c/{internal}{thread}/{raw.message_id}"


def parse_out(row: ParseResultRow, version_no: int) -> ParseResultOut:
    return ParseResultOut(
        id=row.id,
        message_version_id=row.message_version_id,
        version=version_no,
        parser_version=row.parser_version,
        kind=row.kind,
        status=row.status,
        resolution=row.resolution,
        issues=[IssueOut(**i) for i in row.issues],
        data=row.data,
        employee=EmployeeBrief.model_validate(row.employee) if row.employee else None,
        employee_unresolved=row.employee_unresolved,
        created_at=row.created_at,
        is_latest=row.is_latest,
    )


async def message_out(session: AsyncSession, raw_id: int) -> MessageOut | None:
    raw = await session.get(RawMessage, raw_id, options=[selectinload(RawMessage.versions)])
    if raw is None:
        return None
    version_no = {v.id: v.version for v in raw.versions}
    parses = await session.scalars(
        select(ParseResultRow)
        .where(ParseResultRow.message_version_id.in_(version_no))
        .order_by(ParseResultRow.id)
        .options(selectinload(ParseResultRow.employee))
    )
    return MessageOut(
        id=raw.id,
        chat_id=raw.chat_id,
        message_id=raw.message_id,
        thread_id=raw.thread_id,
        author_name=raw.author_name,
        author_tg_id=raw.author_tg_id,
        sent_at=raw.sent_at,
        source=raw.source,
        versions=[MessageVersionOut.model_validate(v) for v in raw.versions],
        parses=[parse_out(p, version_no[p.message_version_id]) for p in parses],
        telegram_link=telegram_link(raw),
    )


INBOX_FILTERS = {
    "pending": [Resolution.PENDING],
    "resolved": [Resolution.ACCEPTED, Resolution.FIXED, Resolution.IGNORED],
    "auto": [Resolution.AUTO],
}


async def _inbox_counts(session: AsyncSession, include_trip_dailies: bool) -> dict[str, int]:
    counts_rows = await session.execute(
        select(ParseResultRow.resolution, ParseResultRow.status, func.count())
        .where(ParseResultRow.is_latest, ParseResultRow.kind != MessageKind.UNKNOWN)
        .group_by(ParseResultRow.resolution, ParseResultRow.status)
    )
    counts: dict[str, int] = {"pending": 0, "resolved": 0, "auto": 0, "failed": 0, "partial": 0}
    for resolution, status, n in counts_rows:
        for view_name, members in INBOX_FILTERS.items():
            if resolution in members:
                counts[view_name] += n
        if resolution is Resolution.PENDING and status is not ParseStatus.OK:
            counts[status.value] += n
    if include_trip_dailies:
        trip_counts = await session.execute(
            trip_dailies.active_reviews()
            .with_only_columns(
                TripDailyDecision.accepted,
                ParseResultRow.resolution,
                ParseResultRow.status,
                func.count(),
            )
            .outerjoin(
                ParseResultRow,
                (ParseResultRow.id == Daily.parse_result_id) & ParseResultRow.is_latest,
            )
            .group_by(TripDailyDecision.accepted, ParseResultRow.resolution, ParseResultRow.status)
        )
        for accepted, resolution, status, n in trip_counts:
            view = "pending" if accepted is None else "resolved"
            if resolution not in INBOX_FILTERS[view]:
                counts[view] += n
            if resolution is Resolution.AUTO:
                counts["auto"] -= n
            if view == "pending" and not (
                resolution is Resolution.PENDING and status is ParseStatus.PARTIAL
            ):
                counts["partial"] += n
    return counts


async def inbox(
    session: AsyncSession,
    view: str = "pending",
    limit: int = 100,
    *,
    employee: int | None = None,
    unlinked: bool = False,
    problem: str | None = None,
    kind: MessageKind | None = None,
    offset: int = 0,
    start: date | None = None,
    end: date | None = None,
    oldest: bool = False,
    include_trip_dailies: bool = False,
) -> InboxOut:
    """Записи инбокса. Фильтры: сотрудник (или «не определён»), вид проблемы, тип сообщения."""
    resolutions = INBOX_FILTERS.get(view, INBOX_FILTERS["pending"])
    where = [
        ParseResultRow.is_latest,
        ParseResultRow.kind != MessageKind.UNKNOWN,
        ParseResultRow.resolution.in_(resolutions),
    ]
    if employee is not None:
        where.append(ParseResultRow.employee_id == employee)
    if unlinked or problem == "unlinked":
        where.append(ParseResultRow.employee_unresolved)
    if problem in {"failed", "partial"}:
        where.append(ParseResultRow.status == ParseStatus(problem))
    if kind is not None:
        where.append(ParseResultRow.kind == kind)
    settings = await load_settings(session)
    stamp = func.coalesce(RawMessageVersion.edited_at, RawMessage.sent_at)
    local_day = func.date(func.timezone(settings.timezone, stamp))
    if start:
        where.append(local_day >= start)
    if end:
        where.append(local_day <= end)
    messages = (
        select(
            ParseResultRow.id.label("parse_id"),
            literal(None, Integer).label("daily_id"),
            literal(None, Integer).label("status_id"),
            stamp.label("stamp"),
        )
        .join(RawMessageVersion, ParseResultRow.message_version_id == RawMessageVersion.id)
        .join(RawMessage, RawMessageVersion.raw_message_id == RawMessage.id)
        .where(*where)
    )
    if include_trip_dailies and view == "auto" and kind in {None, MessageKind.DAILY}:
        reviewed_sources = trip_dailies.active_reviews().with_only_columns(Daily.parse_result_id)
        messages = messages.where(
            ParseResultRow.id.not_in(reviewed_sources.where(Daily.parse_result_id.is_not(None)))
        )
    candidates_query = messages.subquery()
    if (
        include_trip_dailies
        and view in {"pending", "resolved"}
        and kind in {None, MessageKind.DAILY}
        and not unlinked
        and problem not in {"unlinked", "failed"}
    ):
        trip_stamp = func.coalesce(
            RawMessageVersion.edited_at, RawMessage.sent_at, Daily.sent_at, Daily.created_at
        )
        trips = (
            trip_dailies.active_reviews()
            .outerjoin(RawMessageVersion, Daily.source_version_id == RawMessageVersion.id)
            .outerjoin(RawMessage, RawMessageVersion.raw_message_id == RawMessage.id)
            .with_only_columns(
                Daily.parse_result_id.label("parse_id"),
                Daily.id.label("daily_id"),
                DayStatus.id.label("status_id"),
                trip_stamp.label("stamp"),
            )
        )
        trips = trips.where(
            TripDailyDecision.daily_id.is_(None)
            if view == "pending"
            else TripDailyDecision.daily_id.is_not(None)
        )
        if employee is not None:
            trips = trips.where(Daily.employee_id == employee)
        trip_local_day = func.date(func.timezone(settings.timezone, trip_stamp))
        if start:
            trips = trips.where(trip_local_day >= start)
        if end:
            trips = trips.where(trip_local_day <= end)
        trip_rows = trips.cte("trip_inbox")
        # Один дейлик может одновременно требовать проверки разбора и зачёта.
        candidates_query = union_all(
            messages.where(
                ParseResultRow.id.not_in(
                    select(trip_rows.c.parse_id).where(trip_rows.c.parse_id.is_not(None))
                )
            ),
            select(trip_rows),
        ).subquery()
    total = await session.scalar(select(func.count()).select_from(candidates_query))
    order = (
        candidates_query.c.stamp,
        func.coalesce(candidates_query.c.parse_id, 0),
        func.coalesce(candidates_query.c.daily_id, 0),
    )
    page = (
        await session.execute(
            select(candidates_query)
            .order_by(*(column.asc() if oldest else column.desc() for column in order))
            .offset(offset)
            .limit(limit)
        )
    ).all()
    parse_ids = {row.parse_id for row in page if row.parse_id is not None}
    daily_ids = {row.daily_id for row in page if row.daily_id is not None}
    parses = await session.execute(
        select(ParseResultRow, RawMessageVersion)
        .join(RawMessageVersion, ParseResultRow.message_version_id == RawMessageVersion.id)
        .where(ParseResultRow.id.in_(parse_ids))
        .options(selectinload(ParseResultRow.employee))
    )
    sources: dict[int, InboxItem] = {}
    for row, ver in parses:
        msg = await message_out(session, ver.raw_message_id)
        assert msg is not None
        candidates: list[Employee] = []
        person = (row.data or {}).get("person") if row.kind is MessageKind.SCHEDULE else None
        if row.employee_unresolved and person:
            candidates = await candidates_by_surname(session, person["surname"])
        sources[row.id] = InboxItem(
            parse=parse_out(row, ver.version),
            message=msg,
            candidates=[EmployeeBrief.model_validate(c) for c in candidates],
            plan_change=await schedule_change_preview(session, row, settings)
            if row.kind is MessageKind.SCHEDULE
            else None,
        )

    reviews = {}
    if daily_ids:
        trip_details = await session.execute(
            trip_dailies.active_reviews()
            .where(Daily.id.in_(daily_ids))
            .options(joinedload(Daily.employee), selectinload(Daily.intervals))
        )
        reviews = {
            (daily.id, status.id): trip_dailies.review_out(daily, status, decision)
            for daily, status, decision in trip_details
        }
    items: list[InboxItem | TripDailyInboxItem] = []
    for entry in page:
        source = sources.get(entry.parse_id)
        if entry.daily_id is not None:
            review = reviews.get((entry.daily_id, entry.status_id))
            if review is not None:
                items.append(TripDailyInboxItem(trip_daily=review, source=source))
        elif source is not None:
            items.append(source)
    return InboxOut(
        items=items, counts=await _inbox_counts(session, include_trip_dailies), total=total or 0
    )
