"""Разовое назначение расписания из инбокса, включая поздние правки."""

import asyncio
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from teamtime.db.models import Resolution, TelegramIdentity
from teamtime.parsing import MessageKind, ParseStatus
from teamtime.services import ingest as ingestion
from teamtime.services import manual
from teamtime.services.facts import current_plans
from teamtime.services.ingest import ingest
from teamtime.services.settings import load_settings
from tests import factories as f
from tests.api.conftest import ADMIN_HEADERS
from tests.conftest import NOW

pytestmark = pytest.mark.db


async def test_assign_schedule_for_named_employee_keeps_telegram_binding(client, maker):
    message = f.message(f.schedule_text(), author=502, thread=f.SCHEDULE_THREAD)
    async with maker() as session:
        await f.forum(session)
        owner = await f.employee(session, tg_id=501)
        sender = await f.employee(session, "Петров П.П.", tg_id=502)
        blocked = await ingest(session, message)
        assert blocked.status is ParseStatus.FAILED
        assert blocked.employee_id is None
        assert await current_plans(session, NOW.date(), NOW.date()) == []
        await session.commit()

    url = f"/admin/inbox/{blocked.parse_result_id}/assign-schedule"
    data = {"employee_id": owner.id, "reason": "Сотрудник попросил опубликовать расписание"}
    assert (await client.post(url, json=data, headers=ADMIN_HEADERS)).status_code == 401
    assert (await client.post("/auth/login", json={"password": "secret"})).status_code == 200
    assert (await client.post(url, json=data)).status_code == 403
    wrong = await client.post(url, json={**data, "employee_id": sender.id}, headers=ADMIN_HEADERS)
    assert wrong.status_code == 422
    empty = await client.post(url, json={**data, "reason": "  "}, headers=ADMIN_HEADERS)
    assert empty.status_code == 422
    accepted = await client.post(url, json=data, headers=ADMIN_HEADERS)
    assert accepted.status_code == 200, accepted.text
    assert (await client.post(url, json=data, headers=ADMIN_HEADERS)).status_code == 409
    assert (await client.get("/inbox")).json()["total"] == 0

    msg = (await client.get(f"/messages/{blocked.raw_message_id}")).json()
    assert msg["author_tg_id"] == 502
    assert msg["versions"][0]["text"] == message.text
    assert [row["resolution"] for row in msg["parses"]] == ["pending", "accepted"]
    assert msg["parses"][-1]["employee"]["id"] == owner.id
    audit = (await client.get("/audit")).json()[0]
    assert audit["action"] == "inbox.schedule_assign"
    assert audit["employee_id"] == owner.id
    assert audit["reason"] == data["reason"]
    assert audit["after"]["raw_message_id"] == blocked.raw_message_id
    assert audit["after"]["message_version"] == 1

    async with maker() as session:
        bound = await session.scalar(
            select(TelegramIdentity).where(TelegramIdentity.telegram_user_id == 502)
        )
        assert bound.employee_id == sender.id
        [plan] = await current_plans(session, NOW.date(), NOW.date())
        assert plan.employee_id == owner.id
        assert plan.parse_result_id == msg["parses"][-1]["id"]
        assert [task.text for task in plan.tasks] == ["задача один", "задача два"]


async def test_assigned_schedule_does_not_count_as_recipient_chat_activity(admin, maker):
    async with maker() as session:
        await f.forum(session)
        owner = await f.employee(session, tg_id=501)
        await f.employee(session, "Петров П.П.", tg_id=502)
        colleague = await f.employee(session, "Сидоров С.С.", tg_id=503)
        assignments = []
        for recipient in (owner, colleague):
            blocked = await ingest(
                session,
                f.message(
                    f.schedule_text(recipient.short_name), author=502, thread=f.SCHEDULE_THREAD
                ),
            )
            assignments.append((recipient.id, blocked.parse_result_id))
        await session.commit()

    for employee_id, parse_id in assignments:
        response = await admin.post(
            f"/admin/inbox/{parse_id}/assign-schedule",
            json={"employee_id": employee_id, "reason": "Подтвердили адресата"},
            headers=ADMIN_HEADERS,
        )
        assert response.status_code == 200, response.text

    path = f"/admin/chats/{f.CHAT}/department"
    response = await admin.put(path, json={"department": "laboratory"}, headers=ADMIN_HEADERS)
    assert response.status_code == 200, response.text
    assert response.json()["detail"].endswith("Изменено сотрудников: 0")

    async with maker() as session:
        await ingest(session, f.message(f.daily_text(), author=503))
        await session.commit()

    departments = {e["id"]: e["department"] for e in (await admin.get("/employees")).json()}
    assert departments[owner.id] == "software"
    assert departments[colleague.id] == "laboratory"

    response = await admin.put(path, json={"department": "software"}, headers=ADMIN_HEADERS)
    assert response.status_code == 200, response.text
    assert response.json()["detail"].endswith("Изменено сотрудников: 1")


