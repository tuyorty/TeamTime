"""Согласование дейликов за дни с действующим статусом командировки."""

from sqlalchemy import Select, and_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from teamtime.calc import StatusKind
from teamtime.calc.day import BUSINESS_TRIP_CREDIT_SECONDS, TripDailyReview
from teamtime.calc.duration import truncate_seconds
from teamtime.db.models import Daily, DayStatus, TripDailyDecision
from teamtime.schemas import EmployeeBrief, TripDailyReviewOut
from teamtime.services import audit, events
from teamtime.services.facts import fact_input


class TripDailyError(ValueError):
    """Дейлик нельзя согласовать в его текущем состоянии."""


def _overlaps() -> Select[Daily, DayStatus]:
    candidate = aliased(Daily)
    latest = (
        select(candidate.id)
        .where(
            candidate.employee_id == DayStatus.employee_id,
            candidate.work_date == DayStatus.date,
            candidate.retracted_at.is_(None),
        )
        .order_by(candidate.version.desc())
        .limit(1)
        .correlate(DayStatus)
        .scalar_subquery()
    )
    return (
        select(Daily, DayStatus)
        .select_from(DayStatus)
        .join(Daily, Daily.id == latest)
        .where(DayStatus.kind == StatusKind.BUSINESS_TRIP, DayStatus.retracted_at.is_(None))
    )


def active_reviews() -> Select[Daily, DayStatus, TripDailyDecision]:
    return (
        _overlaps()
        .add_columns(TripDailyDecision)
        .outerjoin(
            TripDailyDecision,
            and_(
                TripDailyDecision.daily_id == Daily.id,
                TripDailyDecision.status_id == DayStatus.id,
            ),
        )
    )


def review_out(
    daily: Daily, status: DayStatus, decision: TripDailyDecision | None
) -> TripDailyReviewOut:
    fact = fact_input(daily)
    credited = fact.effective_seconds
    state = TripDailyReview.PENDING
    if decision:
        state = TripDailyReview.ACCEPTED if decision.accepted else TripDailyReview.REJECTED
    return TripDailyReviewOut(
        employee=EmployeeBrief.model_validate(daily.employee),
        date=daily.work_date,
        daily_id=daily.id,
        status_id=status.id,
        intervals=[(interval.start, interval.end) for interval in fact.intervals],
        daily_worked_sec=fact.worked_seconds,
        daily_credit_sec=truncate_seconds(credited) if credited is not None else None,
        trip_credit_sec=BUSINESS_TRIP_CREDIT_SECONDS,
        state=state,
        decision_note=decision.note if decision else "",
    )


async def decide(
    session: AsyncSession,
    daily_id: int,
    status_id: int,
    *,
    accepted: bool,
    actor: str,
    note: str,
) -> None:
    rows = await session.execute(
        _overlaps()
        .where(Daily.id == daily_id, DayStatus.id == status_id)
        .options(selectinload(Daily.intervals))
    )
    pair = rows.one_or_none()
    if pair is None:
        raise TripDailyError("Дейлик или статус уже изменился. Обновите инбокс")
    daily, status = pair
    if accepted and fact_input(daily).effective_seconds is None:
        raise TripDailyError("Укажите эффективность в дейлике перед одобрением")
    inserted = await session.scalar(
        insert(TripDailyDecision)
        .values(
            daily_id=daily_id, status_id=status_id, accepted=accepted, decided_by=actor, note=note
        )
        .on_conflict_do_nothing()
        .returning(TripDailyDecision.daily_id)
    )
    if inserted is None:
        previous = await session.get(TripDailyDecision, (daily_id, status_id))
        if previous is not None and previous.accepted == accepted:
            return
        raise TripDailyError("По этой версии уже принято другое решение")
    await audit.record(
        session,
        actor=actor,
        action="trip_daily.accepted" if accepted else "trip_daily.rejected",
        entity_type="trip_daily_decision",
        entity_id=f"{daily_id}/{status_id}",
        employee_id=daily.employee_id,
        after={"date": status.date.isoformat(), "daily_id": daily_id, "status_id": status_id},
        reason=note,
    )
    await events.notify(
        session, "inbox.changed", employee_id=daily.employee_id, dates=[status.date.isoformat()]
    )
