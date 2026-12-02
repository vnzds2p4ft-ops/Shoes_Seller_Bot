
import logging

from collections import Counter
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from broadcast_audience import check_admin
from broadcast_sender import database_request


router = Router()

KYIV = ZoneInfo("Europe/Kyiv")


PERIODS = {
    "today": "Сьогодні",
    "yesterday": "Вчора",
    "week": "7 днів",
    "month": "30 днів",
    "all": "За весь час"
}


TYPES = {
    "all": "Всі розсилки",
    "test": "Тестові",
    "clients": "Клієнтські"
}


def get_period(period):

    now = datetime.now(KYIV)

    today = now.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0
    )

    tomorrow = today + timedelta(days=1)

    if period == "today":

        return today, tomorrow

    if period == "yesterday":

        return (
            today - timedelta(days=1),
            today
        )

    if period == "week":

        return (
            today - timedelta(days=6),
            tomorrow
        )

    if period == "month":

        return (
            today - timedelta(days=29),
            tomorrow
        )

    return None, None


def parse_date(value):

    if not value:
        return None

    try:

        return datetime.fromisoformat(
            value.replace("Z", "+00:00")
        ).astimezone(KYIV)

    except (ValueError, TypeError):

        return None


def in_period(value, period):

    date = parse_date(value)

    if date is None:
        return False

    start, end = get_period(period)

    if start and date < start:
        return False

    if end and date >= end:
        return False

    return True


async def fetch_all(
    table,
    fields,
    order,
    filters=None
):

    rows = []

    offset = 0

    limit = 500

    while True:

        params = {
            "select": fields,
            "order": order,
            "limit": limit,
            "offset": offset
        }

        if filters:

            params.update(filters)

        result = await database_request(
            "GET",
            table,
            params=params
        )

        if not result:
            break

        rows.extend(result)

        if len(result) < limit:
            break

        offset += limit

    return rows


async def get_broadcasts(
    admin_id,
    period
):

    rows = await fetch_all(
        "broadcasts",
        (
            "id,admin_id,audience,status,"
            "total_recipients,sent_count,"
            "failed_count,blocked_count,"
            "created_at,started_at,finished_at"
        ),
        "id.desc",
        {
            "admin_id": f"eq.{admin_id}",
            "started_at": "not.is.null"
        }
    )

    return [
        row for row in rows
        if in_period(
            row.get("started_at"),
            period
        )
    ]


async def get_recipients(
    broadcast_ids
):

    if not broadcast_ids:

        return []

    rows = []

    batch_size = 50

    for start in range(
        0,
        len(broadcast_ids),
        batch_size
    ):

        batch = broadcast_ids[
            start:start + batch_size
        ]

        ids = ",".join(
            str(value)
            for value in batch
        )

        result = await fetch_all(
            "broadcast_recipients",
            "broadcast_id,user_id,status",
            "broadcast_id.asc,user_id.asc",
            {
                "broadcast_id": f"in.({ids})"
            }
        )

        rows.extend(result)

    return rows


