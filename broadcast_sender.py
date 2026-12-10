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
import broadcast_confirmation as confirmation_module
from broadcast_confirmation import validate_confirmation


router = Router()

SEND_INTERVAL = 0.2
_send_lock = asyncio.Lock()
_next_send_at = 0.0
_pause_until = 0.0

active_broadcasts = set()


class WorkerLeaseLost(RuntimeError):
    pass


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


async def ensure_worker(
    broadcast_id,
    stop_event
):

    from broadcast_recovery import refresh_heartbeat

    if stop_event.is_set():

        raise WorkerLeaseLost(
            "Broadcast worker stopped"
        )

    try:

        active = await refresh_heartbeat(
            broadcast_id
        )

    except Exception as error:

        stop_event.set()

        raise WorkerLeaseLost(
            "Worker verification failed"
        ) from error

    if not active or stop_event.is_set():

        stop_event.set()

        raise WorkerLeaseLost(
            "Broadcast worker lease lost"
        )


async def start_broadcast(
    draft_id,
    admin_id,
    confirmation
):

    audience = confirmation["draft"].get("audience")
    if not audience_allowed(audience):
        raise ValueError("Клієнтські розсилки поки вимкнено.")

    recipients = confirmation["recipients"]
    if not recipients:
        return False
    if admin_id not in ADMIN_IDS or any(uid not in ADMIN_IDS for uid in recipients):
        raise ValueError("Недозволені отримувачі.")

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


async def claim_recipient(broadcast_id, user_id, stop_event):
    from broadcast_recovery import WORKER_ID

    await ensure_worker(broadcast_id, stop_event)

    result = await database_request(
        "POST",
        "rpc/update_broadcast_recipient",
        data={
            "p_broadcast_id": broadcast_id,
            "p_worker_id": WORKER_ID,
            "p_user_id": user_id,
            "p_status": "sending",
            "p_error": None
        }
    )

    return result is True


async def update_recipient(
    broadcast_id, user_id, status, stop_event, error=None
):
    from broadcast_recovery import WORKER_ID

    await ensure_worker(broadcast_id, stop_event)

    result = await database_request(
        "POST",
        "rpc/update_broadcast_recipient",
        data={
            "p_broadcast_id": broadcast_id,
            "p_worker_id": WORKER_ID,
            "p_user_id": user_id,
            "p_status": status,
            "p_error": str(error)[:500] if error else None
        }
    )

    if result is not True:
        stop_event.set()
        raise WorkerLeaseLost("Recipient update rejected")


def audience_allowed(audience):
    if audience == "test":
        return True
    return (
        audience in {"subscribed", "buyers", "regular", "new"}
        and getattr(confirmation_module, "CLIENT_BROADCAST_MODE", "disabled")
        in {"admin_only", "enabled"}
    )


def audience_label(audience):
    return {
        "test": "🧪 Тестова розсилка",
        "subscribed": "🧪 Клієнтський тест — Всі підписані",
        "buyers": "🧪 Клієнтський тест — Покупці",
        "regular": "🧪 Клієнтський тест — Постійні покупці",
        "new": "🧪 Клієнтський тест — Нові користувачі",
    }.get(audience, "Невідома аудиторія")


async def check_recipient_eligibility(user_id, draft):
    """Fail closed; both Python and database allowlists remain mandatory."""
    audience = draft.get("audience")
    if not audience_allowed(audience) or user_id not in ADMIN_IDS:
        return False, "Недозволений отримувач або режим"
    rows = await database_request(
        "GET", "broadcast_test_users",
        params={"user_id": f"eq.{user_id}", "select": "user_id", "limit": 1}
    )
    if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("user_id") != user_id:
        return False, "Отримувач відсутній у тестовому списку"
    if audience == "test":
        return True, None
    allowed = await database_request(
        "POST", "rpc/can_receive_broadcast",
        data={"p_user_id": user_id}
    )
    if allowed is True:
        return True, None
    if allowed is False:
        return False, "Користувач не підписаний або недоступний"
    raise RuntimeError("Invalid eligibility RPC response")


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

    if draft.get("include_catalog_button"):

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


async def wait_for_send_slot(stop_event):
    """Called under the shared lock; use a monotonic clock."""
    loop = asyncio.get_running_loop()
    while True:
        if stop_event.is_set():
            raise WorkerLeaseLost("Worker stopped before send slot")
        delay = max(_next_send_at, _pause_until) - loop.time()
        if delay <= 0:
            return
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass


