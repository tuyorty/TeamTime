"""Один расчёт нормы и командировок на экранах, в финансах и выгрузке."""

import asyncio
import csv
import io
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from teamtime.calc import StatusKind
from teamtime.db.models import AppSetting, AuditLog, DayStatus
from teamtime.services import manual
from teamtime.services.ingest import ingest
from tests import factories as f
from tests.api.conftest import ADMIN_HEADERS

pytestmark = pytest.mark.db


@pytest.mark.parametrize("efficiency", [None, 80])
async def test_trip_daily_shares_the_inbox_with_other_daily_warnings(client, maker, efficiency):
    async with maker() as session:
        employee = await f.employee(session, tg_id=501)
        other = await f.employee(session, short_name="Петров П.П.", tg_id=502)
        await f.forum(session)
        await manual.set_status(
            session,
            employee_id=employee.id,
            day=date(2026, 10, 23),
            kind=StatusKind.BUSINESS_TRIP,
            actor="admin",
        )
        trip = await ingest(session, f.message(f.daily_text(e=efficiency)))
        regular = await ingest(session, f.message(f.daily_text(e=None), author=502))
        await session.commit()

    url = "/inbox?kind=daily&problem=partial&oldest=true&limit=1"
    public = (await client.get(url)).json()
    assert public["total"] == public["counts"]["pending"] == (2 if efficiency is None else 1)
    assert "trip_daily" not in public["items"][0]

    login = await client.post("/auth/login", json={"password": "secret"})
    assert login.status_code == 200
    first = (await client.get(url)).json()
    assert first["total"] == first["counts"]["pending"] == first["counts"]["partial"] == 2
    second = (await client.get(f"{url}&offset=1")).json()
    [overlap] = [item for item in first["items"] + second["items"] if "trip_daily" in item]
    [ordinary] = [item for item in first["items"] + second["items"] if "trip_daily" not in item]
    assert ordinary["parse"]["id"] == regular.parse_result_id
    assert overlap["source"]["parse"]["id"] == trip.parse_result_id
    assert overlap["source"]["parse"]["status"] == ("partial" if efficiency is None else "ok")
    assert overlap["trip_daily"]["daily_credit_sec"] == (None if efficiency is None else 23040)
    assert (await client.get("/inbox?view=auto")).json()["total"] == 0
    assert (await client.get(f"{url}&employee={other.id}")).json()["total"] == 1
    assert (await client.get("/inbox?kind=schedule")).json()["total"] == 0


async def test_trip_review_shows_current_intervals_and_keeps_message_date(client, maker):
    day = date(2026, 10, 23)
    sent = datetime(2026, 10, 24, 21, tzinfo=UTC)  # 25 октября по времени команды.
    async with maker() as session:
        employee = await f.employee(session, tg_id=501)
        await f.forum(session)
        await ingest(session, f.message(f.daily_text(e=80), sent_at=sent))
        await manual.set_status(
            session, employee_id=employee.id, day=day, kind=StatusKind.BUSINESS_TRIP, actor="admin"
        )
        await session.commit()

    url = "/inbox?kind=daily&start=2026-10-25&end=2026-10-25"
    assert (await client.get(url)).json()["total"] == 0
    login = await client.post("/auth/login", json={"password": "secret"})
    assert login.status_code == 200
    [original] = (await client.get(url)).json()["items"]
    corrected = await client.put(
        f"/admin/days/{employee.id}/{day}/fact",
        json={"intervals": [[43200, 57600]], "efficiency": 75},
        headers=ADMIN_HEADERS,
    )
    assert corrected.status_code == 200
    [current] = (await client.get(url)).json()["items"]
    review = current["trip_daily"]
    assert review["intervals"] == [[43200, 57600]]
    assert review["daily_credit_sec"] == 10800
    assert current["source"]["parse"]["data"]["intervals"] == [[36000, 64800]]
    stale = original["trip_daily"]
    path = f"/admin/trip-dailies/{review['daily_id']}/{review['status_id']}/decision"
    stale_path = f"/admin/trip-dailies/{stale['daily_id']}/{stale['status_id']}/decision"
    assert (
        await client.post(stale_path, json={"accepted": True}, headers=ADMIN_HEADERS)
    ).status_code == 409
    assert (await client.post(path, json={"accepted": True})).status_code == 403
    client.cookies.clear()
    assert (
        await client.post(path, json={"accepted": True}, headers=ADMIN_HEADERS)
    ).status_code == 401
    login = await client.post("/auth/login", json={"password": "secret"})
    assert login.status_code == 200
    responses = await asyncio.gather(
        *(client.post(path, json={"accepted": True}, headers=ADMIN_HEADERS) for _ in range(2))
    )
    assert [response.status_code for response in responses] == [204, 204]
    assert (
        await client.post(path, json={"accepted": False}, headers=ADMIN_HEADERS)
    ).status_code == 409
    assert (await client.get(url)).json()["total"] == 0
    [resolved] = (await client.get(f"{url}&view=resolved")).json()["items"]
    assert resolved["trip_daily"]["state"] == "accepted"
    async with maker() as session:
        records = list(
            await session.scalars(select(AuditLog).where(AuditLog.action == "trip_daily.accepted"))
        )
        assert len(records) == 1


