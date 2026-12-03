
import os
import aiohttp
import logging

from collections import Counter
from datetime import datetime, timedelta, timezone

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder

from admin_stats import fetch_rows
from broadcast_builder import get_config


router = Router()


ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv(
        "ADMIN_IDS", ""
    ).split(",")
    if value.strip().isdigit()
}


AUDIENCES = {
    "test": "🧪 Тестова розсилка",
    "subscribed": "🔔 Всі підписані",
    "buyers": "🛍 Покупці",
    "regular": "⭐ Постійні покупці",
    "new": "🆕 Нові користувачі"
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


def is_new_user(user):

    value = user.get("first_seen")

    if not value:
        return False

    try:

        first_seen = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        if first_seen.tzinfo is None:

            first_seen = first_seen.replace(
                tzinfo=timezone.utc
            )

        now = datetime.now(timezone.utc)

        return (
            now - timedelta(days=7)
            <= first_seen
            <= now
        )

    except (ValueError, TypeError):

        return False


async def get_audiences():

    # Import at runtime: confirmation imports this module.
    from broadcast_confirmation import CLIENT_BROADCAST_MODE

    allowed_rows = await fetch_rows(
        "broadcast_test_users", "user_id", "user_id.asc"
    )
    allowed_ids = ADMIN_IDS & {
        int(row["user_id"]) for row in allowed_rows
    }
    client_ids = (
        allowed_ids
        if CLIENT_BROADCAST_MODE in {"admin_only", "enabled"}
        else set()
    )

    users = await fetch_rows(
        "bot_users",
        "user_id,first_seen,"
        "broadcast_subscribed,is_blocked",
        "user_id.asc"
    )

    orders = await fetch_rows(
        "orders",
        "id,user_id,status",
        "id.asc"
    )

    completed_orders = Counter(
        int(order["user_id"])
        for order in orders
        if order.get("status") == "completed"
    )

    blocked_ids = {
        int(user["user_id"])
        for user in users
        if user.get("is_blocked")
    }

    audiences = {
        "test": sorted(
            allowed_ids - blocked_ids
        ),
        "subscribed": [],
        "buyers": [],
        "regular": [],
        "new": []
    }

    for user in users:

        if not user.get(
            "broadcast_subscribed"
        ):
            continue

        if user.get("is_blocked"):
            continue

        user_id = int(
            user["user_id"]
        )

        if user_id not in client_ids:
            continue

        audiences["subscribed"].append(
            user_id
        )

        completed = completed_orders.get(
            user_id, 0
        )

        if completed >= 1:

            audiences["buyers"].append(
                user_id
            )

        if completed >= 2:

            audiences["regular"].append(
                user_id
            )

        if is_new_user(user):

            audiences["new"].append(
                user_id
            )

    return {
        key: sorted(set(values))
        for key, values in audiences.items()
    }


async def get_recipients(audience):

    if audience not in AUDIENCES:

        raise ValueError(
            "Unknown audience"
        )

    audiences = await get_audiences()

    return audiences[audience]


async def get_owned_draft(
    draft_id,
    admin_id
):

    url, headers = get_config()

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        async with session.get(
            url,
            params={
                "id": f"eq.{draft_id}",
                "admin_id": f"eq.{admin_id}",
                "status": "eq.draft",
                "select": "*",
                "limit": "1"
            }
        ) as response:

            response.raise_for_status()

            result = await response.json()

            return result[0] if result else None


async def save_audience(
    draft_id,
    admin_id,
    audience
):

    if audience not in AUDIENCES:

        raise ValueError(
            "Unknown audience"
        )

    url, headers = get_config()

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        async with session.patch(
            url,
            params={
                "id": f"eq.{draft_id}",
                "admin_id": f"eq.{admin_id}",
                "status": "eq.draft"
            },
            json={
                "audience": audience
            }
        ) as response:

            response.raise_for_status()

            result = await response.json()

            return result[0] if result else None


def audience_keyboard(
    draft,
    audiences
):

    kb = InlineKeyboardBuilder()

    draft_id = draft["id"]

    selected = draft.get(
        "audience", "test"
    )

    for key, title in AUDIENCES.items():

        count = len(
            audiences.get(key, [])
        )

        prefix = (
            "✅ "
            if key == selected
            else ""
        )

        kb.button(
            text=f"{prefix}{title} ({count})",
            callback_data=(
                f"ba:select:{draft_id}:{key}"
            )
        )

    kb.button(
        text="⬅️ До налаштувань",
        callback_data=f"ba:back:{draft_id}"
    )

    kb.adjust(1)

    return kb.as_markup()



def settings_keyboard(draft_id):

    kb = InlineKeyboardBuilder()

    kb.button(
        text="👁 Передперегляд розсилки",
        callback_data=f"bp:open:{draft_id}"
    )

    kb.button(
        text="👥 Змінити аудиторію",
        callback_data=f"bb:audience:{draft_id}"
    )

    kb.button(
        text="💾 Зберегти та вийти",
        callback_data="ap:broadcast"
    )

    kb.button(
        text="❌ Скасувати чернетку",
        callback_data=f"bb:discard:{draft_id}"
    )

    kb.adjust(1)

    return kb.as_markup()


async def show_settings(
    message,
    draft,
    audiences
):

    audience = draft.get(
        "audience", "test"
    )

    title = AUDIENCES.get(
        audience, audience
    )

    count = len(
        audiences.get(audience, [])
    )

    catalog_button = (
        "увімкнена"
        if draft.get("include_catalog_button")
        else "вимкнена"
    )

    text = (
        "⚙️ НАЛАШТУВАННЯ РОЗСИЛКИ\n\n"
        f"Чернетка №{draft['id']}\n\n"
        f"👥 Аудиторія: {title}\n"
        f"📨 Отримувачів: {count}\n"
        f"🔗 Кнопка каталогу: {catalog_button}\n\n"
        "Розсилку ще не відправлено."
    )

    await message.edit_text(
        text,
        reply_markup=settings_keyboard(
            draft["id"]
        ),
        parse_mode=None
    )


@router.callback_query(
    F.data.startswith("bb:audience:")
)
async def open_audience(callback: CallbackQuery):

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
                "⚠️ Чернетка недоступна."
            )

            return

        audiences = await get_audiences()

        await callback.message.edit_text(
            "👥 ОБЕРИ АУДИТОРІЮ\n\n"
            f"Чернетка №{draft_id}\n\n"
            "Обери отримувачів розсилки.\n\n"
            "Клієнтські розсилки отримують "
            "лише підписані користувачі.",
            reply_markup=audience_keyboard(
                draft,
                audiences
            )
        )

    except Exception:

        logging.exception(
            "Open broadcast audience error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося завантажити аудиторію."
        )


@router.callback_query(
    F.data.startswith("ba:select:")
)
async def select_audience(callback: CallbackQuery):

    if not await check_admin(callback):
        return

    try:

        _, _, draft_id, audience = (
            callback.data.split(":")
        )

        draft_id = int(draft_id)

        if audience not in AUDIENCES:

            await callback.answer(
                "⚠️ Невідома аудиторія.",
                show_alert=True
            )

            return

        await callback.answer()

        draft = await save_audience(
            draft_id,
            callback.from_user.id,
            audience
        )

        if not draft:

            await callback.message.answer(
                "⚠️ Чернетка недоступна."
            )

            return

        audiences = await get_audiences()

        await show_settings(
            callback.message,
            draft,
            audiences
        )

    except Exception:

        logging.exception(
            "Select broadcast audience error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося підтвердити "
            "збереження аудиторії."
        )


@router.callback_query(
    F.data.startswith("ba:back:")
)
async def back_to_settings(callback: CallbackQuery):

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
                "⚠️ Чернетка недоступна."
            )

            return

        audiences = await get_audiences()

        await show_settings(
            callback.message,
            draft,
            audiences
        )

    except Exception:

        logging.exception(
            "Broadcast settings error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося відкрити налаштування."
        )
