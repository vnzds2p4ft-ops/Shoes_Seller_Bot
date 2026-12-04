
import os
import re
import logging

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from admin_stats import fetch_rows

from orders import (
    get_order,
    ORDER_STATUSES
)

from admin_orders import (
    order_text,
    orders_keyboard
)

from admin_users import (
    get_clients,
    show_client
)


router = Router()


ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv(
        "ADMIN_IDS", ""
    ).split(",")
    if value.strip().isdigit()
}


def is_admin(user_id):
    return user_id in ADMIN_IDS


def normalize(value):
    return str(
        value or ""
    ).strip().casefold()


def normalize_phone(value):
    return re.sub(
        r"\D", "",
        str(value or "")
    )


def get_query(message):
    parts = (
        message.text or ""
    ).split(maxsplit=1)

    if len(parts) < 2:
        return ""

    return parts[1].strip()


def back_keyboard():
    kb = InlineKeyboardBuilder()

    kb.button(
        text="🔍 Пошук замовлення",
        callback_data="ap:search"
    )

    kb.button(
        text="🔍 Пошук клієнта",
        callback_data="au:search"
    )

    kb.button(
        text="⬅️ Адмін-панель",
        callback_data="ap:home"
    )

    kb.adjust(1)

    return kb.as_markup()


def order_search_text():
    return (
        "🔍 ПОШУК ЗАМОВЛЕННЯ\n\n"

        "Надішли команду /findorder "
        "та пошуковий запит.\n\n"

        "Приклади:\n\n"

        "/findorder 15\n"
        "— номер замовлення\n\n"

        "/findorder 0971234567\n"
        "— номер телефону\n\n"

        "/findorder Олександр\n"
        "— ім'я отримувача\n\n"

        "/findorder NB1906\n"
        "— артикул товару"
    )


def user_search_text():
    return (
        "🔍 ПОШУК КЛІЄНТА\n\n"

        "Надішли команду /finduser "
        "та пошуковий запит.\n\n"

        "Приклади:\n\n"

        "/finduser @username\n"
        "— Telegram username\n\n"

        "/finduser 123456789\n"
        "— Telegram ID\n\n"

        "/finduser Олександр\n"
        "— ім'я або прізвище"
    )


async def check_callback(callback):
    if (
        not is_admin(callback.from_user.id)
        or not callback.message
        or callback.message.chat.type != "private"
    ):
        await callback.answer(
            "⛔ Доступ заборонено.",
            show_alert=True
        )
        return False

    return True


async def check_message(message):
    if message.chat.type != "private":
        return False

    if not message.from_user:
        return False

    if not is_admin(message.from_user.id):
        await message.answer(
            "⛔ Доступ заборонено."
        )
        return False

    return True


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
        if "message is not modified" not in str(error).lower():
            raise


async def search_orders(query):
    orders = await fetch_rows(
        "orders",
        (
            "id,user_id,product_name,"
            "article,customer_name,"
            "phone,status,price,size"
        ),
        "id.desc"
    )

    value = normalize(query)
    digits = normalize_phone(query)

    results = []

    for order in orders:

        exact_id = (
            value.lstrip("#№")
            == str(order["id"])
        )

        phone = normalize_phone(
            order.get("phone")
        )

        phone_match = (
            len(digits) >= 7
            and (
                digits in phone
                or phone.endswith(digits[-9:])
            )
        )

        name_match = (
            value in normalize(
                order.get("customer_name")
            )
        )

        article_match = (
            value in normalize(
                order.get("article")
            )
        )

        product_match = (
            value in normalize(
                order.get("product_name")
            )
        )

        if (
            exact_id
            or phone_match
            or name_match
            or article_match
            or product_match
        ):
            results.append(order)

    results.sort(
        key=lambda order: (
            str(order["id"])
            == value.lstrip("#№")
        ),
        reverse=True
    )

    return results


async def search_users(query):
    users = await get_clients()

    value = normalize(query).lstrip("@")

    results = []

    for user in users:

        full_name = normalize(
            " ".join(
                item for item in [
                    user.get("first_name"),
                    user.get("last_name")
                ]
                if item
            )
        )

        username = normalize(
            user.get("username")
        )

        exact_id = (
            value == str(user["user_id"])
        )

        if (
            exact_id
            or value in username
            or value in full_name
        ):
            results.append(user)

    results.sort(
        key=lambda user: (
            str(user["user_id"]) == value
            or normalize(
                user.get("username")
            ) == value
        ),
        reverse=True
    )

    return results


def order_results_keyboard(results):
    kb = InlineKeyboardBuilder()

    for order in results[:20]:

        name = str(
            order.get("product_name") or ""
        )[:35]

        kb.button(
            text=(
                f"№{order['id']} — {name}"
            ),
            callback_data=(
                f"as:order:{order['id']}"
            )
        )

    kb.button(
        text="🔍 Новий пошук",
        callback_data="ap:search"
    )

    kb.button(
        text="⬅️ Адмін-панель",
        callback_data="ap:home"
    )

    kb.adjust(1)

    return kb.as_markup()


def user_results_keyboard(results):
    kb = InlineKeyboardBuilder()

    for user in results[:20]:

        username = user.get("username")

        name = " ".join(
            item for item in [
                user.get("first_name"),
                user.get("last_name")
            ]
            if item
        )

        title = (
            f"@{username}"
            if username
            else name or str(user["user_id"])
        )

        kb.button(
            text=f"👤 {title[:50]}",
            callback_data=(
                f"as:user:{user['user_id']}"
            )
        )

    kb.button(
        text="🔍 Новий пошук",
        callback_data="au:search"
    )

    kb.button(
        text="⬅️ Адмін-панель",
        callback_data="ap:home"
    )

    kb.adjust(1)

    return kb.as_markup()


