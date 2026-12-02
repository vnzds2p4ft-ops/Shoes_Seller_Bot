
import asyncio
import aiohttp
import logging

from datetime import datetime, timezone

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder

from aiogram.exceptions import (
    TelegramForbiddenError,
    TelegramRetryAfter,
    TelegramBadRequest
)

from broadcast_builder import (
    get_config,
    ADMIN_IDS
)

from broadcast_audience import check_admin

from broadcast_confirmation import (
    validate_confirmation
)


router = Router()

SEND_DELAY = 0.15

active_broadcasts = set()


def utc_now():

    return datetime.now(
        timezone.utc
    ).isoformat()


def database_config():

    url, headers = get_config()

    base_url = url.rsplit("/", 1)[0]

    return base_url, headers


async def database_request(
    method,
    endpoint,
    params=None,
    data=None
):

    base_url, headers = database_config()

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    async with aiohttp.ClientSession(
        headers=headers,
        timeout=timeout
    ) as session:

        async with session.request(
            method,
            f"{base_url}/{endpoint}",
            params=params,
            json=data
        ) as response:

            response.raise_for_status()

            if response.status == 204:
                return None

            return await response.json()


async def start_broadcast(
    draft_id,
    admin_id,
    confirmation
):

    recipients = confirmation["recipients"]

    if not recipients:

        return False

    if any(
        user_id not in ADMIN_IDS
        for user_id in recipients
    ):

        raise ValueError(
            "Недозволені отримувачі."
        )

    result = await database_request(
        "POST",
        "rpc/start_broadcast",
        data={
            "p_broadcast_id": draft_id,
            "p_admin_id": admin_id,
            "p_token": confirmation["token"],
            "p_hash": confirmation["hash"],
            "p_recipients": recipients
        }
    )

    return result is True


async def claim_recipient(
    broadcast_id,
    user_id
):

    result = await database_request(
        "PATCH",
        "broadcast_recipients",
        params={
            "broadcast_id": (
                f"eq.{broadcast_id}"
            ),
            "user_id": f"eq.{user_id}",
            "status": "eq.pending"
        },
        data={
            "status": "sending"
        }
    )

    return bool(result)


async def update_recipient(
    broadcast_id,
    user_id,
    status,
    error=None
):

    data = {
        "status": status,
        "error_text": (
            str(error)[:500]
            if error
            else None
        )
    }

    if status == "sent":

        data["sent_at"] = utc_now()

    result = await database_request(
        "PATCH",
        "broadcast_recipients",
        params={
            "broadcast_id": (
                f"eq.{broadcast_id}"
            ),
            "user_id": f"eq.{user_id}",
            "status": "eq.sending"
        },
        data=data
    )

    if not result:

        raise RuntimeError(
            "Recipient status not updated"
        )


async def mark_blocked(user_id):

    await database_request(
        "PATCH",
        "bot_users",
        params={
            "user_id": f"eq.{user_id}"
        },
        data={
            "is_blocked": True
        }
    )


def recipient_keyboard(draft):

    kb = InlineKeyboardBuilder()

    if draft.get(
        "include_catalog_button"
    ):

        kb.button(
            text="👟 Перейти до каталогу",
            callback_data="catalog_home"
        )

    kb.button(
        text="🔕 Відписатися від розсилок",
        callback_data="sub:off"
    )

    kb.adjust(1)

    return kb.as_markup()


async def deliver_message(
    bot,
    user_id,
    draft
):

    if user_id not in ADMIN_IDS:

        return (
            "failed",
            "Recipient is not an administrator"
        )

    keyboard = recipient_keyboard(
        draft
    )

    for attempt in range(2):

        try:

            if draft.get("photo_file_id"):

                await bot.send_photo(
                    chat_id=user_id,
                    photo=draft["photo_file_id"],
                    caption=draft["message_text"],
                    reply_markup=keyboard,
                    parse_mode=None
                )

            else:

                await bot.send_message(
                    chat_id=user_id,
                    text=draft["message_text"],
                    reply_markup=keyboard,
                    parse_mode=None
                )

            return "sent", None

        except TelegramRetryAfter as error:

            if (
                attempt == 0
                and error.retry_after <= 30
            ):

                await asyncio.sleep(
                    error.retry_after + 1
                )

                continue

            return "failed", str(error)

        except TelegramForbiddenError as error:

            return "blocked", str(error)

        except TelegramBadRequest as error:

            return "failed", str(error)

        except Exception:

            logging.exception(
                "Uncertain broadcast delivery"
            )

            return (
                "unknown",
                "Delivery result is uncertain"
            )

    return "failed", "Retry limit reached"


async def finish_broadcast(
    broadcast_id,
    counts,
    status
):

    result = await database_request(
        "PATCH",
        "broadcasts",
        params={
            "id": f"eq.{broadcast_id}",
            "status": "eq.sending"
        },
        data={
            "status": status,
            "sent_count": counts["sent"],
            "failed_count": counts["failed"],
            "blocked_count": counts["blocked"],
            "finished_at": utc_now()
        }
    )

    if not result:

        raise RuntimeError(
            "Broadcast status not updated"
        )


