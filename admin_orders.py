
import os
import logging
import aiohttp

from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from orders import (
    get_order,
    ORDER_STATUSES
)

from order_admin import admin_keyboard
from admin_payment import payment_text


router = Router()

SUPABASE_URL = os.getenv(
    "SUPABASE_URL", ""
).rstrip("/")

SUPABASE_KEY = os.getenv(
    "SUPABASE_KEY", ""
)

if SUPABASE_URL.endswith("/rest/v1"):
    SUPABASE_URL = SUPABASE_URL[:-8]


ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv(
        "ADMIN_IDS", ""
    ).split(",")
    if value.strip().isdigit()
}


CATEGORIES = {
    "new": "🆕 НОВІ ЗАМОВЛЕННЯ",
    "active": "📦 АКТИВНІ ЗАМОВЛЕННЯ",
    "completed": "✅ ВИКОНАНІ ЗАМОВЛЕННЯ",
    "cancelled": "❌ СКАСОВАНІ ЗАМОВЛЕННЯ"
}


CATEGORY_FILTERS = {
    "new": "eq.new",
    "active": "in.(accepted,shipped)",
    "completed": "eq.completed",
    "cancelled": "eq.cancelled"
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


async def get_admin_orders(category):
    if category not in CATEGORY_FILTERS:
        return []

    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError(
            "Supabase is not configured"
        )

    url = (
        f"{SUPABASE_URL}/rest/v1/orders"
    )

    headers = {
        "apikey": SUPABASE_KEY
    }

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    orders = []
    offset = 0

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        while True:
            async with session.get(
                url,
                params={
                    "select": "id",
                    "status": CATEGORY_FILTERS[category],
                    "order": "id.desc",
                    "limit": "500",
                    "offset": str(offset)
                }
            ) as response:

                response.raise_for_status()

                batch = await response.json()

                if not batch:
                    break

                orders.extend(batch)
                offset += len(batch)

    return orders


def format_date(value):
    if not value:
        return "—"

    try:
        date = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        date = date.astimezone(
            ZoneInfo("Europe/Kyiv")
        )

        return date.strftime(
            "%d.%m.%Y о %H:%M"
        )

    except (ValueError, TypeError):
        return "—"


def order_text(order, category, index, total):
    status = ORDER_STATUSES.get(
        order["status"],
        order["status"]
    )

    username = order.get("username")

    contact = (
        f"@{username}"
        if username
        else f"ID: {order['user_id']}"
    )

    return (
        f"{CATEGORIES[category]}\n\n"

        f"📦 ЗАМОВЛЕННЯ №{order['id']}\n\n"

        f"👟 {order['product_name']}\n"
        f"🏷 Артикул: {order.get('article') or '—'}\n"
        f"📏 Розмір: {order['size']}\n"
        f"💰 Ціна: {order['price']} грн\n"
        + (f"🎟 Знижка за промокодом: {order['promo_discount_amount']} грн\n" if order.get("promo_discount_amount") else "") + "\n" +

        "👤 ОТРИМУВАЧ\n\n"

        f"Ім'я: {order['customer_name']}\n"
        f"📱 Телефон: {order['phone']}\n"
        f"🏙 Місто: {order['city']}\n"
        f"📦 Нова пошта: {order['warehouse']}\n"
        f"💳 Оплата: {order['payment_method']}\n"
        f"{payment_text(order)}\n"
        f"💬 Telegram: {contact}\n\n"

        f"📅 Дата: {format_date(order['created_at'])}\n\n"

        f"Статус: {status}\n"
        f"🚚 ТТН: {order.get('np_ttn') or '—'}\n"
        f"Статус доставки: {order.get('np_status_text') or '—'}\n"
        f"Повернення: {order.get('np_return_status_text') or order.get('np_return_status') or '—'}\n\n"

        f"Замовлення {index + 1} із {total}"
    )


def orders_keyboard(
    order,
    category,
    index,
    total
):
    kb = InlineKeyboardBuilder()

    if total > 1:
        kb.button(
            text="⬅️ Назад",
            callback_data=(
                f"ao:page:{category}:{index - 1}"
            )
        )

        kb.button(
            text="Далі ➡️",
            callback_data=(
                f"ao:page:{category}:{index + 1}"
            )
        )

        kb.adjust(2)

    status_keyboard = admin_keyboard(
        order["id"],
        order["status"]
    )

    for row in status_keyboard.inline_keyboard:
        kb.row(*row)

    username = order.get("username")

    if username:
        kb.row(
            InlineKeyboardBuilder().button(
                text="💬 Написати клієнту",
                url=f"https://t.me/{username}"
            ).as_markup().inline_keyboard[0][0]
        )

    kb.button(
        text="🔄 Оновити замовлення",
        callback_data=(
            f"ao:refresh:{category}:{order['id']}"
        )
    )

    kb.button(
        text="⬅️ Адмін-панель",
        callback_data="ap:home"
    )

    kb.adjust(
        *([2] if total > 1 else []),
        1
    )

    return kb.as_markup()


def empty_keyboard():
    kb = InlineKeyboardBuilder()

    kb.button(
        text="⬅️ Адмін-панель",
        callback_data="ap:home"
    )

    return kb.as_markup()


async def show_empty(message, category):
    text = (
        f"{CATEGORIES[category]}\n\n"
        "У цьому розділі поки немає замовлень."
    )

    keyboard = empty_keyboard()

    if message.photo:
        await message.answer(
            text,
            reply_markup=keyboard
        )
    else:
        try:
            await message.edit_text(
                text,
                reply_markup=keyboard
            )

        except TelegramBadRequest as error:
            if "message is not modified" not in str(error).lower():
                raise


async def show_admin_order(
    message,
    category,
    index=0,
    order_id=None
):
    orders = await get_admin_orders(
        category
    )

    if not orders:
        await show_empty(
            message,
            category
        )
        return

    if order_id is not None:
        index = next(
            (
                i for i, item in enumerate(orders)
                if item["id"] == order_id
            ),
            0
        )

    index = index % len(orders)

    order = await get_order(
        orders[index]["id"]
    )

    if not order:
        await show_empty(
            message,
            category
        )
        return

    text = order_text(
        order,
        category,
        index,
        len(orders)
    )

    keyboard = orders_keyboard(
        order,
        category,
        index,
        len(orders)
    )

    photo = order.get("photo_url")

    if photo and len(text.encode("utf-16-le")) // 2 <= 1024:
        try:
            if message.photo:
                from aiogram.types import InputMediaPhoto

                await message.edit_media(
                    media=InputMediaPhoto(
                        media=photo,
                        caption=text
                    ),
                    reply_markup=keyboard
                )

            else:
                await message.answer_photo(
                    photo=photo,
                    caption=text,
                    reply_markup=keyboard
                )

            return

        except TelegramBadRequest as error:
            if "message is not modified" in str(error).lower():
                return

    if message.photo:
        await message.answer(
            text,
            reply_markup=keyboard
        )

    else:
        try:
            await message.edit_text(
                text,
                reply_markup=keyboard
            )

        except TelegramBadRequest as error:
            if "message is not modified" not in str(error).lower():
                raise


@router.callback_query(
    F.data.in_({
        "ap:new",
        "ap:active",
        "ap:completed",
        "ap:cancelled"
    })
)
async def open_orders(callback: CallbackQuery):
    if not await check_admin(callback):
        return

    await callback.answer()

    category = callback.data.split(":")[1]

    try:
        await show_admin_order(
            callback.message,
            category
        )

    except Exception:
        logging.exception(
            "Admin orders error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося завантажити замовлення.",
            reply_markup=empty_keyboard()
        )


@router.callback_query(
    F.data.startswith("ao:page:")
)
async def orders_page(callback: CallbackQuery):
    if not await check_admin(callback):
        return

    await callback.answer()

    try:
        _, _, category, index = callback.data.split(":")

        if category not in CATEGORIES:
            return

        await show_admin_order(
            callback.message,
            category,
            int(index)
        )

    except Exception:
        logging.exception(
            "Admin orders page error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося завантажити замовлення.",
            reply_markup=empty_keyboard()
        )


@router.callback_query(
    F.data.startswith("ao:refresh:")
)
async def refresh_order(callback: CallbackQuery):
    if not await check_admin(callback):
        return

    await callback.answer()

    try:
        _, _, category, order_id = callback.data.split(":")

        if category not in CATEGORIES:
            return

        await show_admin_order(
            callback.message,
            category,
            order_id=int(order_id)
        )

    except Exception:
        logging.exception(
            "Admin order refresh error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося оновити замовлення.",
            reply_markup=empty_keyboard()
        )
