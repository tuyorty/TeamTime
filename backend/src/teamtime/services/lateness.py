"""Ручная правка опоздания за день с историей и проверкой текущего решения."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from teamtime.core import clock
from teamtime.db.models import DayLatenessOverride, Employee
from teamtime.services import audit, events
from teamtime.services.facts import load_cells
from teamtime.services.settings import AppSettings


class LatenessError(ValueError):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


async def set_lateness(
    session: AsyncSession,
    settings: AppSettings,
    *,
    employee_id: int,
    day: date,
    minutes: int | None,
    expected_id: int | None,
    reason: str,
    actor: str,
) -> None:
    # Тот же замок, что у подтверждения невыхода. Два решения не могут обойти
    # взаимную проверку, если администраторы работают с одним днём одновременно.
    employee = await session.scalar(
        select(Employee.id).where(Employee.id == employee_id).with_for_update()
    )
    if employee is None:
        raise LatenessError("Сотрудник не найден", 404)

    cell = (await load_cells(session, settings, day, day, [employee_id]))[employee_id, day]
    previous = cell.lateness_override
    if expected_id != (previous.id if previous else None):
        raise LatenessError("Ручное опоздание уже изменилось. Обновите карточку дня")
    if minutes is not None:
        if cell.no_show is not None:
            raise LatenessError("Сначала пересмотрите подтверждённый невыход в карточке дня")
        if cell.automatic_late_sec is None:
            raise LatenessError("Для правки опоздания нужны действующий план со временем и факт")
    if minutes == (previous.minutes if previous else None):
        return

    if previous is not None:
        previous.retracted_at = clock.now()
        await session.flush()
    current = None
    if minutes is not None:
        current = DayLatenessOverride(employee_id=employee_id, date=day, minutes=minutes)
        session.add(current)
        await session.flush()

    day_text = day.isoformat()
    late_after = cell.result.late if cell.no_show else cell.automatic_late_sec
    if minutes is not None:
        late_after = minutes * 60
    await audit.record(
        session,
        actor=actor,
        action="lateness.set" if current else "lateness.clear",
        entity_type="day_lateness_override",
        entity_id=current.id if current else expected_id,
        employee_id=employee_id,
        before={
            "date": day_text,
            "minutes": previous.minutes if previous else None,
            "late_sec": cell.result.late,
        },
        after={"date": day_text, "minutes": minutes, "late_sec": late_after},
        reason=reason,
    )
    await events.notify(
        session, "lateness.changed", employee_id=employee_id, dates=[day_text], actor=actor
    )