async def test_assignment_keeps_late_change_for_review_after_reparse(admin, maker):
    async with maker() as session:
        await f.forum(session)
        owner = await f.employee(session, tg_id=501)
        await f.employee(session, "Петров П.П.", tg_id=502)
        await ingest(
            session,
            f.message(f.schedule_text(), thread=f.SCHEDULE_THREAD, sent_at=NOW - timedelta(days=1)),
        )
        await ingest(session, f.message(f.daily_text("26.10.2026", "10:30 - 18:00")))
        blocked = await ingest(
            session,
            f.message(
                f.schedule_text(Пн="11:00-18:00", Вт="10:00-18:00"),
                author=502,
                thread=f.SCHEDULE_THREAD,
            ),
        )
        await session.commit()

    assigned = await admin.post(
        f"/admin/inbox/{blocked.parse_result_id}/assign-schedule",
        json={"employee_id": owner.id, "reason": "Уточнили адресата расписания"},
        headers=ADMIN_HEADERS,
    )
    assert assigned.status_code == 200, assigned.text
    [pending] = (await admin.get("/inbox")).json()["items"]
    reparsed = await admin.post(
        f"/admin/inbox/{pending['parse']['id']}/reparse", headers=ADMIN_HEADERS
    )
    assert reparsed.status_code == 200
    [item] = (await admin.get("/inbox")).json()["items"]
    assert item["parse"]["employee"]["id"] == owner.id
    assert {issue["code"] for issue in item["parse"]["issues"]} == {
        "schedule_admin_assigned",
        "late_change",
    }
    assert item["plan_change"]["late_change"] is True
    assert item["plan_change"]["days"][0]["current"]["late_sec"] == 1800
    assert item["plan_change"]["days"][0]["if_accepted"]["late_sec"] == 0

    accepted = await admin.post(
        f"/admin/inbox/{item['parse']['id']}/resolve",
        json={"resolution": "accepted"},
        headers=ADMIN_HEADERS,
    )
    assert accepted.status_code == 200, accepted.text
    week = (await admin.get("/weeks/2026/44")).json()
    [row] = [row for row in week["rows"] if row["employee"]["id"] == owner.id]
    assert row["cells"][0]["late_sec"] == 0
    assert row["cells"][0]["fact"] == item["plan_change"]["days"][0]["current"]["fact"]


async def test_later_edit_requires_separate_approval_and_preserves_saved_plan(admin, maker):
    original = f.message(f.schedule_text(), author=502, thread=f.SCHEDULE_THREAD)
    async with maker() as session:
        await f.forum(session)
        owner = await f.employee(session, tg_id=501)
        sender = await f.employee(session, "Петров П.П.", tg_id=502)
        blocked = await ingest(session, original)
        await session.commit()

    data = {"employee_id": owner.id, "reason": "Подтверждён первоначальный текст"}
    assigned = await admin.post(
        f"/admin/inbox/{blocked.parse_result_id}/assign-schedule", json=data, headers=ADMIN_HEADERS
    )
    assert assigned.status_code == 200, assigned.text
    parsed = (await admin.get(f"/messages/{blocked.raw_message_id}")).json()["parses"][-1]
    reparsed = await admin.post(f"/admin/inbox/{parsed['id']}/reparse", headers=ADMIN_HEADERS)
    assert reparsed.status_code == 200, reparsed.text
    assert (await admin.get("/inbox")).json()["total"] == 0

    async with maker() as session:
        blocked_edit = await ingest(
            session,
            f.message(
                f.schedule_text(Пн="12:00-18:00"),
                author=502,
                thread=f.SCHEDULE_THREAD,
                message_id=original.message_id,
                edited=True,
            ),
        )
        assert blocked_edit.status is ParseStatus.FAILED
        [plan] = await current_plans(session, NOW.date(), NOW.date())
        assert plan.employee_id == owner.id
        assert plan.days[0].start_sec == 10 * 3600
        own_edit = await ingest(
            session,
            f.message(
                f.schedule_text("Петров П.П."),
                author=502,
                thread=f.SCHEDULE_THREAD,
                message_id=original.message_id,
                edited=True,
            ),
        )
        assert own_edit.employee_id == sender.id
        assert {p.employee_id for p in await current_plans(session, NOW.date(), NOW.date())} == {
            owner.id,
            sender.id,
        }
        await session.commit()

    stale = await admin.post(
        f"/admin/inbox/{blocked_edit.parse_result_id}/assign-schedule",
        json=data,
        headers=ADMIN_HEADERS,
    )
    assert stale.status_code == 409


