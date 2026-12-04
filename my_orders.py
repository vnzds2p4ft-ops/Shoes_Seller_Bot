
import logging

from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from orders import get_user_orders, ORDER_STATUSES


router = Router()

CATEGORIES = {
    "active": "🟡 Активні замовлення",
    "finished": "✅ Завершені замовлення",
    "all": "📋 Усі замовлення"
}


def orders_menu():
    kb = InlineKeyboardBuilder()

    for category, title in CATEGORIES.items():
        kb.button(
            text=title,
            callback_data=f"mo:{category}:0"
        )

    kb.button(
        text="🏠 Головне меню",
        callback_data="catalog_home"
    )

    kb.adjust(1)

    return kb.as_markup()


def order_keyboard(
    category,
    index,
    has_next
):
    kb = InlineKeyboardBuilder()

    if index > 0:
        kb.button(
            text="⬅️ Назад",
            callback_data=f"mo:{category}:{index - 1}"
        )

    if has_next:
        kb.button(
            text="Далі ➡️",
            callback_data=f"mo:{category}:{index + 1}"
        )

    kb.adjust(2)

    kb.row(
        *InlineKeyboardBuilder().button(
            text="🔄 Оновити статус",
            callback_data=f"mo:{category}:{index}"
        ).as_markup().inline_keyboard[0]
    )

    kb.row(
        *InlineKeyboardBuilder().button(
            text="📦 Мої замовлення",
            callback_data="my_orders"
        ).as_markup().inline_keyboard[0]
    )

    kb.row(
        *InlineKeyboardBuilder().button(
            text="🏠 Головне меню",
            callback_data="catalog_home"
        ).as_markup().inline_keyboard[0]
    )

    return kb.as_markup()


def format_date(value):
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

    except Exception:
        return "—"


def order_caption(order, index):
    status = ORDER_STATUSES.get(
        order.get("status"),
        "⚪ Невідомий статус"
    )

    financial = ""
    if order.get("original_price") is not None:
        financial = (f"Початкова ціна: {order['original_price']} грн\n"
                     f"Знижка: {order['personal_discount_amount']} грн\n"
                     f"Бонуси: {order['bonus_used']} грн\n")
        if order.get("promo_discount_amount"):
            financial += f"🎟 Знижка за промокодом: {order['promo_discount_amount']} грн\n"
        if order.get("cashback_awarded"):
            financial += f"Кешбек нараховано: {order['cashback_amount']} грн\n"
    return (
        f"📦 ЗАМОВЛЕННЯ №{order['id']}\n\n"
        f"👟 {order['product_name']}\n"
        f"🏷 Артикул: {order.get('article') or '—'}\n"
        f"📏 Розмір: {order['size']}\n"
        f"💰 Ціна: {order['price']} грн\n"
        f"{financial}"
        f"💳 Оплата: {order.get('payment_method') or '—'}\n"
        f"📅 Дата: {format_date(order.get('created_at'))}\n\n"
        f"Статус: {status}\n\n"
        f"Замовлення {index + 1}"
    )


async def show_text(
    callback,
    text,
    keyboard
):
    if callback.message.photo:
        await callback.message.answer(
            text,
            reply_markup=keyboard
        )

        try:
            await callback.message.delete()
        except TelegramBadRequest:
            pass

    else:
        try:
            await callback.message.edit_text(
                text,
                reply_markup=keyboard
            )

        except TelegramBadRequest as error:
            if "message is not modified" not in str(error).lower():
                await callback.message.answer(
                    text,
                    reply_markup=keyboard
                )


@router.callback_query(F.data == "my_orders")
async def open_my_orders(
    callback: CallbackQuery
):
    if (
        not callback.message
        or callback.message.chat.type != "private"
    ):
        await callback.answer(
            "Відкрий бота в особистому чаті.",
            show_alert=True
        )
        return

    await callback.answer()

    await show_text(
        callback,
        "📦 МОЇ ЗАМОВЛЕННЯ\n\n"
        "Тут ти можеш переглядати історію "
        "своїх замовлень та їх актуальний статус.\n\n"
        "Обери категорію:",
        orders_menu()
    )


@router.callback_query(F.data.startswith("mo:"))
async def show_my_order(
    callback: CallbackQuery
):
    if (
        not callback.message
        or callback.message.chat.type != "private"
    ):
        await callback.answer(
            "Відкрий бота в особистому чаті.",
            show_alert=True
        )
        return

    await callback.answer()

    try:
        _, category, index = callback.data.split(":")
        index = int(index)

        if category not in CATEGORIES:
            return

        if index < 0:
            return

        orders = await get_user_orders(
            user_id=callback.from_user.id,
            category=category,
            limit=2,
            offset=index
        )

        if not orders:
            await show_text(
                callback,
                "📦 МОЇ ЗАМОВЛЕННЯ\n\n"
                "У цій категорії немає замовлень.\n\n"
                "Обери іншу категорію.",
                orders_menu()
            )
            return

        order = orders[0]

        keyboard = order_keyboard(
            category,
            index,
            len(orders) > 1
        )

        caption = order_caption(
            order,
            index
        )

        photo = order.get("photo_url")

        if photo and len(caption) <= 1024:
            try:
                if callback.message.photo:
                    from aiogram.types import InputMediaPhoto

                    await callback.message.edit_media(
                        media=InputMediaPhoto(
                            media=photo,
                            caption=caption
                        ),
                        reply_markup=keyboard
                    )

                else:
                    await callback.message.answer_photo(
                        photo=photo,
                        caption=caption,
                        reply_markup=keyboard
                    )

                    try:
                        await callback.message.delete()
                    except TelegramBadRequest:
                        pass

                return

            except TelegramBadRequest as error:
                if "message is not modified" in str(error).lower():
                    return

        await show_text(
            callback,
            caption,
            keyboard
        )

    except Exception:
        logging.error(
            "My orders loading error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося завантажити замовлення.\n"
            "Спробуй трохи пізніше.",
            reply_markup=orders_menu()
        )