def report_keyboard():

    kb = InlineKeyboardBuilder()

    kb.button(
        text="📊 Історія розсилок",
        callback_data="ab:history"
    )

    kb.button(
        text="⬅️ До розсилок",
        callback_data="ap:broadcast"
    )

    kb.adjust(1)

    return kb.as_markup()


def report_text(
    broadcast_id,
    total,
    counts,
    status
):

    percent = round(
        counts["sent"] / total * 100,
        1
    ) if total else 0

    title = (
        "✅ РОЗСИЛКУ ЗАВЕРШЕНО"
        if status == "completed"
        else "⚠️ РОЗСИЛКУ ПЕРЕРВАНО"
    )

    remaining = max(
        0,
        total
        - counts["sent"]
        - counts["failed"]
        - counts["blocked"]
        - counts["unknown"]
    )

    return (
        f"{title}\n\n"
        f"Розсилка №{broadcast_id}\n"
        "🧪 Тестова розсилка\n\n"
        f"👥 Отримувачів: {total}\n"
        f"✅ Надіслано: {counts['sent']}\n"
        f"❌ Помилки: {counts['failed']}\n"
        f"🚫 Недоступні: {counts['blocked']}\n"
        f"⚠️ Невідомий результат: "
        f"{counts['unknown']}\n"
        f"⏳ Не оброблено: {remaining}\n\n"
        f"📊 Успішно надіслано: {percent}%"
    )


async def process_broadcast(
    bot,
    admin_id,
    confirmation
):

    draft = confirmation["draft"]

    broadcast_id = int(draft["id"])

    recipients = confirmation["recipients"]

    counts = {
        "sent": 0,
        "failed": 0,
        "blocked": 0,
        "unknown": 0
    }

    final_status = "completed"

    try:

        for user_id in recipients:

            claimed = await claim_recipient(
                broadcast_id,
                user_id
            )

            if not claimed:

                final_status = "failed"

                break

            status, error = await deliver_message(
                bot,
                user_id,
                draft
            )

            if status == "unknown":

                counts["unknown"] += 1

                final_status = "failed"

                # Leave the recipient in "sending".
                # Never retry uncertain delivery.

                break

            await update_recipient(
                broadcast_id,
                user_id,
                status,
                error
            )

            counts[status] += 1

            if status == "blocked":

                try:

                    await mark_blocked(
                        user_id
                    )

                except Exception:

                    logging.exception(
                        "Blocked user update error"
                    )

            await asyncio.sleep(
                SEND_DELAY
            )

    except Exception:

        final_status = "failed"

        logging.exception(
            "Broadcast processing error"
        )

    try:

        await finish_broadcast(
            broadcast_id,
            counts,
            final_status
        )

    except Exception:

        logging.exception(
            "Broadcast finalization error"
        )

        await bot.send_message(
            admin_id,
            f"⚠️ Розсилка №{broadcast_id}.\n\n"
            "Не вдалося підтвердити "
            "збереження результатів.\n"
            "Не запускай повторну розсилку.",
            reply_markup=report_keyboard()
        )

        return

    await bot.send_message(
        admin_id,
        report_text(
            broadcast_id,
            len(recipients),
            counts,
            final_status
        ),
        reply_markup=report_keyboard()
    )


@router.callback_query(
    F.data.startswith("bs:send:")
)
async def send_broadcast(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    admin_id = callback.from_user.id

    try:

        _, _, draft_id, token = (
            callback.data.split(":")
        )

        draft_id = int(draft_id)

    except (ValueError, TypeError):

        await callback.answer(
            "⚠️ Некоректне підтвердження.",
            show_alert=True
        )

        return

    if draft_id in active_broadcasts:

        await callback.answer(
            "⏳ Розсилка вже виконується.",
            show_alert=True
        )

        return

    active_broadcasts.add(draft_id)

    try:

        await callback.answer(
            "🔍 Перевіряємо розсилку..."
        )

        confirmation = (
            await validate_confirmation(
                draft_id,
                admin_id,
                token
            )
        )

        started = await start_broadcast(
            draft_id,
            admin_id,
            confirmation
        )

        if not started:

            await callback.message.answer(
                "⚠️ Розсилку не запущено.\n\n"
                "Підтвердження застаріло "
                "або розсилку вже запущено.",
                reply_markup=report_keyboard()
            )

            return

        try:

            await callback.message.edit_text(
                "📨 РОЗСИЛКУ ЗАПУЩЕНО\n\n"
                f"Розсилка №{draft_id}\n"
                "🧪 Тестова розсилка\n"
                f"Отримувачів: "
                f"{confirmation['count']}\n\n"
                "⏳ Очікуй підсумковий звіт.",
                reply_markup=None
            )

        except Exception:

            logging.exception(
                "Broadcast progress message error"
            )

        await process_broadcast(
            callback.bot,
            admin_id,
            confirmation
        )

    except ValueError as error:

        await callback.message.answer(
            f"⚠️ {error}",
            reply_markup=report_keyboard(),
            parse_mode=None
        )

    except Exception:

        logging.exception(
            "Broadcast start error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося підтвердити "
            "виконання розсилки.\n\n"
            "Перевір її статус перед "
            "повторною спробою.",
            reply_markup=report_keyboard()
        )

    finally:

        active_broadcasts.discard(
            draft_id
        )

