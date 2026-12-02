
import logging

from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from broadcast_audience import (
    AUDIENCES,
    check_admin
)

from broadcast_sender import database_request


router = Router()

PAGE_SIZE = 5

KYIV = ZoneInfo("Europe/Kyiv")


STATUSES = {
    "draft": "📝 Чернетка",
    "sending": "⏳ Виконується",
    "completed": "✅ Завершено",
    "cancelled": "❌ Скасовано",
    "failed": "⚠️ Перервано"
}


FILTERS = {
    "all": "📋 Всі розсилки",
    "completed": "✅ Завершені",
    "cancelled": "❌ Скасовані",
    "failed": "⚠️ Перервані",
    "sending": "⏳ Активні"
}


def format_date(value):

    if not value:
        return "—"

    try:

        date = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        return date.astimezone(
            KYIV
        ).strftime("%d.%m.%Y %H:%M")

    except (ValueError, TypeError):

        return "—"


def short_text(text, limit=45):

    text = " ".join(
        (text or "").split()
    )

    if len(text) <= limit:
        return text

    return text[:limit] + "…"


async def get_history(
    admin_id,
    category="all"
):

    if category not in FILTERS:

        raise ValueError(
            "Invalid history category"
        )

    rows = []

    offset = 0

    limit = 100

    while True:

        params = {
            "admin_id": f"eq.{admin_id}",
            "select": (
                "id,admin_id,message_text,"
                "photo_file_id,audience,"
                "include_catalog_button,status,"
                "total_recipients,sent_count,"
                "failed_count,blocked_count,"
                "created_at,started_at,finished_at"
            ),
            "order": "id.desc",
            "limit": limit,
            "offset": offset
        }

        if category == "all":

            params["status"] = "neq.draft"

        else:

            params["status"] = (
                f"eq.{category}"
            )

        result = await database_request(
            "GET",
            "broadcasts",
            params=params
        )

        if not result:
            break

        rows.extend(result)

        if len(result) < limit:
            break

        offset += limit

    return rows


async def get_history_item(
    broadcast_id,
    admin_id
):

    rows = await database_request(
        "GET",
        "broadcasts",
        params={
            "id": f"eq.{broadcast_id}",
            "admin_id": f"eq.{admin_id}",
            "status": "neq.draft",
            "select": "*",
            "limit": 1
        }
    )

    return rows[0] if rows else None