async def calculate_statistics(
    admin_id,
    period="all",
    broadcast_type="all"
):

    if period not in PERIODS:

        raise ValueError(
            "Invalid period"
        )

    if broadcast_type not in TYPES:

        raise ValueError(
            "Invalid broadcast type"
        )

    all_broadcasts = await get_broadcasts(
        admin_id,
        period
    )

    test_count = sum(
        row["audience"] == "test"
        for row in all_broadcasts
    )

    clients_count = sum(
        row["audience"] != "test"
        for row in all_broadcasts
    )

    if broadcast_type == "test":

        broadcasts = [
            row for row in all_broadcasts
            if row["audience"] == "test"
        ]

    elif broadcast_type == "clients":

        broadcasts = [
            row for row in all_broadcasts
            if row["audience"] != "test"
        ]

    else:

        broadcasts = all_broadcasts

    broadcast_ids = [
        int(row["id"])
        for row in broadcasts
    ]

    recipients = await get_recipients(
        broadcast_ids
    )

    broadcast_statuses = {
        int(row["id"]): row["status"]
        for row in broadcasts
    }

    counts = Counter()

    for row in recipients:

        status = row.get("status")

        broadcast_id = int(
            row["broadcast_id"]
        )

        if status == "sending":

            if broadcast_statuses.get(
                broadcast_id
            ) == "sending":

                counts["processing"] += 1

            else:

                counts["unknown"] += 1

        else:

            counts[status] += 1

    total = sum(
        int(
            row.get("total_recipients") or 0
        )
        for row in broadcasts
    )

    sent = counts["sent"]

    success_rate = round(
        sent / total * 100,
        1
    ) if total else 0

    unique_recipients = len({
        row["user_id"]
        for row in recipients
    })

    unique_sent = len({
        row["user_id"]
        for row in recipients
        if row["status"] == "sent"
    })

    average_sent = round(
        sent / len(broadcasts),
        1
    ) if broadcasts else 0

    completed = sum(
        row["status"] == "completed"
        for row in broadcasts
    )

    failed = sum(
        row["status"] == "failed"
        for row in broadcasts
    )

    sending = sum(
        row["status"] == "sending"
        for row in broadcasts
    )

    cancelled = sum(
        row["status"] == "cancelled"
        for row in broadcasts
    )

    stored_sent = sum(
        int(row.get("sent_count") or 0)
        for row in broadcasts
    )

    stored_failed = sum(
        int(row.get("failed_count") or 0)
        for row in broadcasts
    )

    stored_blocked = sum(
        int(row.get("blocked_count") or 0)
        for row in broadcasts
    )

    mismatch = (
        stored_sent != counts["sent"]
        or stored_failed != counts["failed"]
        or stored_blocked != counts["blocked"]
        or total != len(recipients)
    )

    return {
        "broadcasts": len(broadcasts),
        "completed": completed,
        "failed": failed,
        "sending": sending,
        "cancelled": cancelled,
        "test_count": test_count,
        "clients_count": clients_count,
        "total": total,
        "recipient_records": len(recipients),
        "sent": sent,
        "errors": counts["failed"],
        "blocked": counts["blocked"],
        "pending": counts["pending"],
        "processing": counts["processing"],
        "unknown": counts["unknown"],
        "skipped": counts["skipped"],
        "success_rate": success_rate,
        "unique_recipients": unique_recipients,
        "unique_sent": unique_sent,
        "average_sent": average_sent,
        "mismatch": mismatch
    }


def statistics_text(
    stats,
    period,
    broadcast_type
):

    text = (
        "📈 АНАЛІТИКА РОЗСИЛОК\n\n"

        "👤 Твої розсилки\n"

        f"📅 Період: "
        f"{PERIODS[period]}\n"

        f"👥 Тип: "
        f"{TYPES[broadcast_type]}\n\n"

        "📊 ЗАГАЛЬНА СТАТИСТИКА\n\n"

        f"🚀 Запущено: "
        f"{stats['broadcasts']}\n"

        f"✅ Завершено: "
        f"{stats['completed']}\n"

        f"⚠️ Перервано: "
        f"{stats['failed']}\n"

        f"⏳ Активні: "
        f"{stats['sending']}\n"

        f"❌ Скасовано після запуску: "
        f"{stats['cancelled']}\n\n"

        "📨 РЕЗУЛЬТАТИ ВІДПРАВКИ\n\n"

        f"👥 Заплановано: "
        f"{stats['total']}\n"

        f"📋 Записів отримувачів: "
        f"{stats['recipient_records']}\n"

        f"✅ Надіслано: "
        f"{stats['sent']}\n"

        f"❌ Помилки: "
        f"{stats['errors']}\n"

        f"🚫 Недоступні: "
        f"{stats['blocked']}\n"

        f"⏳ Очікують: "
        f"{stats['pending']}\n"

        f"🔄 В обробці: "
        f"{stats['processing']}\n"

        f"⚠️ Невідомий результат: "
        f"{stats['unknown']}\n"

        f"⏭ Пропущено: "
        f"{stats['skipped']}\n\n"

        f"📈 Успішність відправки: "
        f"{stats['success_rate']}%\n\n"

        "👥 ОХОПЛЕННЯ\n\n"

        f"Унікальних отримувачів: "
        f"{stats['unique_recipients']}\n"

        f"Унікальних користувачів, "
        f"яким надіслано повідомлення: "
        f"{stats['unique_sent']}\n"

        f"Середня кількість надісланих "
        f"повідомлень на розсилку: "
        f"{stats['average_sent']}\n\n"

        "📋 ТИПИ РОЗСИЛОК ЗА ПЕРІОД\n\n"

        f"🧪 Тестові: "
        f"{stats['test_count']}\n"

        f"🛍 Клієнтські: "
        f"{stats['clients_count']}\n\n"

        "ℹ️ Період визначається за датою "
        "запуску розсилки.\n"

        "Надіслано не означає прочитано."
    )

    if stats["mismatch"]:

        text += (
            "\n\n⚠️ Збережені підсумки "
            "відрізняються від записів "
            "отримувачів. Розсилка може "
            "ще виконуватися або бути "
            "перерваною."
        )

    return text


