"""Приём сообщений: исходники, версии, сопоставление, правки, идемпотентность."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import date

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from teamtime.db.models import (
    Daily,
    ParseResultRow,
    RawMessage,
    RawMessageVersion,
    Resolution,
    SchedulePlan,
    Source,
    TelegramIdentity,
)
from teamtime.parsing import MessageKind, ParseStatus
from teamtime.services import ingest as ingestion
from teamtime.services.facts import current_dailies, current_plans
from teamtime.services.ingest import ingest
from teamtime.services.manual import link_identity, reparse, reparse_pending, resolve_parse
from teamtime.services.settings import AppSettings
from tests import factories as f

pytestmark = pytest.mark.db
SETTINGS = AppSettings()


async def count(session: AsyncSession, model: type) -> int:
    return await session.scalar(select(func.count()).select_from(model)) or 0


async def test_schedule_requires_sender_link_even_when_name_matches(session: AsyncSession) -> None:
    await f.forum(session)
    ivanov = await f.employee(session, "Иванов И.И.")
    out = await ingest(session, f.message(f.schedule_text(), thread=f.SCHEDULE_THREAD, name="😎"))
    assert out.kind is MessageKind.SCHEDULE
    assert out.status is ParseStatus.PARTIAL
    assert out.employee_id is None
    assert out.needs_attention
    plans = await current_plans(session, date(2026, 10, 26), date(2026, 11, 1))
    assert plans == []
    # Отправитель не был привязан — бот предложил кандидата, но не привязал сам.
    identity = await session.scalar(select(TelegramIdentity))
    assert identity is not None
    assert identity.employee_id is None
    assert identity.suggested_employee_id == ivanov.id
    await link_identity(session, identity.id, ivanov.id, SETTINGS, actor="admin")
    plans = await current_plans(session, date(2026, 10, 26), date(2026, 11, 1))
    assert len(plans) == 1 and plans[0].employee_id == ivanov.id


async def test_daily_requires_linked_identity_then_reprocesses(session: AsyncSession) -> None:
    await f.forum(session)
    ivanov = await f.employee(session, "Иванов И.И.")
    out = await ingest(session, f.message(f.daily_text(), author=777))
    assert out.employee_unresolved
    assert out.needs_attention
    assert "identity_not_linked" in {i.code for i in out.issues}
    assert await count(session, Daily) == 0
    row = await session.get(ParseResultRow, out.parse_result_id)
    assert row is not None and row.resolution is Resolution.PENDING

    identity = await session.scalar(
        select(TelegramIdentity).where(TelegramIdentity.telegram_user_id == 777)
    )
    assert identity is not None
    report = await link_identity(session, identity.id, ivanov.id, SETTINGS, actor="admin")
    assert report.reprocessed == 1
    dailies = await current_dailies(session, date(2026, 10, 23), date(2026, 10, 23))
    assert len(dailies) == 1
    assert dailies[0].employee_id == ivanov.id
    assert dailies[0].efficiency == 80


async def test_linking_sender_checks_already_published_daily(session: AsyncSession) -> None:
    await f.forum(session)
    employee = await f.employee(session, tg_id=501)
    day = date(2026, 10, 23)
    await ingest(session, f.message(f.daily_text(e=60)))
    unlinked = await ingest(session, f.message(f.daily_text(e=85), author=777))
    assert unlinked.employee_unresolved
    assert {issue.code for issue in unlinked.problems} == {"identity_not_linked"}
    [original] = await current_dailies(session, day, day, [employee.id])
    assert original.efficiency == 60

    identity = await session.scalar(
        select(TelegramIdentity).where(TelegramIdentity.telegram_user_id == 777)
    )
    assert identity is not None
    report = await link_identity(session, identity.id, employee.id, SETTINGS, actor="admin")
    [outcome] = report.outcomes
    assert outcome.status is ParseStatus.PARTIAL
    assert {issue.code for issue in outcome.problems} == {"duplicate_daily"}
    row = await session.get(ParseResultRow, outcome.parse_result_id)
    assert row is not None and row.is_latest and row.resolution is Resolution.PENDING
    [current] = await current_dailies(session, day, day, [employee.id])
    assert current.id != original.id
    assert (current.version, current.efficiency, current.parse_result_id) == (2, 85, row.id)


async def test_resend_same_text_is_idempotent(session: AsyncSession) -> None:
    await f.forum(session)
    await f.employee(session, tg_id=501)
    msg = f.message(f.daily_text())
    first = await ingest(session, msg)
    again = await ingest(session, msg)
    assert again.changed is False
    assert again.parse_result_id == first.parse_result_id
    assert await count(session, RawMessage) == 1
    assert await count(session, RawMessageVersion) == 1
    assert await count(session, Daily) == 1


async def test_edit_creates_new_versions_and_keeps_history(session: AsyncSession) -> None:
    await f.forum(session)
    await f.employee(session, tg_id=501)
    msg = f.message(f.daily_text(e=70), message_id=42)
    await ingest(session, msg)
    edited = f.message(f.daily_text(e=90), message_id=42, edited=True)
    out = await ingest(session, edited)
    assert out.is_edit
    assert out.status is ParseStatus.OK
    versions = list(
        await session.scalars(select(RawMessageVersion).order_by(RawMessageVersion.version))
    )
    assert [v.version for v in versions] == [1, 2]
    assert "Эффективность: 70%" in versions[0].text  # исходник не перезаписан
    dailies = list(await session.scalars(select(Daily).order_by(Daily.version)))
    assert [(d.version, d.efficiency, d.retracted_at is None, d.edited) for d in dailies] == [
        (1, 70, False, False),
        (2, 90, True, True),
    ]
    current = await current_dailies(session, date(2026, 10, 23), date(2026, 10, 23))
    assert current[0].efficiency == 90


async def test_edit_moving_date_restores_previous_version_on_old_date(
    session: AsyncSession,
) -> None:
    await f.forum(session)
    await f.employee(session, tg_id=501)
    await ingest(session, f.message(f.daily_text("22.10.2026", e=60), message_id=1))
    await ingest(
        session, f.message(f.daily_text("22.10.2026", e=75), message_id=2)
    )  # второй за ту же дату
    await ingest(session, f.message(f.daily_text("21.10.2026", e=75), message_id=2, edited=True))
    current = {
        d.work_date: d.efficiency
        for d in await current_dailies(session, date(2026, 10, 20), date(2026, 10, 25))
    }
    assert current == {date(2026, 10, 21): 75, date(2026, 10, 22): 60}


async def test_second_daily_same_date_replaces(session: AsyncSession) -> None:
    await f.forum(session)
    await f.employee(session, tg_id=501)
    await ingest(session, f.message(f.daily_text(e=60)))
    duplicate = await ingest(session, f.message(f.daily_text(spans="11:00 - 19:00", e=60)))
    assert duplicate.status is ParseStatus.PARTIAL
    assert {issue.code for issue in duplicate.problems} == {"duplicate_daily"}
    row = await session.get(ParseResultRow, duplicate.parse_result_id)
    assert row is not None and row.resolution is Resolution.PENDING
    current = await current_dailies(session, date(2026, 10, 23), date(2026, 10, 23))
    assert len(current) == 1
    assert current[0].version == 2
    assert current[0].intervals[0].start_sec == 11 * 3600


async def test_reparse_older_duplicate_keeps_current_daily(session: AsyncSession) -> None:
    await f.forum(session)
    employee = await f.employee(session, tg_id=501)
    day = date(2026, 10, 23)
    await ingest(session, f.message(f.daily_text(e=60)))
    pending = await ingest(session, f.message(f.daily_text(spans="11:00 - 17:00", e=70)))
    newest = await ingest(session, f.message(f.daily_text(spans="12:00 - 18:00", e=90)))
    assert pending.parse_result_id is not None and newest.parse_result_id is not None
    pending_row = await session.get(ParseResultRow, pending.parse_result_id)
    assert pending_row is not None and pending_row.resolution is Resolution.PENDING
    await resolve_parse(session, newest.parse_result_id, Resolution.ACCEPTED, actor="admin")
    [accepted] = await current_dailies(session, day, day, [employee.id])
    accepted_id = accepted.id
    assert accepted.parse_result_id == newest.parse_result_id

    await reparse_pending(session, SETTINGS, actor="admin")
    [after_bulk] = await current_dailies(session, day, day, [employee.id])
    result = await reparse(session, pending.parse_result_id, SETTINGS, actor="admin")
    [after_single] = await current_dailies(session, day, day, [employee.id])
    assert {issue.code for issue in result.problems} == {"duplicate_daily"}
    for current in (after_bulk, after_single):
        assert (current.id, current.efficiency) == (accepted_id, 90)
        assert current.intervals[0].start_sec == 12 * 3600
    assert await count(session, Daily) == 3


async def test_duplicate_daily_warning_is_scoped_to_employee_and_work_date(
    session: AsyncSession,
) -> None:
    await f.forum(session)
    await f.employee(session, tg_id=501)
    await f.employee(session, "Петров П.П.", tg_id=502)
    await ingest(session, f.message(f.daily_text()))
    for msg in (
        f.message(f.daily_text(), author=502),
        f.message(f.daily_text("24.10.2026")),
    ):
        outcome = await ingest(session, msg)
        assert outcome.status is ParseStatus.OK
        assert not outcome.needs_attention


async def test_telegram_duplicate_warns_after_import_but_import_stays_automatic(
    session: AsyncSession,
) -> None:
    await f.forum(session)
    await f.employee(session, tg_id=501)
    for efficiency in (60, 70):
        msg = replace(f.message(f.daily_text(e=efficiency)), source=Source.IMPORT)
        outcome = await ingest(session, msg)
        assert outcome.status is ParseStatus.OK
        row = await session.get(ParseResultRow, outcome.parse_result_id)
        assert row is not None and row.resolution is Resolution.AUTO

    duplicate = await ingest(session, f.message(f.daily_text(e=80)))
    assert duplicate.status is ParseStatus.PARTIAL
    assert {issue.code for issue in duplicate.problems} == {"duplicate_daily"}
    [current] = await current_dailies(session, date(2026, 10, 23), date(2026, 10, 23))
    assert (current.version, current.source, current.efficiency) == (3, Source.TELEGRAM, 80)


async def test_concurrent_dailies_for_same_employee_keep_both_versions(maker, monkeypatch) -> None:
    async with maker() as session:
        await f.forum(session)
        employee = await f.employee(session, tg_id=501)
        session.add(
            TelegramIdentity(telegram_user_id=502, display_name="Автор", employee_id=employee.id)
        )
        await session.commit()

    first_checked = asyncio.Event()
    second_committed = asyncio.Event()
    has_other_daily = ingestion._has_other_daily

    async def wait_after_first_check(*args):
        duplicate = await has_other_daily(*args)
        if not first_checked.is_set():
            assert not duplicate
            # Между проверкой и записью первого сообщения сохраняется второе.
            first_checked.set()
            await second_committed.wait()
        return duplicate

    monkeypatch.setattr(ingestion, "_has_other_daily", wait_after_first_check)

    async def receive(author, efficiency):
        async with maker() as session:
            outcome = await ingest(session, f.message(f.daily_text(e=efficiency), author=author))
            await session.commit()
            return outcome

    async def receive_second():
        await first_checked.wait()
        outcome = await receive(502, 90)
        second_committed.set()
        return outcome

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        started_first = tasks.create_task(receive(501, 60))
        finished_first = tasks.create_task(receive_second())

    assert finished_first.result().status is ParseStatus.OK
    duplicate = started_first.result()
    assert duplicate.status is ParseStatus.PARTIAL
    assert {issue.code for issue in duplicate.problems} == {"duplicate_daily"}
    async with maker() as session:
        assert await count(session, Daily) == 2
        [current] = await current_dailies(session, date(2026, 10, 23), date(2026, 10, 23))
        assert current.version == 2 and current.parse_result_id == duplicate.parse_result_id


async def test_new_schedule_same_week_is_new_plan_version(session: AsyncSession) -> None:
    await f.forum(session)
    await f.employee(session, tg_id=501)
    await ingest(session, f.message(f.schedule_text(), thread=f.SCHEDULE_THREAD))
    await ingest(session, f.message(f.schedule_text(Пн="12:00 - 18:00"), thread=f.SCHEDULE_THREAD))
    plans = list(await session.scalars(select(SchedulePlan).order_by(SchedulePlan.version)))
    assert [p.version for p in plans] == [1, 2]
    current = await current_plans(session, date(2026, 10, 26), date(2026, 11, 1))
    assert current[0].version == 2
    assert current[0].days[0].start_sec == 12 * 3600


async def test_unknown_employee_suggests_candidates(session: AsyncSession) -> None:
    await f.forum(session)
    await f.employee(session, "Иванов И.И.")
    await f.employee(session, "Иванов А.П.")
    out = await ingest(session, f.message(f.schedule_text("Иванов Б.Б."), thread=f.SCHEDULE_THREAD))
    assert out.employee_unresolved
    assert out.status is ParseStatus.PARTIAL
    assert sorted(out.candidates) == ["Иванов А.П.", "Иванов И.И."]
    assert await count(session, SchedulePlan) == 0


async def test_chatter_in_bound_topic_is_stored_but_ignored(session: AsyncSession) -> None:
    await f.forum(session)
    out = await ingest(session, f.message("всем привет, кто сегодня в офисе?"))
    assert out.kind is MessageKind.UNKNOWN
    assert not out.needs_attention
    row = await session.get(ParseResultRow, out.parse_result_id)
    assert row is not None and row.resolution is Resolution.IGNORED


async def test_unrelated_chat_message_is_not_stored(session: AsyncSession) -> None:
    out = await ingest(session, f.message("просто болтовня", thread=999))
    assert out.skipped == "not_relevant"
    assert await count(session, RawMessage) == 0


async def test_hashtag_works_without_topic_binding(session: AsyncSession) -> None:
    await f.employee(session, tg_id=501)
    out = await ingest(session, f.message(f.daily_text(), thread=None))
    assert out.kind is MessageKind.DAILY
    assert out.status is ParseStatus.OK


async def test_failed_message_creates_nothing_but_is_in_inbox(session: AsyncSession) -> None:
    await f.forum(session)
    await f.employee(session, tg_id=501)
    out = await ingest(session, f.message("23.10.2026\nработал весь день\n#дейли"))
    assert out.status is ParseStatus.FAILED
    assert out.needs_attention
    assert await count(session, Daily) == 0
