
import os
import aiohttp
import logging

from datetime import datetime, timezone

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest


router = Router()


SUPABASE_URL = os.getenv(
    "SUPABASE_URL", ""
).rstrip("/")

SUPABASE_KEY = os.getenv(
    "SUPABASE_KEY", ""
)

if SUPABASE_URL.endswith("/rest/v1"):
    SUPABASE_URL = SUPABASE_URL[:-8]


def get_config():
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError(
            "Supabase is not configured"
        )

    url = (
        f"{SUPABASE_URL}/rest/v1/bot_users"
    )

    headers = {
        "apikey": SUPABASE_KEY,
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }

    return url, headers


async def get_subscription(user_id):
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
                "user_id": f"eq.{int(user_id)}",
                "select": "broadcast_subscribed",
                "limit": "1"
            }
        ) as response:

            response.raise_for_status()

            result = await response.json()

            if not result:
                return False

            return bool(
                result[0].get(
                    "broadcast_subscribed"
                )
            )


async def set_subscription(user_id, subscribed):
    url, headers = get_config()

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    data = {
        "broadcast_subscribed": subscribed,
        "broadcast_subscribed_at": (
            datetime.now(
                timezone.utc
            ).isoformat()
            if subscribed else None
        )
    }

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        async with session.patch(
            url,
            params={
                "user_id": f"eq.{int(user_id)}"
            },
            json=data
        ) as response:

            response.raise_for_status()

            result = await response.json()

            if not result:
                raise RuntimeError(
                    "User was not found"
                )

            return bool(
                result[0].get(
                    "broadcast_subscribed"
                )
            )


def subscription_text(subscribed):

    if subscribed:
        return (
            "🔔 СПОВІЩЕННЯ SHOESSELLER\n\n"

            "Статус: 🟢 Підписаний\n\n"

            "Ти отримуватимеш інформацію про:\n\n"

            "👟 Нові надходження\n"
            "🔥 Акції та знижки\n"
            "🎁 Спеціальні пропозиції\n\n"

            "Відписатися можна у будь-який момент."
        )

    return (
        "🔔 СПОВІЩЕННЯ SHOESSELLER\n\n"

        "Статус: 🔴 Не підписаний\n\n"

        "Підпишись, щоб отримувати інформацію про:\n\n"

        "👟 Нові надходження\n"
        "🔥 Акції та знижки\n"
        "🎁 Спеціальні пропозиції\n\n"

        "Підписка добровільна.\n"
        "Відписатися можна у будь-який момент."
    )


def subscription_keyboard(subscribed):
    kb = InlineKeyboardBuilder()

    if subscribed:

        kb.button(
            text="🔕 Відписатися",
            callback_data="sub:off"
        )

    else:

        kb.button(
            text="🔔 Підписатися",
            callback_data="sub:on"
        )

    kb.button(
        text="🏠 Головне меню",
        callback_data="catalog_home"
    )

    kb.adjust(1)

    return kb.as_markup()


async def safe_answer(callback, text=None):
    try:
        await callback.answer(text=text)

    except TelegramBadRequest as error:
        if "query is too old" not in str(error).lower():
            raise


async def check_private(callback):
    if (
        not callback.message
        or callback.message.chat.type != "private"
    ):
        await callback.answer(
            "⚠️ Доступно лише в особистому чаті.",
            show_alert=True
        )
        return False

    return True


async def show_subscription(message, subscribed):

    text = subscription_text(subscribed)

    keyboard = subscription_keyboard(
        subscribed
    )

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

        if "message is not modified" not in str(error).lower():
            raise


@router.callback_query(
    F.data == "sub:menu"
)
async def open_subscriptions(callback: CallbackQuery):

    if not await check_private(callback):
        return

    await safe_answer(callback)

    try:
        subscribed = await get_subscription(
            callback.from_user.id
        )

        await show_subscription(
            callback.message,
            subscribed
        )

    except Exception:

        logging.exception(
            "Subscription menu error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося завантажити налаштування.\n\n"
            "Спробуй трохи пізніше."
        )


@router.callback_query(
    F.data.in_({
        "sub:on",
        "sub:off"
    })
)
async def change_subscription(callback: CallbackQuery):

    if not await check_private(callback):
        return

    await safe_answer(callback)

    subscribed = (
        callback.data == "sub:on"
    )

    try:

        result = await set_subscription(
            callback.from_user.id,
            subscribed
        )

    except Exception:

        logging.exception(
            "Subscription update error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося змінити налаштування.\n\n"
            "Спробуй трохи пізніше."
        )

        return

    if result:

        confirmation = (
            "✅ Ти успішно підписався "
            "на розсилки SHOESSELLER!"
        )

    else:

        confirmation = (
            "🔕 Ти відписався від рекламних розсилок.\n\n"
            "Сповіщення про замовлення "
            "надходитимуть і надалі."
        )

    try:

        await show_subscription(
            callback.message,
            result
        )

    except Exception:

        logging.exception(
            "Subscription display error"
        )

    await callback.message.answer(
        confirmation
    )