async def deliver_message(
    bot,
    user_id,
    draft,
    stop_event
):

    if not audience_allowed(draft.get("audience")) or user_id not in ADMIN_IDS:
        return "skipped", "Недозволений отримувач або режим"

    broadcast_id = int(draft["id"])

    keyboard = recipient_keyboard(draft)

    global _next_send_at, _pause_until

    for attempt in range(2):
        async with _send_lock:
            await wait_for_send_slot(stop_event)

            await ensure_worker(
                broadcast_id,
                stop_event
            )

            try:
                allowed, reason = await check_recipient_eligibility(
                    user_id, draft
                )
            except Exception:
                logging.exception("Recipient eligibility check failed")
                return "skipped", "Не вдалося перевірити підписку"

            if not allowed:
                return "skipped", reason

            if stop_event.is_set():
                raise WorkerLeaseLost("Worker stopped before delivery")

            # Reserve once per logical delivery; ambiguous or failed sends still count conservatively.
            if attempt == 0:
                try:
                    reserved = await database_request("POST", "rpc/smart_marketing_claim_manual", data={"p_broadcast_id":broadcast_id,"p_user_id":user_id})
                except Exception:
                    logging.exception("Shared marketing gate unavailable")
                    return "skipped", "Не вдалося перевірити спільний ліміт"
                if reserved is not True:
                    return "skipped", "Ліміт, тихі години, відсутня згода або повтор"
            # Even a test recipient must still consent on retry.
            if await database_request("POST", "rpc/can_receive_broadcast", data={"p_user_id":user_id}) is not True:
                return "skipped", "Користувач не підписаний або недоступний"
            if stop_event.is_set():
                raise WorkerLeaseLost("Worker stopped before delivery")

            _next_send_at = asyncio.get_running_loop().time() + SEND_INTERVAL

            try:

                if draft.get("photo_file_id"):

                    await asyncio.wait_for(
                        bot.send_photo(
                            chat_id=user_id,
                            photo=draft["photo_file_id"],
                            caption=draft["message_text"],
                            reply_markup=keyboard,
                            parse_mode=None
                        ),
                        timeout=45
                    )

                else:

                    await asyncio.wait_for(
                        bot.send_message(
                            chat_id=user_id,
                            text=draft["message_text"],
                            reply_markup=keyboard,
                            parse_mode=None
                        ),
                        timeout=45
                    )

                return "sent", None

            except TelegramRetryAfter as error:
                _pause_until = max(
                    _pause_until,
                    asyncio.get_running_loop().time() + error.retry_after + 1
                )
                if attempt == 0 and error.retry_after <= 30:
                    continue
                return "failed", str(error)

            except TelegramForbiddenError as error:

                return "blocked", str(error)

            except TelegramBadRequest as error:

                return "failed", str(error)

            except asyncio.CancelledError:

                raise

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
    broadcast_id, counts, status, stop_event
):
    from broadcast_recovery import WORKER_ID

    await ensure_worker(broadcast_id, stop_event)

    result = await database_request(
        "POST",
        "rpc/finish_broadcast_worker",
        data={
            "p_broadcast_id": broadcast_id,
            "p_worker_id": WORKER_ID,
            "p_status": status
        }
    )

    if result is not True:
        stop_event.set()
        raise WorkerLeaseLost("Broadcast finalization rejected")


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
    status,
    audience="test"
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
        - counts.get("skipped", 0)
    )

    return (
        f"{title}\n\n"
        f"Розсилка №{broadcast_id}\n"
        f"{audience_label(audience)}\n\n"
        f"👥 Отримувачів: {total}\n"
        f"✅ Надіслано: {counts['sent']}\n"
        f"❌ Помилки: {counts['failed']}\n"
        f"🚫 Недоступні: {counts['blocked']}\n"
        f"⚠️ Невідомий результат: "
        f"{counts['unknown']}\n"
        f"⏭ Пропущено: "
        f"{counts.get('skipped', 0)}\n"
        f"⏳ Не оброблено: {remaining}\n\n"
        f"📊 Успішно надіслано: {percent}%"
    )