async def test_misspelled_name_can_be_confirmed_explicitly(admin, maker):
    async with maker() as session:
        await f.forum(session)
        owner = await f.employee(session, tg_id=501)
        await f.employee(session, "Петров П.П.", tg_id=502)
        blocked = await ingest(
            session,
            f.message(f.schedule_text("Иванов Я.Я."), author=502, thread=f.SCHEDULE_THREAD),
        )
        assert "schedule_person_mismatch" in {issue.code for issue in blocked.issues}
        await session.commit()
    response = await admin.post(
        f"/admin/inbox/{blocked.parse_result_id}/assign-schedule",
        json={"employee_id": owner.id, "reason": "В тексте опечатка в инициалах"},
        headers=ADMIN_HEADERS,
    )
    assert response.status_code == 200, response.text
    async with maker() as session:
        [plan] = await current_plans(session, date(2026, 10, 26), date(2026, 11, 1))
        assert plan.employee_id == owner.id


async def test_reparse_assigned_schedule_keeps_newer_own_plan(admin, maker):
    async with maker.begin() as session:
        await f.forum(session)
        owner = await f.employee(session, tg_id=501)
        await f.employee(session, "Петров П.П.", tg_id=502)
        blocked = await ingest(
            session,
            f.message(f.schedule_text(), author=502, thread=f.SCHEDULE_THREAD),
        )
    assigned = await admin.post(
        f"/admin/inbox/{blocked.parse_result_id}/assign-schedule",
        json={"employee_id": owner.id, "reason": "Уточнили адресата расписания"},
        headers=ADMIN_HEADERS,
    )
    assert assigned.status_code == 200, assigned.text
    previously_assigned = (await admin.get(f"/messages/{blocked.raw_message_id}")).json()["parses"][
        -1
    ]

    async with maker.begin() as session:
        own = await ingest(
            session,
            f.message(
                f.schedule_text().replace("задача один", "актуальная задача"),
                author=501,
                thread=f.SCHEDULE_THREAD,
                sent_at=NOW + timedelta(hours=1),
            ),
        )
    reparsed = await admin.post(
        f"/admin/inbox/{previously_assigned['id']}/reparse", headers=ADMIN_HEADERS
    )
    assert reparsed.status_code == 200, reparsed.text
    async with maker() as session:
        [plan] = await current_plans(session, NOW.date(), NOW.date())
        assert plan.parse_result_id == own.parse_result_id
        assert [task.text for task in plan.tasks] == ["актуальная задача", "задача два"]


