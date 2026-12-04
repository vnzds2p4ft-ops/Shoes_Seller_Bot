
import os
import logging
import asyncio

from aiogram import Router, F
from aiogram.types import InlineKeyboardMarkup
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
    for value in os.getenv(
        "ADMIN_IDS", ""
    ).split(",")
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
        text=ORDER_STATUSES.get(
            status, status
        ),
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

    kb.button(text="💳 Оплата", callback_data=f"oa:{order_id}:payment")
    kb.button(text="🚚 Доставка / ТТН", callback_data=f"oa:{order_id}:delivery")
    kb.adjust(1)

    return kb.as_markup()


def preserve_keyboard(message, order):
    new_keyboard = admin_keyboard(
        order["id"],
        order["status"]
    )

    if not message.reply_markup:
        return new_keyboard

    prefix = f"oa:{order['id']}:"

    rows = []
    inserted = False

    for row in message.reply_markup.inline_keyboard:

        status_buttons = [
            button for button in row
            if (button.callback_data or "").startswith(
                prefix
            )
        ]

        other_buttons = [
            button for button in row
            if not (button.callback_data or "").startswith(
                prefix
            )
        ]

        if status_buttons and not inserted:
            rows.extend(
                new_keyboard.inline_keyboard
            )
            inserted = True

        if other_buttons:
            rows.append(other_buttons)

    if not inserted:
        rows.extend(
            new_keyboard.inline_keyboard
        )

    return InlineKeyboardMarkup(
        inline_keyboard=rows
    )


async def update_current_message(message, order):
    keyboard = preserve_keyboard(
        message,
        order
    )

    old_text = (
        message.caption
        if message.photo
        else message.text
    )

    new_text = old_text

    if old_text:
        lines = old_text.split("\n")

        for index, line in enumerate(lines):
            if line.startswith("Статус:"):
                lines[index] = (
                    "Статус: "
                    + ORDER_STATUSES.get(
                        order["status"],
                        order["status"]
                    )
                )

        new_text = "\n".join(lines)

    try:
        if new_text != old_text:

            if message.photo:
                await message.edit_caption(
                    caption=new_text,
                    reply_markup=keyboard
                )

            else:
                await message.edit_text(
                    new_text,
                    reply_markup=keyboard
                )

        else:
            await message.edit_reply_markup(
                reply_markup=keyboard
            )

    except TelegramBadRequest as error:
        if "message is not modified" not in str(error).lower():
            logging.warning(
                "Order %s current message sync failed",
                order["id"]
            )

    except Exception:
        logging.warning(
            "Order %s current message sync failed",
            order["id"]
        )


async def sync_admin_messages(bot, order, message):
    order_id = order["id"]
    status = order["status"]

    keyboard = admin_keyboard(
        order_id,
        status
    )

    messages = {
        (
            item["chat_id"],
            item["message_id"]
        )
        for item in (
            order.get("admin_messages") or []
        )
        if item["chat_id"] in ADMIN_IDS
    }

    if message and message.chat.id in ADMIN_IDS:

        await update_current_message(
            message,
            order
        )

        messages.discard(
            (
                message.chat.id,
                message.message_id
            )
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


async def safe_answer(callback, text=None):
    try:
        await callback.answer(
            text=text
        )

    except TelegramBadRequest as error:
        if "query is too old" not in str(error).lower():
            raise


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
        await safe_answer(
            callback,
            "Некоректне замовлення."
        )
        return

    await safe_answer(callback)

    lock = order_locks.setdefault(
        order_id,
        asyncio.Lock()
    )

    async with lock:
        try:
            order = await get_order(
                order_id
            )

            if not order:
                await callback.message.answer(
                    "⚠️ Замовлення не знайдено."
                )
                return

            if action == "payment" or action.startswith("pay_"):
                from admin_payment import panel, confirm
                if action == "payment":
                    await panel(callback.message, order)
                else:
                    await confirm(callback, order, action)
                return

            if action == "delivery":
                from admin_np import panel
                await panel(callback.message, order)
                return

            if action == "refresh":
                await sync_admin_messages(
                    callback.bot,
                    order,
                    callback.message
                )
                return

            allowed = STATUS_TRANSITIONS.get(
                order["status"],
                set()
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
                current = await get_order(
                    order_id
                )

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

            if action == "completed" and updated.get("cashback_awarded"):
                text += f"\n💎 Нараховано кешбек: {updated['cashback_amount']} грн."
            if action in ("completed", "cancelled") and updated.get("bonus_used") and float(updated["bonus_used"]) > 0:
                label = "Списано бонусів" if action == "completed" else "Розблоковано бонусів"
                text += f"\n💎 {label}: {updated['bonus_used']} грн."
            if action == "cancelled" and updated.get("promo_id"):
                text += "\n🎟 Промокод звільнено. Повторне використання можливе за умовами акції."
            reward = updated.get("referral_reward") if action == "completed" else None
            if isinstance(reward, dict) and reward.get("referred_id") == updated["user_id"] and reward.get("amount") == 50:
                text += "\n🎁 Нараховано 50 бонусів за запрошення."
                try:
                    await callback.bot.send_message(chat_id=reward["referrer_id"], text="🎁 Твій друг виконав перше замовлення! Нараховано 50 бонусів.")
                except Exception:
                    logging.warning("Referral notification failed for order %s", order_id)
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
