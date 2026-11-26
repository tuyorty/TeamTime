"""Ручное опоздание меняет зачёт за день с сохранением источников и истории."""

import asyncio
from datetime import date

import pytest
from sqlalchemy import select

from teamtime.calc.penalty import DEFAULT_SCALE
from teamtime.db.models import AuditLog
from teamtime.parsing import PlanDayKind
from teamtime.services import manual
from tests import factories
from tests.api.conftest import ADMIN_HEADERS

pytestmark = pytest.mark.db
DAY = date(2026, 10, 23)
START = 10 * 3600
END = 18 * 3600
ARRIVAL = START + 45 * 60
REASON = "Согласовали с руководителем"


async def prepare(maker, *, add_fact=True):
    async with maker() as session:
        employee = await factories.employee(session, norm_hours=1)
        plan = await manual.set_plan_day(
            session,
            employee_id=employee.id,
            day=DAY,
            kind=PlanDayKind.WORK,
            intervals=[(START, END)],
            actor="admin",
        )
        if add_fact:
            await manual.set_daily(
                session,
                employee_id=employee.id,
                work_date=DAY,
                intervals=[(ARRIVAL, END)],
                efficiency=90,
                actor="admin",
            )
        await session.commit()
        return employee.id, plan.id


def override_body(minutes, *, expected_id=None, reason=REASON):
    return {"minutes": minutes, "expected_id": expected_id, "reason": reason}


async def day_cell(client, employee_id):
    response = await client.get("/calendar", params={"start": str(DAY), "end": str(DAY)})
    assert response.status_code == 200, response.text
    return response.json()[str(employee_id)][0]


async def month_summary(client, path, employee_id):
    response = await client.get(path)
    assert response.status_code == 200, response.text
    return next(row for row in response.json()["rows"] if row["employee"]["id"] == employee_id)


async def test_lateness_set_clear_updates_calculation_and_preserves_fact_and_plan(admin, maker):
    employee, _ = await prepare(maker)
    path = f"/admin/days/{employee}/{DAY}/lateness"
    before = await day_cell(admin, employee)
    assert before["automatic_late_sec"] == before["late_sec"] == 2700

    finance_before = await month_summary(admin, "/finances/2026/10", employee)
    response = await admin.put(path, json=override_body(0), headers=ADMIN_HEADERS)
    assert response.status_code == 200, response.text
    cell = await day_cell(admin, employee)
    override_id = cell["lateness_override"]["id"]
    assert cell["lateness_override"]["minutes"] == cell["late_sec"] == 0
    assert cell["automatic_late_sec"] == 2700
    assert cell["fact"] == before["fact"]
    assert cell["plan"] == before["plan"]
    assert cell["source"] == before["source"]
    assert "late_overridden" in cell["flags"]
    assert "late" not in cell["flags"]

    month = await month_summary(admin, "/months/2026/10?history=1", employee)
    assert month["summary"]["late_total_sec"] == month["summary"]["penalty_sec"] == 0
    assert month["late_days"] == []
    profile = await admin.get(f"/employees/{employee}", params={"start": DAY, "end": DAY})
    assert profile.status_code == 200, profile.text
    assert profile.json()["late_minutes"] == [45]
    assert profile.json()["avg_start_sec"] == ARRIVAL
    finance_after = await month_summary(admin, "/finances/2026/10", employee)
    assert finance_after["summary"]["late_total_sec"] == 0
    assert float(finance_after["amounts"]["total"]) > float(finance_before["amounts"]["total"])

    response = await admin.put(
        path, json=override_body(None, expected_id=override_id), headers=ADMIN_HEADERS
    )
    assert response.status_code == 200, response.text
    assert await day_cell(admin, employee) == before
    async with maker() as session:
        changes = list(
            await session.scalars(
                select(AuditLog)
                .where(AuditLog.entity_type == "day_lateness_override")
                .order_by(AuditLog.id)
            )
        )
        assert [entry.action for entry in changes] == ["lateness.set", "lateness.clear"]
        assert [entry.reason for entry in changes] == [REASON, REASON]
        assert [entry.after["late_sec"] for entry in changes] == [0, 2700]


