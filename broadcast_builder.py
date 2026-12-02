
import os
import aiohttp
import logging

from aiogram import Router, F
from aiogram.types import (
    Message,
    CallbackQuery,
    ForceReply
)
from aiogram.utils.keyboard import InlineKeyboardBuilder


router = Router()


ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv(
        "ADMIN_IDS", ""
    ).split(",")
    if value.strip().isdigit()
}


SUPABASE_URL = os.getenv(
    "SUPABASE_URL", ""
).rstrip("/")

SUPABASE_KEY = os.getenv(
    "SUPABASE_KEY", ""
)

if SUPABASE_URL.endswith("/rest/v1"):
    SUPABASE_URL = SUPABASE_URL[:-8]


pending_messages = {}

TEXT_PROMPT = (
    "📝 ВВЕДЕННЯ ТЕКСТУ РОЗСИЛКИ\n\n"
    "Надішли текст у відповідь "
    "на це повідомлення.\n\n"
    "Максимум 4000 символів."
)

PHOTO_PROMPT = (
    "📸 ВВЕДЕННЯ ФОТО РОЗСИЛКИ\n\n"
    "Надішли фотографію з підписом "
    "у відповідь на це повідомлення.\n\n"
    "Максимум 1000 символів підпису."
)


def get_config():

    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError(
            "Supabase is not configured"
        )

    url = (
        f"{SUPABASE_URL}/rest/v1/broadcasts"
    )

    headers = {
        "apikey": SUPABASE_KEY,
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }

    return url, headers


async def create_draft(
    admin_id,
    text,
    photo_file_id=None
):

    url, headers = get_config()

    data = {
        "admin_id": admin_id,
        "message_text": text,
        "photo_file_id": photo_file_id,
        "audience": "test",
        "include_catalog_button": True,
        "status": "draft"
    }

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        async with session.post(
            url,
            json=data
        ) as response:

            response.raise_for_status()

            result = await response.json()

            if not result:
                raise RuntimeError(
                    "Draft was not returned"
                )

            return result[0]


async def get_draft(draft_id):

    url, headers = get_config()

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        async with session.get(
            url,
            params={
                "id": f"eq.{int(draft_id)}",
                "status": "eq.draft",
                "select": "*",
                "limit": "1"
            }
        ) as response:

            response.raise_for_status()

            result = await response.json()

            return result[0] if result else None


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


def format_keyboard():

    kb = InlineKeyboardBuilder()

    kb.button(
        text="📝 Текстове повідомлення",
        callback_data="bb:format:text"
    )

    kb.button(
        text="📸 Фото з текстом",
        callback_data="bb:format:photo"
    )

    kb.button(
        text="❌ Скасувати",
        callback_data="bb:cancel"
    )

    kb.adjust(1)

    return kb.as_markup()


def cancel_keyboard():

    kb = InlineKeyboardBuilder()

    kb.button(
        text="❌ Скасувати створення",
        callback_data="bb:cancel"
    )

    kb.adjust(1)

    return kb.as_markup()



def draft_keyboard(draft_id):

    kb = InlineKeyboardBuilder()

    kb.button(
        text="👁 Передперегляд розсилки",
        callback_data=f"bp:open:{draft_id}"
    )

    kb.button(
        text="👥 Обрати аудиторію",
        callback_data=f"bb:audience:{draft_id}"
    )

    kb.button(
        text="💾 Зберегти та вийти",
        callback_data="ap:broadcast"
    )

    kb.button(
        text="❌ Скасувати чернетку",
        callback_data=f"bb:discard:{draft_id}"
    )

    kb.adjust(1)

    return kb.as_markup()

    kb.button(
        text="💾 Зберегти та вийти",
        callback_data="ap:broadcast"
    )

    kb.button(
        text="❌ Скасувати чернетку",
        callback_data=f"bb:discard:{draft_id}"
    )
    
    kb.adjust(1)

    return kb.as_markup()


async def show_draft(message, draft):

    draft_id = draft["id"]

    text = draft.get(
        "message_text", ""
    )

    photo = draft.get(
        "photo_file_id"
    )

    await message.answer(
        f"✅ Чернетку №{draft_id} створено.\n\n"
        "Повідомлення збережено в базі даних.\n"
        "Розсилку ще не відправлено."
    )

    if photo:

        await message.answer_photo(
            photo=photo,
            caption=text,
            parse_mode=None
        )

    else:

        await message.answer(
            text,
            parse_mode=None
        )

    await message.answer(
        "⚙️ НАЛАШТУВАННЯ РОЗСИЛКИ\n\n"
        f"Чернетка №{draft_id}\n\n"
        "👥 Аудиторія: тестова\n"
        "🔗 Кнопка каталогу: увімкнена\n\n"
        "Обери наступну дію:",
        reply_markup=draft_keyboard(
            draft_id
        )
    )


@router.callback_query(
    F.data == "ab:create"
)
async def create_broadcast(callback):

    if not await check_admin(callback):
        return

    pending_messages.pop(
        callback.from_user.id,
        None
    )

    await callback.answer()

    await callback.message.answer(
        "📝 СТВОРЕННЯ РОЗСИЛКИ\n\n"
        "Обери формат повідомлення:",
        reply_markup=format_keyboard()
    )


