
import os
import logging

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from admin_stats import fetch_rows
from broadcast_builder import router as broadcast_builder_router
from broadcast_audience import router as broadcast_audience_router
from broadcast_preview import router as broadcast_preview_router
from broadcast_editor import router as broadcast_editor_router
from broadcast_drafts import router as broadcast_drafts_router
from broadcast_sender import router as broadcast_sender_router
from broadcast_history import router as broadcast_history_router
from broadcast_stats import router as broadcast_stats_router


router = Router()

router.include_router(broadcast_builder_router)
router.include_router(broadcast_audience_router)
router.include_router(broadcast_preview_router)
router.include_router(broadcast_editor_router)
router.include_router(broadcast_drafts_router)
router.include_router(broadcast_sender_router)
router.include_router(broadcast_history_router)
router.include_router(broadcast_stats_router)


ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv(
        "ADMIN_IDS", ""
    ).split(",")
    if value.strip().isdigit()
}


async def check_admin(callback):

    if (
        callback.from_user.id not in ADMIN_IDS
        or not callback.message
        or callback.message.chat.type != "private"
    ):

        await callback.answer(
            "⛔ Доступ заборонено.",
            show_alert=True
        )

        return False

    return True


async def get_broadcast_statistics(admin_id):

    users = await fetch_rows(
        "bot_users",
        (
            "user_id,"
            "broadcast_subscribed,"
            "is_blocked"
        ),
        "user_id.asc"
    )

    broadcasts = await fetch_rows(
        "broadcasts",
        "id,status,admin_id",
        "id.desc"
    )

    subscribed = [
        user for user in users
        if user.get("broadcast_subscribed")
    ]

    blocked = [
        user for user in users
        if user.get("is_blocked")
    ]

    available = [
        user for user in subscribed
        if not user.get("is_blocked")
    ]

    drafts = [
        item for item in broadcasts
        if item["status"] == "draft"
        and int(item["admin_id"]) == admin_id
    ]

    completed = [
        item for item in broadcasts
        if item["status"] == "completed"
    ]

    return {
        "total_users": len(users),
        "subscribed": len(subscribed),
        "unsubscribed": (
            len(users) - len(subscribed)
        ),
        "blocked": len(blocked),
        "available": len(available),
        "drafts": len(drafts),
        "completed": len(completed)
    }


def broadcast_text(stats):

    return (
        "📢 РОЗСИЛКИ SHOESSELLER\n\n"

        "👥 АУДИТОРІЯ\n\n"

        f"Всього користувачів: "
        f"{stats['total_users']}\n"

        f"🔔 Підписано: "
        f"{stats['subscribed']}\n"

        f"🔕 Не підписано: "
        f"{stats['unsubscribed']}\n"

        f"🚫 Позначено як заблоковані: "
        f"{stats['blocked']}\n\n"

        f"📨 Доступно для розсилки: "
        f"{stats['available']}\n\n"

        "📊 СТАТИСТИКА РОЗСИЛОК\n\n"

        f"📋 Чернеток: "
        f"{stats['drafts']}\n"

        f"✅ Завершено розсилок: "
        f"{stats['completed']}\n\n"

        "Обери необхідний розділ:"
    )


def broadcast_keyboard(stats):

    kb = InlineKeyboardBuilder()

    kb.button(
        text="📝 Створити розсилку",
        callback_data="ab:create"
    )

    kb.button(
        text=f"📋 Чернетки ({stats['drafts']})",
        callback_data="ab:drafts"
    )

    kb.button(
        text="📊 Історія розсилок",
        callback_data="ab:history"
    )

    kb.button(
        text="📈 Аналітика розсилок",
        callback_data="ab:stats"
    )

    kb.button(
        text="🔄 Оновити інформацію",
        callback_data="ab:refresh"
    )

    kb.button(
        text="⬅️ Адмін-панель",
        callback_data="ap:home"
    )

    kb.adjust(1)

    return kb.as_markup()


async def safe_edit(message, text, keyboard):

    if message.photo:

        await message.answer(
            text,
            reply_markup=keyboard,
            parse_mode=None
        )

        return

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


@router.callback_query(
    F.data.in_({
        "ap:broadcast",
        "ab:refresh"
    })
)
async def open_broadcasts(callback: CallbackQuery):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        stats = await get_broadcast_statistics(
            callback.from_user.id
        )

        await safe_edit(
            callback.message,
            broadcast_text(stats),
            broadcast_keyboard(stats)
        )

    except Exception:

        logging.exception(
            "Broadcast menu error"
        )

        kb = InlineKeyboardBuilder()

        kb.button(
            text="🔄 Спробувати ще раз",
            callback_data="ab:refresh"
        )

        kb.button(
            text="⬅️ Адмін-панель",
            callback_data="ap:home"
        )

        kb.adjust(1)

        await callback.message.answer(
            "⚠️ Не вдалося завантажити "
            "інформацію про розсилки.",
            reply_markup=kb.as_markup()
        )