async def test_assign_schedule_rechecks_newer_own_plan_on_version_conflict(
    admin, maker, monkeypatch
):
    async with maker.begin() as session:
        await f.forum(session)
        owner = await f.employee(session, tg_id=501)
        await f.employee(session, "Петров П.П.", tg_id=502)
        blocked = await ingest(
            session,
            f.message(f.schedule_text(), author=502, thread=f.SCHEDULE_THREAD),
        )
    guarded = asyncio.Event()
    let_assign_proceed = asyncio.Event()
    check_freshness = ingestion._has_newer_plan
    checks = []

    async def wait_on_first_check(*args):
        current_is_newer = await check_freshness(*args)
        checks.append(current_is_newer)
        if len(checks) == 1:
            guarded.set()
            await let_assign_proceed.wait()
        return current_is_newer

    monkeypatch.setattr(ingestion, "_has_newer_plan", wait_on_first_check)
    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        assignment = tasks.create_task(
            admin.post(
                f"/admin/inbox/{blocked.parse_result_id}/assign-schedule",
                json={"employee_id": owner.id, "reason": "Уточнили адресата расписания"},
                headers=ADMIN_HEADERS,
            )
        )
        await guarded.wait()
        async with maker.begin() as session:
            own = await ingest(
                session,
                f.message(
                    f.schedule_text().replace("задача один", "актуальная задача"),
                    author=501,
                    thread=f.SCHEDULE_THREAD,
                    sent_at=NOW + timedelta(hours=1),
                ),
            )
        let_assign_proceed.set()

    assert checks == [False, True]
    assert assignment.result().status_code == 409
    assert "более свежее расписание" in assignment.result().json()["detail"]
    [pending] = (await admin.get("/inbox")).json()["items"]
    assert pending["parse"]["id"] == blocked.parse_result_id
    async with maker() as session:
        [plan] = await current_plans(session, NOW.date(), NOW.date())
        assert plan.parse_result_id == own.parse_result_id


async def test_reparse_observes_concurrent_ignore_of_assigned_plan(admin, maker):
    async with maker.begin() as session:
        await f.forum(session)
        owner = await f.employee(session, tg_id=501)
        await f.employee(session, "Петров П.П.", tg_id=502)
        blocked = await ingest(
            session,
            f.message(f.schedule_text(), author=502, thread=f.SCHEDULE_THREAD),
        )
    assigned = await admin.post(
        f"/admin/inbox/{blocked.parse_result_id}/assign-schedule",
        json={"employee_id": owner.id, "reason": "Уточнили адресата расписания"},
        headers=ADMIN_HEADERS,
    )
    assert assigned.status_code == 200, assigned.text
    parse_id = (await admin.get(f"/messages/{blocked.raw_message_id}")).json()["parses"][-1]["id"]
    reparse_pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def reparse():
        async with maker.begin() as session:
            reparse_pid.set_result(await session.scalar(select(func.pg_backend_pid())))
            return await manual.reparse(
                session, parse_id, await load_settings(session), actor="test"
            )

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks, maker.begin() as session:
        await manual.resolve_parse(session, parse_id, Resolution.IGNORED, actor="test")
        await session.flush()
        reparsed = tasks.create_task(reparse())
        pid = await reparse_pid
        # Подтверждаем ожидание блокировки на сервере, а не по задержке задачи Python.
        while not await session.scalar(select(func.pg_blocking_pids(pid))):  # noqa: ASYNC110
            await asyncio.sleep(0.01)

    assert reparsed.result().status is ParseStatus.FAILED
    async with maker() as session:
        assert await current_plans(session, NOW.date(), NOW.date()) == []


async def test_ignoring_daily_edit_keeps_previous_assigned_plan(admin, maker):
    message = f.message(f.schedule_text(), author=502, thread=f.SCHEDULE_THREAD)
    async with maker.begin() as session:
        await f.forum(session)
        owner = await f.employee(session, tg_id=501)
        await f.employee(session, "Петров П.П.", tg_id=502)
        blocked = await ingest(session, message)
    assigned = await admin.post(
        f"/admin/inbox/{blocked.parse_result_id}/assign-schedule",
        json={"employee_id": owner.id, "reason": "Уточнили адресата расписания"},
        headers=ADMIN_HEADERS,
    )
    assert assigned.status_code == 200, assigned.text

    async with maker.begin() as session:
        edit = await ingest(
            session,
            f.message(
                f.daily_text("26.10.2026", e=None),
                author=502,
                thread=f.SCHEDULE_THREAD,
                message_id=message.message_id,
                edited=True,
            ),
        )
        assert edit.kind is MessageKind.DAILY
        assert edit.status is ParseStatus.PARTIAL
        await manual.resolve_parse(session, edit.parse_result_id, Resolution.IGNORED, actor="test")
        [plan] = await current_plans(session, NOW.date(), NOW.date())
        assert plan.employee_id == owner.id
