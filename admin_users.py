
import os
import logging

from decimal import Decimal
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from admin_stats import fetch_rows
from orders import ORDER_STATUSES


router = Router()

KYIV = ZoneInfo("Europe/Kyiv")

ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv(
        "ADMIN_IDS", ""
    ).split(",")
    if value.strip().isdigit()
}


CATEGORIES = {
    "all": "👥 ВСІ КОРИСТУВАЧІ",
    "buyers": "🛍 ПОКУПЦІ",
    "regular": "⭐ ПОСТІЙНІ ПОКУПЦІ",
    "new": "🆕 НОВІ КОРИСТУВАЧІ"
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


def money(value):
    return (
        f"{value:,.2f}"
        .replace(",", " ")
        .replace(".", ",")
    )


def parse_date(value):
    if not value:
        return None

    try:
        return datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

    except (ValueError, TypeError):
        return None


def format_date(value):
    date = parse_date(value)

    if not date:
        return "—"

    return date.astimezone(KYIV).strftime(
        "%d.%m.%Y о %H:%M"
    )


def is_new_user(user):
    date = parse_date(
        user.get("first_seen")
    )

    if not date:
        return False

    now = datetime.now(timezone.utc)

    return date >= now - timedelta(days=7)


def activity_text(value):
    date = parse_date(value)

    if not date:
        return "⚪ Невідомо"

    now = datetime.now(KYIV)
    date = date.astimezone(KYIV)

    if date.date() == now.date():
        return "🟢 Сьогодні"

    if date.date() == (
        now - timedelta(days=1)
    ).date():
        return "🟡 Вчора"

    return format_date(value)


async def get_clients():
    users = await fetch_rows(
        "bot_users",
        (
            "user_id,username,first_name,"
            "last_name,first_seen,last_seen,"
            "is_blocked"
        ),
        "user_id.asc"
    )

    orders = await fetch_rows(
        "orders",
        (
            "id,user_id,product_name,"
            "price,size,status,created_at"
        ),
        "id.desc"
    )

    grouped_orders = {}

    for order in orders:
        user_id = order["user_id"]

        grouped_orders.setdefault(
            user_id, []
        ).append(order)

    for user in users:
        user_orders = grouped_orders.get(
            user["user_id"], []
        )

        completed = [
            order for order in user_orders
            if order["status"] == "completed"
        ]

        total_spent = sum(
            (
                Decimal(str(order["price"]))
                for order in completed
            ),
            Decimal("0")
        )

        user["orders"] = user_orders

        user["total_orders"] = len(
            user_orders
        )

        user["completed_orders"] = len(
            completed
        )

        user["total_spent"] = total_spent

        user["average_check"] = (
            total_spent / len(completed)
            if completed
            else Decimal("0")
        )

    users.sort(
        key=lambda user: (
            parse_date(user.get("first_seen"))
            or datetime.min.replace(
                tzinfo=timezone.utc
            )
        ),
        reverse=True
    )

    return users


def filter_clients(users, category):
    if category == "buyers":
        return [
            user for user in users
            if user["completed_orders"] >= 1
        ]

    if category == "regular":
        return [
            user for user in users
            if user["completed_orders"] >= 2
        ]

    if category == "new":
        return [
            user for user in users
            if is_new_user(user)
        ]

    return users


def clients_menu(users):
    kb = InlineKeyboardBuilder()

    buttons = [
        (
            f"👥 Всі користувачі ({len(users)})",
            "au:list:all:0"
        ),
        (
            f"🛍 Покупці ({len(filter_clients(users, 'buyers'))})",
            "au:list:buyers:0"
        ),
        (
            f"⭐ Постійні покупці ({len(filter_clients(users, 'regular'))})",
            "au:list:regular:0"
        ),
        (
            f"🆕 Нові користувачі ({len(filter_clients(users, 'new'))})",
            "au:list:new:0"
        ),
        (
            "🔍 Пошук клієнта",
            "au:search"
        ),
        (
            "🔄 Оновити інформацію",
            "ap:users"
        ),
        (
            "⬅️ Адмін-панель",
            "ap:home"
        )
    ]

    for text, action in buttons:
        kb.button(
            text=text,
            callback_data=action
        )

    kb.adjust(1)

    return kb.as_markup()


def clients_text(users):
    buyers = filter_clients(
        users, "buyers"
    )

    regular = filter_clients(
        users, "regular"
    )

    new_users = filter_clients(
        users, "new"
    )

    blocked = sum(
        1 for user in users
        if user.get("is_blocked")
    )

    return (
        "👥 КЛІЄНТИ SHOESSELLER\n\n"

        f"👥 Всього користувачів: {len(users)}\n"
        f"🛍 Покупців: {len(buyers)}\n"
        f"⭐ Постійних покупців: {len(regular)}\n"
        f"🆕 Нових за 7 днів: {len(new_users)}\n"
        f"🚫 Позначено як заблоковані: {blocked}\n\n"

        "Обери необхідний розділ:"
    )


def client_text(user, category, index, total):
    name = " ".join(
        value for value in [
            user.get("first_name"),
            user.get("last_name")
        ]
        if value
    )[:150] or "—"

    username = (
        f"@{user['username']}"
        if user.get("username")
        else "—"
    )

    completed = user["completed_orders"]

    if completed >= 2:
        client_type = "⭐ Постійний покупець"

    elif completed >= 1:
        client_type = "🛍 Покупець"

    else:
        client_type = "👤 Користувач"

    blocked = (
        "🚫 Позначено як заблокований"
        if user.get("is_blocked")
        else "Не позначено як заблокований"
    )

    return (
        f"{CATEGORIES[category]}\n\n"

        "👤 КАРТКА КЛІЄНТА\n\n"

        f"Ім'я: {name}\n"
        f"Telegram: {username}\n"
        f"ID: {user['user_id']}\n\n"

        f"Категорія: {client_type}\n"
        f"Стан: {blocked}\n\n"

        f"📅 Реєстрація: {format_date(user.get('first_seen'))}\n"
        f"🕒 Остання активність: {activity_text(user.get('last_seen'))}\n\n"

        "📊 СТАТИСТИКА ПОКУПОК\n\n"

        f"📦 Всього замовлень: {user['total_orders']}\n"
        f"✅ Виконано: {completed}\n"
        f"💰 Сума покупок: {money(user['total_spent'])} грн\n"
        f"🧾 Середній чек: {money(user['average_check'])} грн\n\n"

        f"Клієнт {index + 1} із {total}"
    )


def client_keyboard(
    user, category, index, total
):
    kb = InlineKeyboardBuilder()

    kb.button(
        text="📦 Історія замовлень",
        callback_data=(
            f"au:history:{category}:"
            f"{user['user_id']}:0"
        )
    )

    if user.get("username"):
        kb.button(
            text="💬 Написати клієнту",
            url=(
                f"https://t.me/"
                f"{user['username']}"
            )
        )

    if total > 1:
        kb.button(
            text="⬅️ Попередній клієнт",
            callback_data=(
                f"au:list:{category}:{index - 1}"
            )
        )

        kb.button(
            text="Наступний клієнт ➡️",
            callback_data=(
                f"au:list:{category}:{index + 1}"
            )
        )

    kb.button(
        text="🔄 Оновити інформацію",
        callback_data=(
            f"au:card:{category}:"
            f"{user['user_id']}"
        )
    )

    kb.button(
        text="⬅️ До списку клієнтів",
        callback_data="ap:users"
    )

    kb.button(
        text="⬅️ Адмін-панель",
        callback_data="ap:home"
    )

    kb.adjust(1)

    return kb.as_markup()


def back_keyboard():
    kb = InlineKeyboardBuilder()

    kb.button(
        text="⬅️ До списку клієнтів",
        callback_data="ap:users"
    )

    kb.button(
        text="⬅️ Адмін-панель",
        callback_data="ap:home"
    )

    kb.adjust(1)

    return kb.as_markup()


async def safe_edit(message, text, keyboard):
    try:
        await message.edit_text(
            text,
            reply_markup=keyboard,
            parse_mode=None
        )

    except TelegramBadRequest as error:
        if "message is not modified" not in str(error).lower():
            raise


async def show_client(
    message,
    category,
    index=0,
    user_id=None
):
    users = await get_clients()

    users = filter_clients(
        users, category
    )

    if not users:
        await safe_edit(
            message,
            (
                f"{CATEGORIES[category]}\n\n"
                "У цьому розділі поки немає клієнтів."
            ),
            back_keyboard()
        )
        return

    if user_id is not None:
        index = next(
            (
                i for i, user in enumerate(users)
                if user["user_id"] == user_id
            ),
            None
        )

        if index is None:
            await safe_edit(
                message,
                "⚠️ Клієнта немає в цій категорії.",
                back_keyboard()
            )
            return

    index = index % len(users)

    user = users[index]

    await safe_edit(
        message,
        client_text(
            user,
            category,
            index,
            len(users)
        ),
        client_keyboard(
            user,
            category,
            index,
            len(users)
        )
    )


async def show_history(
    message,
    category,
    user_id,
    page=0
):
    users = await get_clients()

    user = next(
        (
            item for item in users
            if item["user_id"] == user_id
        ),
        None
    )

    if not user:
        await safe_edit(
            message,
            "⚠️ Клієнта не знайдено.",
            back_keyboard()
        )
        return

    orders = user["orders"]

    per_page = 5

    total_pages = max(
        1,
        (len(orders) + per_page - 1)
        // per_page
    )

    page = page % total_pages

    start = page * per_page

    selected = orders[
        start:start + per_page
    ]

    text = (
        "📦 ІСТОРІЯ ЗАМОВЛЕНЬ\n\n"
        f"ID клієнта: {user_id}\n"
        f"Всього замовлень: {len(orders)}\n\n"
    )

    if not selected:
        text += "Замовлень поки немає.\n"

    for order in selected:
        status = ORDER_STATUSES.get(
            order["status"],
            order["status"]
        )

        name = str(
            order["product_name"]
        )[:150]

        text += (
            f"📦 Замовлення №{order['id']}\n"
            f"👟 {name}\n"
            f"📏 Розмір: {order['size']}\n"
            f"💰 {money(Decimal(str(order['price'])))} грн\n"
            f"Статус: {status}\n"
            f"📅 {format_date(order['created_at'])}\n\n"
        )

    text += (
        f"Сторінка {page + 1} із {total_pages}"
    )

    kb = InlineKeyboardBuilder()

    if total_pages > 1:
        kb.button(
            text="⬅️ Назад",
            callback_data=(
                f"au:history:{category}:"
                f"{user_id}:{page - 1}"
            )
        )

        kb.button(
            text="Далі ➡️",
            callback_data=(
                f"au:history:{category}:"
                f"{user_id}:{page + 1}"
            )
        )

    kb.button(
        text="⬅️ Картка клієнта",
        callback_data=(
            f"au:card:{category}:{user_id}"
        )
    )

    kb.button(
        text="⬅️ До списку клієнтів",
        callback_data="ap:users"
    )

    kb.adjust(
        *([2] if total_pages > 1 else []),
        1
    )

    await safe_edit(
        message,
        text,
        kb.as_markup()
    )


async def show_error(message):
    await message.answer(
        "⚠️ Не вдалося завантажити інформацію.",
        reply_markup=back_keyboard()
    )


@router.callback_query(F.data == "ap:users")
async def open_clients(callback: CallbackQuery):
    if not await check_admin(callback):
        return

    await callback.answer()

    try:
        users = await get_clients()

        await safe_edit(
            callback.message,
            clients_text(users),
            clients_menu(users)
        )

    except Exception:
        logging.exception(
            "Admin clients error"
        )

        await show_error(callback.message)


@router.callback_query(
    F.data.startswith("au:list:")
)
async def clients_page(callback: CallbackQuery):
    if not await check_admin(callback):
        return

    await callback.answer()

    try:
        _, _, category, index = (
            callback.data.split(":")
        )

        if category not in CATEGORIES:
            return

        await show_client(
            callback.message,
            category,
            index=int(index)
        )

    except Exception:
        logging.exception(
            "Admin clients page error"
        )

        await show_error(callback.message)


@router.callback_query(
    F.data.startswith("au:card:")
)
async def refresh_client(callback: CallbackQuery):
    if not await check_admin(callback):
        return

    await callback.answer()

    try:
        _, _, category, user_id = (
            callback.data.split(":")
        )

        if category not in CATEGORIES:
            return

        await show_client(
            callback.message,
            category,
            user_id=int(user_id)
        )

    except Exception:
        logging.exception(
            "Admin client refresh error"
        )

        await show_error(callback.message)


@router.callback_query(
    F.data.startswith("au:history:")
)
async def client_history(callback: CallbackQuery):
    if not await check_admin(callback):
        return

    await callback.answer()

    try:
        _, _, category, user_id, page = (
            callback.data.split(":")
        )

        if category not in CATEGORIES:
            return

        await show_history(
            callback.message,
            category,
            int(user_id),
            int(page)
        )

    except Exception:
        logging.exception(
            "Admin client history error"
        )

        await show_error(callback.message)


@router.callback_query(F.data == "au:search")
async def search_client(callback: CallbackQuery):
    if not await check_admin(callback):
        return

    await callback.answer(
        "🚧 Пошук клієнтів у розробці.",
        show_alert=True
    )