async def test_admin_trip_range_credits_each_date_and_restores_fact_on_clear(admin, maker):
    async with maker() as session:
        employee = await f.employee(session, norm_hours=80, rate=500)
        session.add(AppSetting(key="app", value={"weekly_off": [5, 6]}))
        await manual.set_daily(
            session,
            employee_id=employee.id,
            work_date=date(2026, 2, 2),
            intervals=[(10 * 3600, 18 * 3600)],
            efficiency=85,
            actor="test",
        )
        await session.commit()
    path = f"/admin/days/{employee.id}/2026-02-02/status"
    # Повтор сохранения не удваивает зачёт за отмеченные даты.
    for _ in range(2):
        response = await admin.put(
            path,
            json={
                "kind": "business_trip",
                "end": "2026-02-15",
                "reason": "Поездка",
            },
            headers=ADMIN_HEADERS,
        )
        assert response.status_code == 200, response.text
    before = (await admin.get("/finances/2026/2")).json()["rows"][0]["summary"]
    assert before["worked_sec"] == before["result_sec"] == 112 * 3600
    queue = (await admin.get("/inbox?kind=daily")).json()
    assert queue["counts"]["pending"] == queue["total"] == 1
    [item] = queue["items"]
    request = item["trip_daily"]
    assert request["daily_credit_sec"] == 24480
    decision = f"/admin/trip-dailies/{request['daily_id']}/{request['status_id']}/decision"
    response = await admin.post(decision, json={"accepted": True}, headers=ADMIN_HEADERS)
    assert response.status_code == 204, response.text
    month = (await admin.get("/months/2026/2?history=1")).json()
    finance = (await admin.get("/finances/2026/2")).json()
    row = finance["rows"][0]
    summary = row["summary"]
    assert summary == month["rows"][0]["summary"]
    assert summary["norm_basis"] == "production_calendar"
    assert summary["contract_norm_sec"] == 80 * 3600
    assert summary["norm_sec"] == summary["base_norm_sec"] == 76 * 3600
    assert summary["norm_reduction_sec"] == 0
    assert (summary["norm_working_days"], summary["norm_excluded_days"]) == (19, 0)
    assert summary["worked_sec"] == 120 * 3600
    assert summary["result_sec"] == summary["total_sec"] == 112 * 3600 + 24480
    assert summary["overtime_sec"] == 36 * 3600 + 24480
    assert row["amounts"]["salary"] == "40000.00"
    assert row["amounts"]["overtime_pay"] == "21400.00"
    week = (await admin.get("/weeks/2026/6")).json()
    assert week["totals"]["worked_sec"] == 64 * 3600
    assert week["totals"]["result_sec"] == 56 * 3600 + 24480
    cell = week["rows"][0]["cells"][0]
    assert cell["status"] == "business_trip" and cell["state"] == "absence"
    assert cell["trip_credit_sec"] == 8 * 3600
    assert cell["trip_daily_review"] == "accepted"
    assert cell["worked_sec"] == 16 * 3600
    assert cell["result_sec"] == 8 * 3600 + 24480
    assert cell["fact"]["worked_sec"] == 8 * 3600
    assert cell["fact"]["result_sec"] == 24480
    assert cell["late_sec"] is None
    sunday = week["rows"][0]["cells"][-1]
    assert sunday["date"] == "2026-02-08" and sunday["fact"] is None
    assert sunday["worked_sec"] == sunday["result_sec"] == 8 * 3600
    assert "business_trip_credited" in sunday["flags"]
    response = await admin.get("/export/finances/2026/2.csv")
    exported = next(
        csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";")
    )
    assert exported["Норма"] == "76:00"
    assert exported["Договорная норма"] == "80:00"
    assert exported["Снижение нормы"] == "0:00"
    response = await admin.get("/export/weeks/2026/6.csv")
    exported_days = list(
        csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";")
    )
    assert exported_days[-1]["Часы"] == exported_days[-1]["Итог"] == "8:00"
    assert exported_days[-1]["e%"] == "100"
    assert exported_days[0]["Часы"] == "16:00"
    assert exported_days[0]["Итог"] == "14:48"
    assert exported_days[0]["e%"] == "92,50"
    assert not exported_days[-1]["Пришёл"] and not exported_days[-1]["Ушёл"]
    response = await admin.put(
        path, json={"kind": None, "end": "2026-02-15"}, headers=ADMIN_HEADERS
    )
    assert response.status_code == 200
    restored = (await admin.get("/finances/2026/2")).json()["rows"][0]
    assert restored["summary"]["norm_sec"] == 76 * 3600
    assert restored["summary"]["norm_reduction_sec"] == 0
    assert restored["summary"]["worked_sec"] == 8 * 3600
    assert restored["summary"]["result_sec"] == 24480
    assert restored["amounts"]["salary"] == "40000.00"
    async with maker() as session:
        history = list(
            await session.scalars(
                select(DayStatus).where(
                    DayStatus.employee_id == employee.id,
                    DayStatus.kind == StatusKind.BUSINESS_TRIP,
                )
            )
        )
        assert len(history) == 28  # Две версии статуса на каждый из 14 дней.


