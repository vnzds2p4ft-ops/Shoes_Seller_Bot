
import os
import logging
import asyncio

from aiogram import Router, F
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from orders import (
    get_order,
    update_order_status,
    ORDER_STATUSES,
    STATUS_TRANSITIONS
)

router = Router()

ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "").split(",")
    if value.strip().isdigit()
}

order_locks = {}

ACTION_LABELS = {
    "accepted": "🟡 Прийняти",
    "shipped": "📦 Відправлено",
    "completed": "✅ Виконано",
    "cancelled": "❌ Скасувати"
}

CUSTOMER_MESSAGES = {
    "accepted": "🟡 Твоє замовлення №{id} підтверджено!",
    "shipped": "📦 Твоє замовлення №{id} відправлено!",
    "completed": "✅ Твоє замовлення №{id} виконано!",
    "cancelled": "❌ Твоє замовлення №{id} скасовано."
}


def admin_keyboard(order_id, status="new"):
    kb = InlineKeyboardBuilder()

    kb.button(
        text=ORDER_STATUSES.get(status, status),
        callback_data=f"oa:{order_id}:refresh"
    )

    allowed = STATUS_TRANSITIONS.get(
        status, set()
    )

    for action, label in ACTION_LABELS.items():
        if action in allowed:
            kb.button(
                text=label,
                callback_data=f"oa:{order_id}:{action}"
            )

    kb.adjust(1)

    return kb.as_markup()


async def sync_admin_messages(bot, order, message):
    order_id = order["id"]
    status = order["status"]

    keyboard = admin_keyboard(
        order_id, status
    )

    messages = {
        (item["chat_id"], item["message_id"])
        for item in (order.get("admin_messages") or [])
        if item["chat_id"] in ADMIN_IDS
    }

    if message and message.chat.id in ADMIN_IDS:
        messages.add(
            (message.chat.id, message.message_id)
        )

    for chat_id, message_id in messages:
        try:
            await bot.edit_message_reply_markup(
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=keyboard
            )

        except TelegramBadRequest as error:
            if "message is not modified" not in str(error).lower():
                logging.warning(
                    "Order %s keyboard sync failed",
                    order_id
                )

        except Exception:
            logging.warning(
                "Order %s keyboard sync failed",
                order_id
            )


@router.callback_query(F.data.startswith("oa:"))
async def manage_order(callback):

    if (
        callback.from_user.id not in ADMIN_IDS
        or not callback.message
        or callback.message.chat.type != "private"
    ):
        await callback.answer(
            "⛔ Доступ заборонено.",
            show_alert=True
        )
        return

    try:
        _, order_id, action = callback.data.split(":")
        order_id = int(order_id)

    except (ValueError, TypeError):
        await callback.answer(
            "Некоректне замовлення."
        )
        return

    await callback.answer()

    lock = order_locks.setdefault(
        order_id, asyncio.Lock()
    )

    async with lock:
        try:
            order = await get_order(order_id)

            if not order:
                await callback.message.answer(
                    "⚠️ Замовлення не знайдено."
                )
                return

            if action == "refresh":
                await sync_admin_messages(
                    callback.bot,
                    order,
                    callback.message
                )
                return

            allowed = STATUS_TRANSITIONS.get(
                order["status"], set()
            )

            if action not in allowed:
                await sync_admin_messages(
                    callback.bot,
                    order,
                    callback.message
                )

                await callback.message.answer(
                    "⚠️ Статус вже змінено "
                    "або ця дія недоступна."
                )
                return

            updated = await update_order_status(
                order_id,
                action
            )

            if not updated:
                current = await get_order(order_id)

                if current:
                    await sync_admin_messages(
                        callback.bot,
                        current,
                        callback.message
                    )

                await callback.message.answer(
                    "⚠️ Не вдалося змінити статус. "
                    "Перевір актуальний стан замовлення."
                )
                return

            await sync_admin_messages(
                callback.bot,
                updated,
                callback.message
            )

            text = CUSTOMER_MESSAGES[action].format(
                id=order_id
            )

            if action != "cancelled":
                text += (
                    "\n\nДякуємо, що обираєш "
                    "SHOESSELLER! 👟"
                )

            try:
                await callback.bot.send_message(
                    chat_id=updated["user_id"],
                    text=text
                )

            except Exception:
                await callback.message.answer(
                    "⚠️ Статус збережено, але "
                    "сповіщення клієнту не доставлено."
                )

        except Exception:
            logging.error(
                "Order %s management error",
                order_id
            )

            await callback.message.answer(
                "⚠️ Помилка керування замовленням. "
                "Перевір актуальний статус."
            )