@router.callback_query(
    F.data.in_({
        "bb:format:text",
        "bb:format:photo"
    })
)
async def select_format(callback):

    if not await check_admin(callback):
        return

    await callback.answer()

    message_format = (
        callback.data.split(":")[-1]
    )

    user_id = callback.from_user.id

    pending_messages.pop(
        user_id,
        None
    )

    await callback.message.answer(
        "Створення нового повідомлення:",
        reply_markup=cancel_keyboard()
    )

    prompt = (
        PHOTO_PROMPT
        if message_format == "photo"
        else TEXT_PROMPT
    )

    sent = await callback.message.answer(
        prompt,
        reply_markup=ForceReply(
            selective=True
        )
    )

    pending_messages[user_id] = {
        "format": message_format,
        "prompt_id": sent.message_id,
        "chat_id": sent.chat.id,
        "saving": False
    }


def is_broadcast_reply(message):

    if (
        not message.from_user
        or message.chat.type != "private"
        or message.from_user.id not in ADMIN_IDS
        or not message.reply_to_message
    ):
        return False

    pending = pending_messages.get(
        message.from_user.id
    )

    if not pending:
        return False

    return (
        message.chat.id == pending["chat_id"]
        and message.reply_to_message.message_id
        == pending["prompt_id"]
    )


@router.message(is_broadcast_reply)
async def receive_broadcast(message: Message):

    if not is_broadcast_reply(message):
        return

    user_id = message.from_user.id

    pending = pending_messages[user_id]

    if pending["saving"]:

        await message.answer(
            "⏳ Чернетка вже зберігається."
        )

        return

    photo_file_id = None

    if pending["format"] == "photo":

        if not message.photo:

            await message.answer(
                "⚠️ Надішли фотографію "
                "у відповідь на початковий запит."
            )

            return

        if message.media_group_id:

            await message.answer(
                "⚠️ Надішли лише одну фотографію, "
                "не альбом."
            )

            return

        text = (
            message.caption or ""
        ).strip()

        photo_file_id = (
            message.photo[-1].file_id
        )

        max_length = 1000

    else:

        text = (
            message.text or ""
        ).strip()

        max_length = 4000

    if not text:

        await message.answer(
            "⚠️ Повідомлення не може бути порожнім."
        )

        return

    text_length = (
        len(text.encode("utf-16-le")) // 2
    )

    if text_length > max_length:

        await message.answer(
            f"⚠️ Максимум {max_length} символів."
        )

        return

    pending["saving"] = True

    try:

        draft = await create_draft(
            user_id,
            text,
            photo_file_id
        )

    except Exception:

        logging.exception(
            "Broadcast draft creation error"
        )

        pending["saving"] = False

        await message.answer(
            "⚠️ Не вдалося підтвердити "
            "збереження чернетки.\n\n"
            "Перевір розділ чернеток перед повтором."
        )

        return

    if pending_messages.get(user_id) is pending:

        pending_messages.pop(
            user_id,
            None
        )

    try:

        await show_draft(
            message,
            draft
        )

    except Exception:

        logging.exception(
            "Broadcast draft display error"
        )

        await message.answer(
            f"💾 Чернетку №{draft['id']} збережено."
        )


@router.callback_query(
    F.data == "bb:cancel"
)
async def cancel_creation(callback):

    if not await check_admin(callback):
        return

    pending = pending_messages.get(
        callback.from_user.id
    )

    if pending and pending["saving"]:

        await callback.answer(
            "⏳ Зачекай завершення збереження.",
            show_alert=True
        )

        return

    pending_messages.pop(
        callback.from_user.id,
        None
    )

    await callback.answer()

    kb = InlineKeyboardBuilder()

    kb.button(
        text="📢 До розсилок",
        callback_data="ap:broadcast"
    )

    kb.adjust(1)

    await callback.message.answer(
        "❌ Створення повідомлення скасовано.",
        reply_markup=kb.as_markup()
    )





@router.callback_query(
    F.data.startswith("bb:discard:")
)
async def discard_draft(callback):

    if not await check_admin(callback):
        return

    draft_id = int(
        callback.data.split(":")[-1]
    )

    try:

        url, headers = get_config()

        timeout = aiohttp.ClientTimeout(
            total=30
        )

        async with aiohttp.ClientSession(
            timeout=timeout,
            headers=headers
        ) as session:

            async with session.patch(
                url,
                params={
                    "id": f"eq.{draft_id}",
                    "admin_id": (
                        f"eq.{callback.from_user.id}"
                    ),
                    "status": "eq.draft"
                },
                json={
                    "status": "cancelled"
                }
            ) as response:

                response.raise_for_status()

                result = await response.json()

        if not result:

            await callback.answer(
                "⚠️ Чернетка недоступна "
                "або вже скасована.",
                show_alert=True
            )

            return

        await callback.answer(
            "✅ Чернетку скасовано."
        )

        kb = InlineKeyboardBuilder()

        kb.button(
            text="📢 До розсилок",
            callback_data="ap:broadcast"
        )

        kb.adjust(1)

        await callback.message.edit_text(
            f"❌ Чернетку №{draft_id} скасовано.\n\n"
            "Розсилку не буде відправлено.",
            reply_markup=kb.as_markup()
        )

    except Exception:

        logging.exception(
            "Broadcast cancellation error"
        )

        await callback.answer(
            "⚠️ Не вдалося скасувати чернетку.",
            show_alert=True
        )