async def test_lateness_rejects_stale_requests_and_uses_new_value_in_month(admin, maker):
    employee, _ = await prepare(maker)
    path = f"/admin/days/{employee}/{DAY}/lateness"
    assert (await admin.put(path, json=override_body(15))).status_code == 403
    assert (
        await admin.put(path, json=override_body(15, reason="  "), headers=ADMIN_HEADERS)
    ).status_code == 422
    assert (await admin.put(path, json=override_body(15), headers=ADMIN_HEADERS)).status_code == 200
    first = (await day_cell(admin, employee))["lateness_override"]["id"]
    response = await admin.put(
        path, json=override_body(60, expected_id=first), headers=ADMIN_HEADERS
    )
    assert response.status_code == 200, response.text
    assert (
        await admin.put(path, json=override_body(None, expected_id=first), headers=ADMIN_HEADERS)
    ).status_code == 409
    cell = await day_cell(admin, employee)
    assert cell["late_sec"] == 3600
    assert cell["fact"]["start"] == ARRIVAL
    assert cell["lateness_override"]["id"] != first
    assert "late" in cell["flags"]
    month = await month_summary(admin, "/months/2026/10?history=1", employee)
    assert month["summary"]["late_total_sec"] == 3600
    assert month["summary"]["penalty_sec"] == int(DEFAULT_SCALE.penalty(3600))
    assert month["late_days"][0]["fact_start"] == ARRIVAL


async def test_lateness_requires_admin_and_cannot_replace_confirmed_no_show(client, maker):
    employee, plan = await prepare(maker, add_fact=False)
    path = f"/admin/days/{employee}/{DAY}/lateness"
    response = await client.put(path, json=override_body(0), headers=ADMIN_HEADERS)
    assert response.status_code == 401
    assert (await client.post("/auth/login", json={"password": "secret"})).status_code == 200
    response = await client.put(path, json=override_body(0), headers=ADMIN_HEADERS)
    assert response.status_code == 409
    assert "факт" in response.json()["detail"]
    response = await client.post(
        f"/admin/days/{employee}/{DAY}/no-show",
        json={"expected_plan_id": plan, "expected_seconds": END - START, "reason": REASON},
        headers=ADMIN_HEADERS,
    )
    assert response.status_code == 200, response.text
    response = await client.put(path, json=override_body(0), headers=ADMIN_HEADERS)
    assert response.status_code == 409
    assert "невыход" in response.json()["detail"]
    cell = await day_cell(client, employee)
    assert cell["late_sec"] == END - START
    assert cell["lateness_override"] is None


async def test_parallel_first_edits_only_create_one_override(admin, maker):
    employee, _ = await prepare(maker)
    path = f"/admin/days/{employee}/{DAY}/lateness"
    values = [0, 25]
    responses = await asyncio.gather(
        *(admin.put(path, json=override_body(value), headers=ADMIN_HEADERS) for value in values)
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    winner = next(
        value for value, response in zip(values, responses, strict=True) if response.is_success
    )
    cell = await day_cell(admin, employee)
    assert cell["lateness_override"]["minutes"] == winner
    assert cell["late_sec"] == winner * 60


async def test_inapplicable_override_can_be_cleared_after_plan_change(admin, maker):
    employee, _ = await prepare(maker)
    path = f"/admin/days/{employee}/{DAY}/lateness"
    assert (await admin.put(path, json=override_body(15), headers=ADMIN_HEADERS)).status_code == 200
    previous = (await day_cell(admin, employee))["lateness_override"]
    assert (
        await admin.put(
            f"/admin/days/{employee}/{DAY}/plan",
            json={"kind": "off"},
            headers=ADMIN_HEADERS,
        )
    ).status_code == 200
    cell = await day_cell(admin, employee)
    assert cell["late_sec"] is None
    assert cell["lateness_override"] == previous
    assert "late_overridden" not in cell["flags"]
    assert (
        await admin.put(
            path, json=override_body(None, expected_id=previous["id"]), headers=ADMIN_HEADERS
        )
    ).status_code == 200
    assert (await day_cell(admin, employee))["lateness_override"] is None