async def get_delivery_results(
    broadcast_id
):

    rows = []

    offset = 0

    limit = 100

    while True:

        result = await database_request(
            "GET",
            "broadcast_recipients",
            params={
                "broadcast_id": (
                    f"eq.{broadcast_id}"
                ),
                "select": (
                    "user_id,status,"
                    "sent_at,error_text"
                ),
                "order": "user_id.asc",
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


def delivery_counts(rows):

    counts = {
        "pending": 0,
        "sending": 0,
        "sent": 0,
        "failed": 0,
        "blocked": 0,
        "skipped": 0
    }

    for row in rows:

        status = row.get("status")

        if status in counts:

            counts[status] += 1

    return counts


def history_menu():

    kb = InlineKeyboardBuilder()

    for category, title in FILTERS.items():

        kb.button(
            text=title,
            callback_data=(
                f"bh:list:{category}:0"
            )
        )

    kb.button(
        text="🔄 Оновити",
        callback_data="ab:history"
    )

    kb.button(
        text="⬅️ До розсилок",
        callback_data="ap:broadcast"
    )

    kb.adjust(1)

    return kb.as_markup()


def history_summary(rows):

    completed = sum(
        row["status"] == "completed"
        for row in rows
    )

    cancelled = sum(
        row["status"] == "cancelled"
        for row in rows
    )

    failed = sum(
        row["status"] == "failed"
        for row in rows
    )

    sending = sum(
        row["status"] == "sending"
        for row in rows
    )

    total = sum(
        int(row.get("total_recipients") or 0)
        for row in rows
    )

    sent = sum(
        int(row.get("sent_count") or 0)
        for row in rows
    )

    errors = sum(
        int(row.get("failed_count") or 0)
        for row in rows
    )

    blocked = sum(
        int(row.get("blocked_count") or 0)
        for row in rows
    )

    percent = round(
        sent / total * 100, 1
    ) if total else 0

    text = (
        "📊 ІСТОРІЯ РОЗСИЛОК\n\n"
        "👤 Твої розсилки\n\n"
        f"📋 Всього: {len(rows)}\n"
        f"✅ Завершено: {completed}\n"
        f"❌ Скасовано: {cancelled}\n"
        f"⚠️ Перервано: {failed}\n"
        f"⏳ Активні: {sending}\n\n"
        "📨 РЕЗУЛЬТАТИ\n\n"
        f"👥 Отримувачів: {total}\n"
        f"✅ Надіслано: {sent}\n"
        f"❌ Помилки: {errors}\n"
        f"🚫 Недоступні: {blocked}\n"
        f"📈 Успішність: {percent}%\n\n"
        "Показники за збереженими "
        "підсумками розсилок.\n\n"
        "📋 ОСТАННІ РОЗСИЛКИ\n\n"
    )

    if not rows:

        text += "Історія поки порожня."

    for row in rows[:3]:

        status = STATUSES.get(
            row["status"],
            row["status"]
        )

        text += (
            f"№{row['id']} — {status}\n"
            f"{short_text(row['message_text'])}\n"
            f"📅 {format_date(row['created_at'])}\n"
            f"📨 {row['sent_count']}/"
            f"{row['total_recipients']}\n\n"
        )

    return text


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

        if "message is not modified" not in str(
            error
        ).lower():

            raise


async def show_history(
    message,
    admin_id,
    category,
    page=0
):

    rows = await get_history(
        admin_id,
        category
    )

    total_pages = max(
        1,
        (len(rows) + PAGE_SIZE - 1)
        // PAGE_SIZE
    )

    page = max(
        0,
        min(page, total_pages - 1)
    )

    start = page * PAGE_SIZE

    current = rows[
        start:start + PAGE_SIZE
    ]

    text = (
        f"{FILTERS[category].upper()}\n\n"
        f"📋 Всього: {len(rows)}\n"
        f"📄 Сторінка: "
        f"{page + 1}/{total_pages}\n\n"
    )

    kb = InlineKeyboardBuilder()

    if not current:

        text += "Розсилок не знайдено."

    for row in current:

        status = STATUSES.get(
            row["status"],
            row["status"]
        )

        audience = AUDIENCES.get(
            row["audience"],
            row["audience"]
        )

        text += (
            f"№{row['id']} — {status}\n"
            f"{short_text(row['message_text'])}\n"
            f"👥 {audience}\n"
            f"📅 {format_date(row['created_at'])}\n"
            f"📨 Надіслано: "
            f"{row['sent_count']}/"
            f"{row['total_recipients']}\n\n"
        )

        kb.button(
            text=(
                f"№{row['id']} — "
                f"{short_text(row['message_text'], 25)}"
            ),
            callback_data=(
                f"bh:item:{row['id']}:"
                f"{category}:{page}"
            )
        )

    kb.adjust(1)

    navigation = InlineKeyboardBuilder()

    if page > 0:

        navigation.button(
            text="⬅️",
            callback_data=(
                f"bh:list:{category}:{page - 1}"
            )
        )

    navigation.button(
        text=f"{page + 1}/{total_pages}",
        callback_data=(
            f"bh:list:{category}:{page}"
        )
    )

    if page + 1 < total_pages:

        navigation.button(
            text="➡️",
            callback_data=(
                f"bh:list:{category}:{page + 1}"
            )
        )

    navigation.adjust(3)

    kb.attach(navigation)

    bottom = InlineKeyboardBuilder()

    bottom.button(
        text="🔄 Оновити",
        callback_data=(
            f"bh:list:{category}:{page}"
        )
    )

    bottom.button(
        text="⬅️ До історії",
        callback_data="ab:history"
    )

    bottom.adjust(1)

    kb.attach(bottom)

    await safe_edit(
        message,
        text,
        kb.as_markup()
    )


def item_keyboard(
    broadcast_id,
    category,
    page
):

    kb = InlineKeyboardBuilder()

    kb.button(
        text="👁 Переглянути повідомлення",
        callback_data=(
            f"bh:content:{broadcast_id}:"
            f"{category}:{page}"
        )
    )

    kb.button(
        text="👥 Отримувачі",
        callback_data=(
            f"bh:users:{broadcast_id}:"
            f"{category}:{page}:0"
        )
    )

    kb.button(
        text="🔄 Оновити",
        callback_data=(
            f"bh:item:{broadcast_id}:"
            f"{category}:{page}"
        )
    )

    kb.button(
        text="⬅️ До списку",
        callback_data=(
            f"bh:list:{category}:{page}"
        )
    )

    kb.adjust(1)

    return kb.as_markup()


async def show_item(
    message,
    admin_id,
    broadcast_id,
    category,
    page
):

    draft = await get_history_item(
        broadcast_id,
        admin_id
    )

    if not draft:

        await message.answer(
            "⚠️ Розсилка недоступна."
        )

        return

    rows = await get_delivery_results(
        broadcast_id
    )

    counts = delivery_counts(rows)

    total = int(
        draft.get("total_recipients") or 0
    )

    percent = round(
        counts["sent"] / total * 100, 1
    ) if total else 0

    status = STATUSES.get(
        draft["status"],
        draft["status"]
    )

    audience = AUDIENCES.get(
        draft["audience"],
        draft["audience"]
    )

    message_format = (
        "Фото з текстом"
        if draft.get("photo_file_id")
        else "Текст"
    )

    catalog = (
        "Так"
        if draft.get("include_catalog_button")
        else "Ні"
    )

    text = (
        f"📊 РОЗСИЛКА №{broadcast_id}\n\n"
        f"Статус: {status}\n"
        f"👥 Аудиторія: {audience}\n"
        f"📋 Формат: {message_format}\n"
        f"👟 Кнопка каталогу: {catalog}\n\n"
        f"📅 Створено: "
        f"{format_date(draft['created_at'])}\n"
        f"🚀 Запущено: "
        f"{format_date(draft['started_at'])}\n"
        f"🏁 Завершено: "
        f"{format_date(draft['finished_at'])}\n\n"
        "📨 РЕЗУЛЬТАТИ ДОСТАВКИ\n\n"
        f"👥 Заплановано: {total}\n"
        f"📋 Записів отримувачів: {len(rows)}\n"
        f"✅ Надіслано: {counts['sent']}\n"
        f"❌ Помилки: {counts['failed']}\n"
        f"🚫 Недоступні: {counts['blocked']}\n"
        f"⏳ Очікують: {counts['pending']}\n"
        f"⚠️ Незавершені: {counts['sending']}\n"
        f"⏭ Пропущено: {counts['skipped']}\n\n"
        f"📈 Успішність: {percent}%\n\n"
        "📝 Повідомлення:\n"
        f"{short_text(draft['message_text'], 150)}"
    )

    if len(rows) != total:

        text += (
            "\n\n⚠️ Кількість записів "
            "не збігається з планом."
        )

    if (
        counts["sent"] != draft["sent_count"]
        or counts["failed"] != draft["failed_count"]
        or counts["blocked"] != draft["blocked_count"]
    ):

        text += (
            "\n\n⚠️ Збережені підсумки "
            "відрізняються від записів доставки."
        )

    await safe_edit(
        message,
        text,
        item_keyboard(
            broadcast_id,
            category,
            page
        )
    )


@router.callback_query(
    F.data == "ab:history"
)
async def open_history(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        rows = await get_history(
            callback.from_user.id
        )

        await safe_edit(
            callback.message,
            history_summary(rows),
            history_menu()
        )

    except Exception:

        logging.exception(
            "Broadcast history error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося відкрити "
            "історію розсилок."
        )


@router.callback_query(
    F.data.startswith("bh:list:")
)
async def open_history_list(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        _, _, category, page = (
            callback.data.split(":")
        )

        await show_history(
            callback.message,
            callback.from_user.id,
            category,
            int(page)
        )

    except Exception:

        logging.exception(
            "Broadcast history list error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося завантажити список."
        )


@router.callback_query(
    F.data.startswith("bh:item:")
)
async def open_history_item(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        _, _, broadcast_id, category, page = (
            callback.data.split(":")
        )

        await show_item(
            callback.message,
            callback.from_user.id,
            int(broadcast_id),
            category,
            int(page)
        )

    except Exception:

        logging.exception(
            "Broadcast history item error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося відкрити розсилку."
        )


@router.callback_query(
    F.data.startswith("bh:content:")
)
async def open_history_content(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        _, _, broadcast_id, category, page = (
            callback.data.split(":")
        )

        draft = await get_history_item(
            int(broadcast_id),
            callback.from_user.id
        )

        if not draft:

            await callback.message.answer(
                "⚠️ Розсилка недоступна."
            )

            return

        kb = InlineKeyboardBuilder()

        kb.button(
            text="⬅️ До розсилки",
            callback_data=(
                f"bh:item:{broadcast_id}:"
                f"{category}:{page}"
            )
        )

        await callback.message.answer(
            f"📝 Збережене повідомлення "
            f"розсилки №{broadcast_id}"
        )

        if draft.get("photo_file_id"):

            await callback.message.answer_photo(
                photo=draft["photo_file_id"],
                caption=draft["message_text"],
                reply_markup=kb.as_markup(),
                parse_mode=None
            )

        else:

            await callback.message.answer(
                draft["message_text"],
                reply_markup=kb.as_markup(),
                parse_mode=None
            )

    except Exception:

        logging.exception(
            "Broadcast content error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося відкрити повідомлення."
        )


@router.callback_query(
    F.data.startswith("bh:users:")
)
async def open_history_recipients(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        (
            _, _,
            broadcast_id,
            category,
            history_page,
            page
        ) = callback.data.split(":")

        broadcast_id = int(broadcast_id)

        draft = await get_history_item(
            broadcast_id,
            callback.from_user.id
        )

        if not draft:

            await callback.message.answer(
                "⚠️ Розсилка недоступна."
            )

            return

        rows = await get_delivery_results(
            broadcast_id
        )

        page_size = 5

        total_pages = max(
            1,
            (len(rows) + page_size - 1)
            // page_size
        )

        page = max(
            0,
            min(int(page), total_pages - 1)
        )

        start = page * page_size

        current = rows[
            start:start + page_size
        ]

        labels = {
            "pending": "⏳ Очікує",
            "sending": "⚠️ Незавершено",
            "sent": "✅ Надіслано",
            "failed": "❌ Помилка",
            "blocked": "🚫 Недоступний",
            "skipped": "⏭ Пропущено"
        }

        text = (
            "👥 ОТРИМУВАЧІ\n\n"
            f"Розсилка №{broadcast_id}\n"
            f"Всього: {len(rows)}\n"
            f"Сторінка: {page + 1}/{total_pages}\n\n"
        )

        if not current:

            text += "Отримувачів немає."

        for row in current:

            status = labels.get(
                row["status"],
                row["status"]
            )

            text += (
                f"👤 ID: {row['user_id']}\n"
                f"Статус: {status}\n"
                f"📅 {format_date(row['sent_at'])}\n"
            )

            if row.get("error_text"):

                text += (
                    "Помилка: "
                    f"{short_text(row['error_text'], 100)}\n"
                )

            text += "\n"

        kb = InlineKeyboardBuilder()

        prefix = (
            f"bh:users:{broadcast_id}:"
            f"{category}:{history_page}:"
        )

        if page > 0:

            kb.button(
                text="⬅️",
                callback_data=(
                    f"{prefix}{page - 1}"
                )
            )

        kb.button(
            text=f"{page + 1}/{total_pages}",
            callback_data=f"{prefix}{page}"
        )

        if page + 1 < total_pages:

            kb.button(
                text="➡️",
                callback_data=(
                    f"{prefix}{page + 1}"
                )
            )

        kb.adjust(3)

        bottom = InlineKeyboardBuilder()

        bottom.button(
            text="⬅️ До розсилки",
            callback_data=(
                f"bh:item:{broadcast_id}:"
                f"{category}:{history_page}"
            )
        )

        bottom.adjust(1)

        kb.attach(bottom)

        await safe_edit(
            callback.message,
            text,
            kb.as_markup()
        )

    except Exception:

        logging.exception(
            "Broadcast recipients error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося завантажити "
            "отримувачів."
        )

