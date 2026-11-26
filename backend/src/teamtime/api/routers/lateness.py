"""Правка опоздания в карточке дня администратором."""

from datetime import date

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from teamtime.api.deps import AdminDep, AppSettingsDep, SessionDep
from teamtime.api.routers.admin import OkOut
from teamtime.services import lateness

router = APIRouter(prefix="/admin/days", tags=["админка"])


class LatenessInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    minutes: int | None = Field(ge=0, le=1440, strict=True)
    expected_id: int | None = Field(gt=0, strict=True)
    reason: str = Field(min_length=3, max_length=1000)


@router.put("/{employee_id}/{day}/lateness", summary="Изменить или восстановить опоздание за день")
async def update_lateness(
    employee_id: int,
    day: date,
    body: LatenessInput,
    session: SessionDep,
    settings: AppSettingsDep,
    actor: AdminDep,
) -> OkOut:
    try:
        await lateness.set_lateness(
            session, settings, employee_id=employee_id, day=day, actor=actor, **body.model_dump()
        )
    except lateness.LatenessError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    detail = "Расчёт по времени восстановлен" if body.minutes is None else "Опоздание сохранено"
    return OkOut(detail=detail)