async def test_trip_review_follows_current_daily_and_keeps_rejected_report(admin, maker):
    async with maker() as session:
        employee = await f.employee(session)
        await session.commit()
    day = "2026-02-02"
    base = f"/admin/days/{employee.id}/{day}"
    await admin.put(f"{base}/status", json={"kind": "business_trip"}, headers=ADMIN_HEADERS)
    assert (await admin.get("/inbox")).json()["counts"]["pending"] == 0
    for version, rate in enumerate([70, 80], 1):
        response = await admin.put(
            f"{base}/fact",
            json={"intervals": [[36000, 50400]], "efficiency": rate},
            headers=ADMIN_HEADERS,
        )
        assert response.status_code == 200, response.text
        [item] = (await admin.get("/inbox")).json()["items"]
        request = item["trip_daily"]
        response = await admin.get(f"/employees/{employee.id}?start={day}&end={day}")
        [cell] = response.json()["days"]
        assert cell["trip_daily_review"] == "pending" and cell["result_sec"] == 8 * 3600
        assert cell["fact"]["efficiency"] == rate
        assert request["daily_credit_sec"] == 4 * rate * 36
        if version == 1:
            old_path = f"/admin/trip-dailies/{request['daily_id']}/{request['status_id']}/decision"
            for _ in range(2):
                result = await admin.post(old_path, json={"accepted": False}, headers=ADMIN_HEADERS)
                assert result.status_code == 204
            [cell] = (await admin.get(f"/employees/{employee.id}?start={day}&end={day}")).json()[
                "days"
            ]
            assert cell["trip_daily_review"] == "rejected" and cell["result_sec"] == 8 * 3600
            assert cell["fact"]["efficiency"] == 70
            [closed] = (await admin.get("/inbox?view=resolved")).json()["items"]
            assert closed["trip_daily"]["state"] == "rejected"
    stale = await admin.post(old_path, json={"accepted": True}, headers=ADMIN_HEADERS)
    assert stale.status_code == 409


async def test_vacation_uses_calendar_hours_of_specific_dates(admin, maker):
    async with maker() as session:
        employee = await f.employee(session, norm_hours=80, rate=500)
        # Личные настройки xTime и расписание сотрудника не задают производственную норму.
        session.add(AppSetting(key="app", value={"weekly_off": [6], "holidays": ["2026-11-05"]}))
        await session.commit()
    path = f"/admin/days/{employee.id}/2026-11-02/status"
    response = await admin.put(
        path, json={"kind": "vacation", "end": "2026-11-08"}, headers=ADMIN_HEADERS
    )
    assert response.status_code == 200, response.text
    report = (await admin.get("/finances/2026/11")).json()["rows"][0]
    assert report["amounts"]["salary"] == "40000.00"
    summary = report["summary"]
    # 4 + 3 + праздник + 4 + 4. Выходные тоже не меняют норму.
    assert summary["base_norm_sec"] == 79 * 3600
    assert summary["norm_reduction_sec"] == 15 * 3600
    assert summary["norm_sec"] == 64 * 3600
    assert summary["norm_working_days"] == 20
    assert summary["norm_excluded_days"] == 4
