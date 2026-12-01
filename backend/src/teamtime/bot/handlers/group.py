"""Группа-форум: разбор сообщений и правок, реакции, /bind. Никаких разборок в теме."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from weakref import WeakValueDictionary

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from aiohttp_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from teamtime.bot.feedback import accepted_text, group_feedback
from teamtime.bot.reactions import set_reaction
from teamtime.bot.richtext import rich_plain_text
from teamtime.core.config import Settings
from teamtime.core.logging import get_logger
from teamtime.db.models import BotChat, RawMessage, Source, TopicBinding, TopicKind
from teamtime.parsing import MessageKind
from teamtime.services import audit, diagnostics
from teamtime.services.ingest import IncomingMessage, IngestOutcome, ingest
from teamtime.services.settings import AppSettings

log = get_logger(__name__)
router = Router(name="group")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))
router.edited_message.filter(F.chat.type.in_({"group", "supergroup"}))

BIND_KINDS = {
    "расписание": TopicKind.SCHEDULE,
    "schedule": TopicKind.SCHEDULE,
    "виклики": TopicKind.SCHEDULE,
    "weekly": TopicKind.SCHEDULE,
    "дейлики": TopicKind.DAILY,
    "дейли": TopicKind.DAILY,
    "daily": TopicKind.DAILY,
}
CLEANUP_SECONDS = 20
_MESSAGE_LOCKS: WeakValueDictionary[tuple[int, int, int], asyncio.Lock] = WeakValueDictionary()
DELIVERY_ERRORS = (TelegramAPIError, ProxyConnectionError, ProxyError, ProxyTimeoutError)


def incoming(message: Message, *, edited: bool = False) -> IncomingMessage:
    user = message.from_user
    return IncomingMessage(
        chat_id=message.chat.id,
        message_id=message.message_id,
        thread_id=message.message_thread_id if message.is_topic_message else None,
        text=message_text(message),
        sent_at=message.date,
        edited_at=datetime.fromtimestamp(message.edit_date, UTC)
        if edited and message.edit_date
        else None,
        author_id=user.id if user and not user.is_bot else None,
        author_name=user.full_name
        if user
        else (message.sender_chat.title or "" if message.sender_chat else ""),
        author_username=user.username if user else None,
        source=Source.TELEGRAM,
        chat_title=message.chat.title or "",
        is_forum=bool(message.chat.is_forum),
    )


def message_text(message: Message) -> str:
    """Текст сообщения; у «богатого» (списки, заголовки) — собранный из блоков."""
    if message.text or message.caption:
        return message.text or message.caption or ""
    return rich_plain_text(message.rich_message) if message.rich_message else ""


async def give_feedback(
    bot: Bot,
    message: Message,
    outcome: IngestOutcome,
    settings: AppSettings,
    session: AsyncSession,
    config: Settings,
) -> None:
    fb = group_feedback(outcome, settings, bot_username=config.bot_username)
    raw = await session.get(RawMessage, outcome.raw_message_id) if outcome.raw_message_id else None

    # После сетевого сбоя повтор исправленного дейлика может удалить старое предупреждение.
    if (
        raw
        and raw.bot_reply_message_id
        and not outcome.needs_attention
        and (outcome.changed or outcome.kind is MessageKind.DAILY)
    ):
        try:
            deleted = await bot.delete_message(message.chat.id, raw.bot_reply_message_id)
        except DELIVERY_ERRORS as exc:
            deleted = (
                isinstance(exc, TelegramBadRequest)
                and "message to delete not found" in exc.message.casefold()
            )
            if not deleted:
                log.warning(
                    "bot.warning_delete_failed", raw_message_id=raw.id, error=type(exc).__name__
                )
        if deleted:
            raw.bot_reply_message_id = None

    reply = fb.reply
    if fb.reaction:
        delivery = await diagnostics.begin_delivery(
            session,
            "reaction",
            employee_id=outcome.employee_id,
            raw_message_id=outcome.raw_message_id,
        )

        async def attempted(attempt: int) -> None:
            delivery.attempts = attempt
            await session.commit()

        try:
            sent_reaction = await set_reaction(
                bot, message.chat.id, message.message_id, fb.reaction, attempted
            )
        except TelegramBadRequest as exc:
            # Реакции выключены в чате или эмодзи недоступно — короткий ответ вместо реакции.
            log.warning("bot.reaction_failed", error=str(exc))
            await diagnostics.finish_delivery(session, delivery, "failed", type(exc).__name__)
            reply = reply or (accepted_text(outcome) if not outcome.needs_attention else None)
        except DELIVERY_ERRORS as exc:
            await diagnostics.finish_delivery(session, delivery, "failed", type(exc).__name__)
        else:
            await diagnostics.finish_delivery(
                session,
                delivery,
                "sent" if sent_reaction else "unknown",
                None if sent_reaction else "TransientFailure",
            )
    if reply and outcome.needs_attention and raw and raw.bot_reply_message_id:
        delivery = await diagnostics.begin_delivery(
            session,
            "reply_edit",
            employee_id=outcome.employee_id,
            raw_message_id=outcome.raw_message_id,
        )
        delivery.attempts = 1
        await session.commit()
        try:
            await bot.edit_message_text(
                reply,
                chat_id=message.chat.id,
                message_id=raw.bot_reply_message_id,
                disable_web_page_preview=True,
            )
        except DELIVERY_ERRORS as exc:
            state = (
                "sent"
                if isinstance(exc, TelegramBadRequest) and "message is not modified" in str(exc)
                else "unknown"
            )
            await diagnostics.finish_delivery(session, delivery, state, type(exc).__name__)
        else:
            await diagnostics.finish_delivery(session, delivery, "sent")
        return
    if reply:
        delivery = await diagnostics.begin_delivery(
            session, "reply", employee_id=outcome.employee_id, raw_message_id=outcome.raw_message_id
        )
        delivery.attempts = 1
        await session.commit()
        try:
            sent = await message.reply(reply, disable_web_page_preview=True)
        except DELIVERY_ERRORS as exc:
            await diagnostics.finish_delivery(session, delivery, "unknown", type(exc).__name__)
            return
        if raw and outcome.needs_attention:
            raw.bot_reply_message_id = sent.message_id
        await diagnostics.finish_delivery(session, delivery, "sent")


@router.message(Command("bind", "unbind"))
async def bind(message: Message, command: CommandObject, bot: Bot, session: AsyncSession) -> None:
    user = message.from_user
    if user is None:
        return
    member = await bot.get_chat_member(message.chat.id, user.id)
    if member.status not in {"creator", "administrator"}:
        await _short_reply(message, "Привязывать темы могут только админы чата.")
        return
    thread_id = message.message_thread_id if message.is_topic_message else None
    if await session.get(BotChat, message.chat.id) is None:
        session.add(
            BotChat(
                chat_id=message.chat.id,
                title=message.chat.title or "",
                is_forum=bool(message.chat.is_forum),
            )
        )
        await session.flush()
    existing = await session.scalar(
        select(TopicBinding).where(
            TopicBinding.chat_id == message.chat.id,
            TopicBinding.thread_id.is_(None)
            if thread_id is None
            else TopicBinding.thread_id == thread_id,
        )
    )
    actor = f"bot:{user.id}"
    if command.command == "unbind":
        if existing:
            await audit.record(
                session,
                actor=actor,
                action="topic.unbind",
                entity_type="topic_binding",
                entity_id=existing.id,
                before={"kind": existing.kind.value},
            )
            await session.delete(existing)
        await _short_reply(message, "Тема отвязана.")
        return
    kind = BIND_KINDS.get((command.args or "").strip().lower())
    if kind is None:
        await _short_reply(message, "Использование: /bind расписание или /bind дейлики")
        return
    if existing:
        existing.kind = kind
    else:
        existing = TopicBinding(
            chat_id=message.chat.id, thread_id=thread_id, kind=kind, title=_topic_title(message)
        )
        session.add(existing)
    await session.flush()
    await audit.record(
        session,
        actor=actor,
        action="topic.bind",
        entity_type="topic_binding",
        entity_id=existing.id,
        after={"kind": kind.value, "thread_id": thread_id},
    )
    label = "расписаний" if kind is TopicKind.SCHEDULE else "дейликов"
    chat = await session.get(BotChat, message.chat.id)
    if chat is None or not chat.approved:
        await _short_reply(
            message,
            f"Тема для {label} записана, но чат ещё не разрешён. Админ разрешит его на сайте: "
            "«Админка → Telegram». До этого бот не принимает сообщения из чата.",
        )
        return
    await _short_reply(message, f"Готово: эта тема — для {label}.")


def _topic_title(message: Message) -> str:
    reply = message.reply_to_message
    if reply and reply.forum_topic_created:
        return reply.forum_topic_created.name
    return ""


async def _short_reply(message: Message, text: str) -> None:
    """Служебный ответ, который сам исчезает вместе с командой."""
    sent = await message.reply(text)

    async def cleanup() -> None:
        await asyncio.sleep(CLEANUP_SECONDS)
        for msg in (sent, message):
            with contextlib.suppress(TelegramAPIError):
                await msg.delete()

    asyncio.get_running_loop().create_task(cleanup())


HAS_TEXT = F.text | F.caption | F.rich_message


@router.message(HAS_TEXT, ~F.text.startswith("/"))
async def on_message(
    message: Message, bot: Bot, session: AsyncSession, settings: AppSettings, config: Settings
) -> None:
    await process_message(message, bot, session, settings, config)


@router.edited_message(HAS_TEXT)
async def on_edit(
    message: Message, bot: Bot, session: AsyncSession, settings: AppSettings, config: Settings
) -> None:
    await process_message(message, bot, session, settings, config, edited=True)


async def process_message(
    message: Message,
    bot: Bot,
    session: AsyncSession,
    settings: AppSettings,
    config: Settings,
    *,
    edited: bool = False,
) -> None:
    # Сообщение и его правки обрабатываются последовательно: старый повтор не затрёт новую реакцию.
    key = (bot.id, message.chat.id, message.message_id)
    lock = _MESSAGE_LOCKS.setdefault(key, asyncio.Lock())
    async with lock:
        outcome = await ingest(session, incoming(message, edited=edited), settings)
        await session.commit()
        await give_feedback(bot, message, outcome, settings, session, config)
        await (
            session.commit()
        )  # Ссылка на предупреждение видна следующей правке до снятия блокировки.


@router.message(~HAS_TEXT)
@router.edited_message(~HAS_TEXT)
async def on_no_text(message: Message) -> None:
    """Разбирать нечего, но след в логе нужен: новый формат Telegram не потеряется молча."""
    log.info(
        "message.no_text",
        chat_id=message.chat.id,
        message_id=message.message_id,
        thread_id=message.message_thread_id,
        content_type=message.content_type,
    )