def statistics_keyboard(
    period,
    broadcast_type
):

    kb = InlineKeyboardBuilder()

    for key, title in PERIODS.items():

        label = (
            f"✓ {title}"
            if key == period
            else title
        )

        kb.button(
            text=label,
            callback_data=(
                f"bst:view:{key}:"
                f"{broadcast_type}"
            )
        )

    kb.adjust(2, 2, 1)

    types = InlineKeyboardBuilder()

    for key, title in TYPES.items():

        label = (
            f"✓ {title}"
            if key == broadcast_type
            else title
        )

        types.button(
            text=label,
            callback_data=(
                f"bst:view:{period}:{key}"
            )
        )

    types.adjust(1)

    kb.attach(types)

    bottom = InlineKeyboardBuilder()

    bottom.button(
        text="🔄 Оновити",
        callback_data=(
            f"bst:refresh:{period}:"
            f"{broadcast_type}"
        )
    )

    bottom.button(
        text="⬅️ До історії",
        callback_data="ab:history"
    )

    bottom.button(
        text="⬅️ До розсилок",
        callback_data="ap:broadcast"
    )

    bottom.adjust(1)

    kb.attach(bottom)

    return kb.as_markup()


async def safe_edit(
    message,
    text,
    keyboard
):

    if message.photo:

        await message.answer(
            text,
            reply_markup=keyboard,
            parse_mode=None
        )

        try:

            await message.edit_reply_markup(
                reply_markup=None
            )

        except TelegramBadRequest:

            pass

        return

    try:

        await message.edit_text(
            text,
            reply_markup=keyboard,
            parse_mode=None
        )

    except TelegramBadRequest as error:

        if (
            "message is not modified"
            not in str(error).lower()
        ):

            raise


async def show_statistics(
    callback,
    period="all",
    broadcast_type="all"
):

    try:

        stats = await calculate_statistics(
            callback.from_user.id,
            period,
            broadcast_type
        )

        await safe_edit(
            callback.message,
            statistics_text(
                stats,
                period,
                broadcast_type
            ),
            statistics_keyboard(
                period,
                broadcast_type
            )
        )

    except Exception:

        logging.exception(
            "Broadcast statistics error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося завантажити "
            "аналітику розсилок."
        )


@router.callback_query(
    F.data == "ab:stats"
)
async def open_statistics(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    await callback.answer()

    await show_statistics(
        callback,
        "all",
        "all"
    )


@router.callback_query(
    F.data.startswith("bst:view:")
    | F.data.startswith("bst:refresh:")
)
async def change_statistics(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    try:

        _, action, period, broadcast_type = (
            callback.data.split(":")
        )

        if (
            period not in PERIODS
            or broadcast_type not in TYPES
        ):

            raise ValueError(
                "Invalid statistics filters"
            )

    except (ValueError, AttributeError):

        await callback.answer(
            "⚠️ Некоректні параметри.",
            show_alert=True
        )

        return

    await callback.answer()

    await show_statistics(
        callback,
        period,
        broadcast_type
    )