@router.callback_query(F.data == "ap:search")
async def open_order_search(callback):
    if not await check_callback(callback):
        return

    await callback.answer()

    await safe_edit(
        callback.message,
        order_search_text(),
        back_keyboard()
    )


@router.callback_query(F.data == "au:search")
async def open_user_search(callback):
    if not await check_callback(callback):
        return

    await callback.answer()

    await safe_edit(
        callback.message,
        user_search_text(),
        back_keyboard()
    )


@router.message(Command("findorder"))
async def find_order(message: Message):
    if not await check_message(message):
        return

    query = get_query(message)

    if not query:
        await message.answer(
            order_search_text(),
            reply_markup=back_keyboard()
        )
        return

    if len(query) > 150:
        await message.answer(
            "⚠️ Пошуковий запит надто довгий."
        )
        return

    try:
        results = await search_orders(query)

        if not results:
            await message.answer(
                "🔍 Замовлень не знайдено.\n\n"
                "Спробуй інший запит.",
                reply_markup=back_keyboard()
            )
            return

        text = (
            "🔍 РЕЗУЛЬТАТИ ПОШУКУ\n\n"
            f"Знайдено замовлень: {len(results)}\n\n"
            "Обери необхідне замовлення:"
        )

        if len(results) > 20:
            text += (
                "\n\nПоказано перші 20 результатів. "
                "Уточни пошуковий запит."
            )

        await message.answer(
            text,
            reply_markup=order_results_keyboard(
                results
            )
        )

    except Exception:
        logging.exception(
            "Admin order search error"
        )

        await message.answer(
            "⚠️ Помилка пошуку замовлень.",
            reply_markup=back_keyboard()
        )


@router.message(Command("finduser"))
async def find_user(message: Message):
    if not await check_message(message):
        return

    query = get_query(message)

    if query.startswith("bonuscredit "):
        from admin_loyalty import receive_credit
        await receive_credit(message)
        return

    if not query:
        await message.answer(
            user_search_text(),
            reply_markup=back_keyboard()
        )
        return

    if len(query) > 150 or not normalize(query).lstrip("@"):
        await message.answer(
            "⚠️ Некоректний пошуковий запит."
        )
        return

    try:
        results = await search_users(query)

        if not results:
            await message.answer(
                "🔍 Клієнтів не знайдено.\n\n"
                "Спробуй інший запит.",
                reply_markup=back_keyboard()
            )
            return

        text = (
            "🔍 РЕЗУЛЬТАТИ ПОШУКУ\n\n"
            f"Знайдено клієнтів: {len(results)}\n\n"
            "Обери необхідного клієнта:"
        )

        if len(results) > 20:
            text += (
                "\n\nПоказано перші 20 результатів. "
                "Уточни пошуковий запит."
            )

        await message.answer(
            text,
            reply_markup=user_results_keyboard(
                results
            )
        )

    except Exception:
        logging.exception(
            "Admin user search error"
        )

        await message.answer(
            "⚠️ Помилка пошуку клієнтів.",
            reply_markup=back_keyboard()
        )


def order_category(status):
    if status == "new":
        return "new"

    if status == "completed":
        return "completed"

    if status == "cancelled":
        return "cancelled"

    return "active"


@router.callback_query(
    F.data.startswith("as:order:")
)
async def open_found_order(callback):
    if not await check_callback(callback):
        return

    await callback.answer()

    try:
        order_id = int(
            callback.data.split(":")[2]
        )

        order = await get_order(order_id)

        if not order:
            await callback.message.answer(
                "⚠️ Замовлення не знайдено.",
                reply_markup=back_keyboard()
            )
            return

        category = order_category(
            order["status"]
        )

        text = order_text(
            order,
            category,
            0,
            1
        )

        text = text.rsplit(
            "\n\nЗамовлення 1 із 1",
            1
        )[0]

        keyboard = orders_keyboard(
            order,
            category,
            0,
            1
        )

        for row in keyboard.inline_keyboard:
            for button in row:
                if (
                    button.callback_data or ""
                ).startswith("ao:refresh:"):

                    button.callback_data = (
                        f"as:order:{order_id}"
                    )

        kb = InlineKeyboardBuilder.from_markup(
            keyboard
        )

        kb.button(
            text="🔍 Новий пошук",
            callback_data="ap:search"
        )

        kb.adjust(1)

        keyboard = kb.as_markup()

        photo = order.get("photo_url")

        if (
            photo
            and len(text.encode("utf-16-le")) // 2 <= 1024
        ):
            try:
                if callback.message.photo:
                    await callback.message.edit_caption(
                        caption=text,
                        reply_markup=keyboard,
                        parse_mode=None
                    )
                else:
                    await callback.message.answer_photo(
                        photo=photo,
                        caption=text,
                        reply_markup=keyboard,
                        parse_mode=None
                    )

                return

            except TelegramBadRequest as error:
                if "message is not modified" in str(error).lower():
                    return

        await safe_edit(
            callback.message,
            text,
            keyboard
        )

    except Exception:
        logging.exception(
            "Admin found order error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося відкрити замовлення.",
            reply_markup=back_keyboard()
        )


@router.callback_query(
    F.data.startswith("as:user:")
)
async def open_found_user(callback):
    if not await check_callback(callback):
        return

    await callback.answer()

    try:
        user_id = int(
            callback.data.split(":")[2]
        )

        await show_client(
            callback.message,
            "all",
            user_id=user_id
        )

    except Exception:
        logging.exception(
            "Admin found user error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося відкрити клієнта.",
            reply_markup=back_keyboard()
        )

