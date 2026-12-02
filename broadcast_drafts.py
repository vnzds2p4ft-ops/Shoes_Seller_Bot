
import aiohttp
import logging

from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from broadcast_builder import get_config

from broadcast_audience import (
    AUDIENCES,
    check_admin,
    get_owned_draft
)

from broadcast_preview import send_preview


router = Router()

PAGE_SIZE = 5

KYIV = ZoneInfo("Europe/Kyiv")


async def get_drafts(admin_id):

    url, headers = get_config()

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    drafts = []

    offset = 0

    limit = 100

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        while True:

            async with session.get(
                url,
                params={
                    "admin_id": f"eq.{admin_id}",
                    "status": "eq.draft",
                    "select": (
                        "id,message_text,"
                        "photo_file_id,audience,"
                        "created_at,"
                        "include_catalog_button"
                    ),
                    "order": "id.desc",
                    "limit": str(limit),
                    "offset": str(offset)
                }
            ) as response:

                response.raise_for_status()

                rows = await response.json()

            if not rows:
                break

            drafts.extend(rows)

            offset += len(rows)

    return drafts


def format_date(value):

    if not value:
        return "—"

    try:

        date = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        return date.astimezone(
            KYIV
        ).strftime("%d.%m.%Y %H:%M")

    except (ValueError, TypeError):

        return "—"


def short_text(text, limit=40):

    text = " ".join(
        (text or "").split()
    )

    if not text:
        return "Без тексту"

    if len(text) > limit:

        return text[:limit] + "…"

    return text


def drafts_text(drafts, page):

    total = len(drafts)

    if not total:

        return (
            "📋 МОЇ ЧЕРНЕТКИ\n\n"
            "У тебе поки немає "
            "збережених чернеток.\n\n"
            "Створи нову розсилку."
        )

    pages = (
        total + PAGE_SIZE - 1
    ) // PAGE_SIZE

    start = page * PAGE_SIZE

    current = drafts[
        start:start + PAGE_SIZE
    ]

    lines = [
        "📋 МОЇ ЧЕРНЕТКИ",
        "",
        f"Збережено чернеток: {total}",
        f"Сторінка: {page + 1}/{pages}",
        ""
    ]

    for draft in current:

        icon = (
            "📸"
            if draft.get("photo_file_id")
            else "📝"
        )

        audience = AUDIENCES.get(
            draft.get("audience", "test"),
            "Невідома аудиторія"
        )

        lines.extend([
            f"{icon} Чернетка №{draft['id']}",
            short_text(
                draft.get("message_text"),
                80
            ),
            f"👥 {audience}",
            (
                "📅 "
                + format_date(
                    draft.get("created_at")
                )
            ),
            ""
        ])

    lines.append(
        "Обери чернетку для продовження:"
    )

    return "\n".join(lines)


def drafts_keyboard(drafts, page):

    kb = InlineKeyboardBuilder()

    total = len(drafts)

    pages = max(
        1,
        (total + PAGE_SIZE - 1)
        // PAGE_SIZE
    )

    start = page * PAGE_SIZE

    current = drafts[
        start:start + PAGE_SIZE
    ]

    for draft in current:

        draft_id = draft["id"]

        icon = (
            "📸"
            if draft.get("photo_file_id")
            else "📝"
        )

        title = short_text(
            draft.get("message_text"),
            25
        )

        kb.button(
            text=f"{icon} №{draft_id} — {title}",
            callback_data=f"bd:open:{draft_id}"
        )

    if page > 0:

        kb.button(
            text="⬅️ Попередня сторінка",
            callback_data=f"bd:page:{page - 1}"
        )

    if page + 1 < pages:

        kb.button(
            text="Наступна сторінка ➡️",
            callback_data=f"bd:page:{page + 1}"
        )

    kb.button(
        text="🔄 Оновити список",
        callback_data=f"bd:page:{page}"
    )

    kb.button(
        text="📝 Створити розсилку",
        callback_data="ab:create"
    )

    kb.button(
        text="⬅️ До розсилок",
        callback_data="ap:broadcast"
    )

    kb.adjust(1)

    return kb.as_markup()


async def show_drafts(
    message,
    admin_id,
    page=0
):

    drafts = await get_drafts(
        admin_id
    )

    pages = max(
        1,
        (len(drafts) + PAGE_SIZE - 1)
        // PAGE_SIZE
    )

    page = max(
        0,
        min(page, pages - 1)
    )

    text = drafts_text(
        drafts,
        page
    )

    keyboard = drafts_keyboard(
        drafts,
        page
    )

    try:

        await message.edit_text(
            text,
            reply_markup=keyboard,
            parse_mode=None
        )

    except TelegramBadRequest as error:

        if (
            "message is not modified"
            not in str(error).lower()
        ):

            raise


async def show_error(message):

    kb = InlineKeyboardBuilder()

    kb.button(
        text="🔄 Спробувати ще раз",
        callback_data="ab:drafts"
    )

    kb.button(
        text="⬅️ До розсилок",
        callback_data="ap:broadcast"
    )

    kb.adjust(1)

    await message.answer(
        "⚠️ Не вдалося завантажити чернетки.",
        reply_markup=kb.as_markup()
    )


@router.callback_query(
    F.data == "ab:drafts"
)
async def open_drafts(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        await show_drafts(
            callback.message,
            callback.from_user.id
        )

    except Exception:

        logging.exception(
            "Open broadcast drafts error"
        )

        await show_error(
            callback.message
        )


@router.callback_query(
    F.data.startswith("bd:page:")
)
async def change_page(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        page = int(
            callback.data.split(":")[-1]
        )

        await show_drafts(
            callback.message,
            callback.from_user.id,
            page
        )

    except Exception:

        logging.exception(
            "Broadcast drafts page error"
        )

        await show_error(
            callback.message
        )


@router.callback_query(
    F.data.startswith("bd:open:")
)
async def open_saved_draft(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        draft_id = int(
            callback.data.split(":")[-1]
        )

        draft = await get_owned_draft(
            draft_id,
            callback.from_user.id
        )

        if not draft:

            await callback.message.answer(
                "⚠️ Чернетка недоступна "
                "або вже скасована."
            )

            await show_drafts(
                callback.message,
                callback.from_user.id
            )

            return

        await send_preview(
            callback.message,
            draft
        )

    except Exception:

        logging.exception(
            "Open saved draft error"
        )

        await show_error(
            callback.message
        )