async def process_broadcast(
    bot,
    admin_id,
    confirmation
):

    from broadcast_recovery import (
        acquire_worker,
        heartbeat_loop,
        get_recipient_counts
    )

    draft = confirmation["draft"]

    broadcast_id = int(draft["id"])

    recipients = confirmation["recipients"]

    acquired = await acquire_worker(
        broadcast_id
    )

    if not acquired:

        await bot.send_message(
            admin_id,
            "⚠️ Не вдалося отримати "
            "доступ до процесу розсилки.\n\n"
            "Перевір її статус в історії.",
            reply_markup=report_keyboard()
        )

        return

    stop_event = asyncio.Event()

    heartbeat_task = asyncio.create_task(
        heartbeat_loop(
            broadcast_id,
            stop_event
        )
    )

    final_status = "completed"

    report_counts = None

    try:

        try:

            for user_id in recipients:

                claimed = await claim_recipient(
                    broadcast_id,
                    user_id,
                    stop_event
                )

                if not claimed:

                    final_status = "failed"

                    break

                status, error = await deliver_message(
                    bot,
                    user_id,
                    draft,
                    stop_event
                )

                if status == "unknown":

                    final_status = "failed"

                    # Never retry uncertain delivery.
                    # Keep the recipient in "sending".

                    break

                await update_recipient(
                    broadcast_id,
                    user_id,
                    status,
                    stop_event,
                    error
                )

                if status == "blocked":

                    try:

                        await mark_blocked(user_id)

                    except Exception:

                        logging.exception(
                            "Blocked user update error"
                        )


        except WorkerLeaseLost:

            raise

        except asyncio.CancelledError:

            raise

        except Exception:

            final_status = "failed"

            logging.exception(
                "Broadcast processing error"
            )

        await ensure_worker(
            broadcast_id,
            stop_event
        )

        actual = await get_recipient_counts(
            broadcast_id
        )

        report_counts = {
            "sent": actual["sent"],
            "failed": actual["failed"],
            "blocked": actual["blocked"],
            "unknown": actual["sending"],
            "skipped": actual["skipped"]
        }

        if (
            actual["pending"] > 0
            or actual["sending"] > 0
            or sum(actual.values()) != len(recipients)
        ):

            final_status = "failed"

        await finish_broadcast(
            broadcast_id,
            report_counts,
            final_status,
            stop_event
        )

        rows = await database_request(
            "GET",
            "broadcasts",
            params={
                "id": f"eq.{broadcast_id}",
                "select": "status,sent_count,failed_count,blocked_count",
                "limit": 1
            }
        )

        if not rows or rows[0]["status"] not in ("completed", "failed"):
            raise RuntimeError("Final broadcast status not confirmed")

        final_status = rows[0]["status"]
        for key in ("sent", "failed", "blocked"):
            report_counts[key] = int(rows[0][key])


    except asyncio.CancelledError:

        logging.warning(
            "Broadcast %s interrupted by shutdown",
            broadcast_id
        )

        raise

    except WorkerLeaseLost:

        logging.warning(
            "Broadcast %s lost worker lease",
            broadcast_id
        )

        await bot.send_message(
            admin_id,
            f"⚠️ Розсилку №{broadcast_id} "
            "призупинено.\n\n"
            "Втрачено доступ до процесу "
            "відправки.\n\n"
            "Не запускай повторну розсилку. "
            "Перевір її статус в історії.",
            reply_markup=report_keyboard()
        )

        return

    except Exception:

        logging.exception(
            "Broadcast finalization error"
        )

        await bot.send_message(
            admin_id,
            f"⚠️ Розсилка №{broadcast_id}.\n\n"
            "Не вдалося підтвердити "
            "збереження результатів.\n\n"
            "Не запускай повторну розсилку.",
            reply_markup=report_keyboard()
        )

        return

    finally:

        stop_event.set()

        heartbeat_task.cancel()

        try:

            await heartbeat_task

        except asyncio.CancelledError:

            pass

    await bot.send_message(
        admin_id,
        report_text(
            broadcast_id,
            len(recipients),
            report_counts,
            final_status,
            draft.get("audience")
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

        confirmation = await validate_confirmation(
            draft_id,
            admin_id,
            token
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
                f"{audience_label(confirmation['draft'].get('audience'))}\n"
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

    except asyncio.CancelledError:

        raise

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
