
import asyncio
import logging
import uuid

from collections import Counter
from datetime import datetime, timezone, timedelta

from broadcast_sender import database_request
from broadcast_builder import ADMIN_IDS


WORKER_ID = uuid.uuid4().hex

HEARTBEAT_INTERVAL = 15

HEARTBEAT_TIMEOUT = 120

RECOVERY_INTERVAL = 30


async def acquire_worker(broadcast_id):

    result = await database_request(
        "POST",
        "rpc/acquire_broadcast_worker",
        data={
            "p_broadcast_id": broadcast_id,
            "p_worker_id": WORKER_ID
        }
    )

    return result is True


async def refresh_heartbeat(broadcast_id):

    result = await database_request(
        "POST",
        "rpc/refresh_broadcast_heartbeat",
        data={
            "p_broadcast_id": broadcast_id,
            "p_worker_id": WORKER_ID
        }
    )

    return result is True


async def heartbeat_loop(
    broadcast_id,
    stop_event
):

    while not stop_event.is_set():

        try:

            active = await refresh_heartbeat(
                broadcast_id
            )

            if not active:

                logging.warning(
                    "Broadcast %s worker lease lost",
                    broadcast_id
                )

                stop_event.set()

                return

        except asyncio.CancelledError:

            raise

        except Exception:

            logging.exception(
                "Heartbeat failed for broadcast %s",
                broadcast_id
            )

            stop_event.set()

            return

        try:

            await asyncio.wait_for(
                stop_event.wait(),
                timeout=HEARTBEAT_INTERVAL
            )

        except asyncio.TimeoutError:

            pass


async def get_stale_broadcasts():

    cutoff = (
        datetime.now(timezone.utc)
        - timedelta(
            seconds=HEARTBEAT_TIMEOUT
        )
    ).isoformat()

    rows = []

    offset = 0

    limit = 100

    while True:

        result = await database_request(
            "GET",
            "broadcasts",
            params={
                "select": (
                    "id,admin_id,status,"
                    "heartbeat_at,started_at"
                ),
                "status": "eq.sending",
                "or": (
                    f"(heartbeat_at.lt.{cutoff},"
                    f"and(heartbeat_at.is.null,"
                    f"started_at.lt.{cutoff}))"
                ),
                "order": "id.asc",
                "limit": limit,
                "offset": offset
            }
        )

        if not result:

            break

        rows.extend(result)

        if len(result) < limit:

            break

        offset += limit

    return rows


async def recover_broadcast(broadcast_id):

    result = await database_request(
        "POST",
        "rpc/recover_broadcast",
        data={
            "p_broadcast_id": broadcast_id
        }
    )

    return result is True


async def get_recovered_broadcast(
    broadcast_id
):

    rows = await database_request(
        "GET",
        "broadcasts",
        params={
            "id": f"eq.{broadcast_id}",
            "select": (
                "id,admin_id,status,audience,"
                "total_recipients,sent_count,"
                "failed_count,blocked_count,"
                "recovered_at,recovery_reason"
            ),
            "limit": 1
        }
    )

    return rows[0] if rows else None


async def get_recipient_counts(
    broadcast_id
):

    counts = Counter()

    offset = 0

    limit = 500

    while True:

        rows = await database_request(
            "GET",
            "broadcast_recipients",
            params={
                "broadcast_id": (
                    f"eq.{broadcast_id}"
                ),
                "select": "user_id,status",
                "order": "user_id.asc",
                "limit": limit,
                "offset": offset
            }
        )

        if not rows:

            break

        for row in rows:

            counts[row["status"]] += 1

        if len(rows) < limit:

            break

        offset += limit

    return counts


def recovery_text(
    broadcast,
    counts
):

    broadcast_id = broadcast["id"]

    total = int(
        broadcast.get(
            "total_recipients"
        ) or 0
    )

    sent = counts["sent"]

    percent = round(
        sent / total * 100,
        1
    ) if total else 0

    status = (
        "✅ Завершено"
        if broadcast["status"] == "completed"
        else "⚠️ Перервано"
    )

    audience = (
        "🧪 Тестова"
        if broadcast["audience"] == "test"
        else "🛍 Клієнтська"
    )

    text = (
        "🛡 ВІДНОВЛЕННЯ РОЗСИЛКИ\n\n"

        f"📢 Розсилка №{broadcast_id}\n"

        f"Статус: {status}\n"

        f"Аудиторія: {audience}\n\n"

        "Виявлено втрату активності "
        "процесу відправки.\n\n"

        "📊 ВІДНОВЛЕНІ РЕЗУЛЬТАТИ\n\n"

        f"👥 Заплановано: {total}\n"

        f"✅ Надіслано: {sent}\n"

        f"❌ Помилки: {counts['failed']}\n"

        f"🚫 Недоступні: {counts['blocked']}\n"

        f"⏳ Не надіслано: {counts['pending']}\n"

        f"⚠️ Невідомий результат: "
        f"{counts['sending']}\n"

        f"⏭ Пропущено: {counts['skipped']}\n\n"

        f"📈 Успішність відправки: "
        f"{percent}%\n\n"

        "🔒 Автоматична повторна "
        "відправка не виконувалась.\n\n"

        "Детальна інформація доступна "
        "в історії та аналітиці розсилок."
    )

    if sum(counts.values()) != total:

        text += (
            "\n\n⚠️ Кількість записів "
            "отримувачів не збігається "
            "із запланованою кількістю."
        )

    return text


async def notify_admin(
    bot,
    broadcast_id
):

    broadcast = await get_recovered_broadcast(
        broadcast_id
    )

    if not broadcast:

        return

    admin_id = int(
        broadcast["admin_id"]
    )

    if admin_id not in ADMIN_IDS:

        logging.warning(
            "Recovery notification skipped: "
            "admin is not authorized"
        )

        return

    counts = await get_recipient_counts(
        broadcast_id
    )

    await bot.send_message(
        chat_id=admin_id,
        text=recovery_text(
            broadcast,
            counts
        ),
        parse_mode=None
    )


async def recover_interrupted_broadcasts(
    bot
):

    stale = await get_stale_broadcasts()

    recovered = 0

    for broadcast in stale:

        broadcast_id = int(
            broadcast["id"]
        )

        try:

            success = await recover_broadcast(
                broadcast_id
            )

            if not success:

                continue

            recovered += 1

            logging.info(
                "Broadcast %s recovered",
                broadcast_id
            )

            try:

                await notify_admin(
                    bot,
                    broadcast_id
                )

            except asyncio.CancelledError:

                raise

            except Exception:

                logging.exception(
                    "Recovery notification failed "
                    "for broadcast %s",
                    broadcast_id
                )

        except asyncio.CancelledError:

            raise

        except Exception:

            logging.exception(
                "Recovery failed for broadcast %s",
                broadcast_id
            )

    return recovered


async def recovery_loop(bot):

    logging.info(
        "Broadcast recovery worker started"
    )

    while True:

        try:

            recovered = (
                await recover_interrupted_broadcasts(
                    bot
                )
            )

            if recovered:

                logging.info(
                    "Recovered broadcasts: %s",
                    recovered
                )

        except asyncio.CancelledError:

            logging.info(
                "Broadcast recovery worker stopped"
            )

            raise

        except Exception:

            logging.exception(
                "Broadcast recovery loop error"
            )

        await asyncio.sleep(
            RECOVERY_INTERVAL
        )

