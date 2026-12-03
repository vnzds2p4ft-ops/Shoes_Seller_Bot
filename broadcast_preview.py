
import aiohttp
import logging

from aiogram import Router, F
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from broadcast_builder import get_config

from broadcast_confirmation import create_confirmation

from broadcast_audience import (
    AUDIENCES,
    check_admin,
    get_owned_draft,
    get_recipients
)


router = Router()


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


def preview_keyboard(draft):

    draft_id = draft["id"]

    kb = InlineKeyboardBuilder()

    kb.button(
        text="🚀 Перейти до підтвердження",
        callback_data=f"bp:confirm:{draft_id}"
    )

    kb.button(
        text="✏️ Змінити повідомлення",
        callback_data=f"bp:edit:{draft_id}"
    )

    kb.button(
        text="👥 Змінити аудиторію",
        callback_data=f"bb:audience:{draft_id}"
    )

    catalog_text = (
        "🔗 Вимкнути кнопку каталогу"
        if draft.get("include_catalog_button")
        else "🔗 Увімкнути кнопку каталогу"
    )

    kb.button(
        text=catalog_text,
        callback_data=f"bp:toggle:{draft_id}"
    )

    kb.button(
        text="🔄 Оновити передперегляд",
        callback_data=f"bp:open:{draft_id}"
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


def preview_text(draft, count):

    audience = draft.get(
        "audience", "test"
    )

    audience_title = AUDIENCES.get(
        audience, audience
    )

    catalog_status = (
        "увімкнена"
        if draft.get("include_catalog_button")
        else "вимкнена"
    )

    message_format = (
        "📸 Фото з текстом"
        if draft.get("photo_file_id")
        else "📝 Текстове повідомлення"
    )

    return (
        "👁 ПЕРЕДПЕРЕГЛЯД РОЗСИЛКИ\n\n"
        f"Чернетка №{draft['id']}\n\n"
        f"📋 Формат: {message_format}\n"
        f"👥 Аудиторія: {audience_title}\n"
        f"📨 Отримувачів: {count}\n"
        f"🔗 Кнопка каталогу: {catalog_status}\n"
        "🔕 Кнопка відписки: увімкнена\n\n"
        "Розсилку ще не відправлено.\n\n"
        "Обери наступну дію:"
    )


async def remove_keyboard(message):

    try:

        await message.edit_reply_markup(
            reply_markup=None
        )

    except TelegramBadRequest:

        pass


async def send_preview(message, draft):

    recipients = await get_recipients(
        draft.get("audience", "test")
    )

    count = len(recipients)

    await message.answer(
        "👁 Нижче показано, як виглядатиме "
        "повідомлення для отримувача."
    )

    text = draft["message_text"]

    photo = draft.get("photo_file_id")

    keyboard = recipient_keyboard(draft)

    if photo:

        await message.answer_photo(
            photo=photo,
            caption=text,
            reply_markup=keyboard,
            parse_mode=None
        )

    else:

        await message.answer(
            text,
            reply_markup=keyboard,
            parse_mode=None
        )

    await message.answer(
        preview_text(draft, count),
        reply_markup=preview_keyboard(draft),
        parse_mode=None
    )

    await remove_keyboard(message)


async def update_catalog_button(
    draft_id,
    admin_id,
    enabled
):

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
                "admin_id": f"eq.{admin_id}",
                "status": "eq.draft"
            },
            json={
                "include_catalog_button": enabled
            }
        ) as response:

            response.raise_for_status()

            result = await response.json()

            return result[0] if result else None


@router.callback_query(
    F.data.startswith("bp:open:")
)
async def open_preview(callback: CallbackQuery):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        draft_id = int(
            callback.data.split(":")[-1]
        )

        draft = await get_owned_draft(
            draft_id,
            callback.from_user.id
        )

        if not draft:

            await callback.message.answer(
                "⚠️ Чернетка недоступна."
            )

            return

        await send_preview(
            callback.message,
            draft
        )

    except Exception:

        logging.exception(
            "Broadcast preview error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося відкрити передперегляд."
        )


@router.callback_query(
    F.data.startswith("bp:toggle:")
)
async def toggle_catalog(callback: CallbackQuery):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        draft_id = int(
            callback.data.split(":")[-1]
        )

        draft = await get_owned_draft(
            draft_id,
            callback.from_user.id
        )

        if not draft:

            await callback.message.answer(
                "⚠️ Чернетка недоступна."
            )

            return

        enabled = not draft.get(
            "include_catalog_button", True
        )

        updated = await update_catalog_button(
            draft_id,
            callback.from_user.id,
            enabled
        )

        if not updated:

            await callback.message.answer(
                "⚠️ Чернетка недоступна."
            )

            return

        await send_preview(
            callback.message,
            updated
        )

    except Exception:

        logging.exception(
            "Broadcast catalog toggle error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося підтвердити "
            "зміну налаштувань."
        )


def confirmation_keyboard(draft_id, token):

    kb = InlineKeyboardBuilder()

    kb.button(
        text="🚀 Надіслати розсилку",
        callback_data=f"bs:send:{draft_id}:{token}"
    )

    kb.button(
        text="⬅️ До передперегляду",
        callback_data=f"bp:open:{draft_id}"
    )

    kb.button(
        text="❌ Скасувати розсилку",
        callback_data=f"bb:discard:{draft_id}"
    )

    kb.adjust(1)

    return kb.as_markup()


@router.callback_query(
    F.data.startswith("bp:confirm:")
)
async def confirm_broadcast(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    await callback.answer()

    try:

        draft_id = int(
            callback.data.split(":")[-1]
        )

        confirmation = await create_confirmation(
            draft_id,
            callback.from_user.id
        )

        draft = confirmation["draft"]

        count = confirmation["count"]

        token = confirmation["token"]

        catalog = (
            "Так"
            if draft.get("include_catalog_button")
            else "Ні"
        )

        audience = draft.get("audience", "test")
        audience_title = AUDIENCES.get(audience, audience)
        scope = (
            "🧪 Звичайна тестова розсилка."
            if audience == "test"
            else "🧪 Клієнтський тест."
        )

        text = (
            "⚠️ ПІДТВЕРДЖЕННЯ РОЗСИЛКИ\n\n"
            f"Розсилка №{draft_id}\n\n"
            f"👥 Аудиторія: {audience_title}\n"
            f"👥 Отримувачів: {count}\n"
            f"👟 Кнопка каталогу: {catalog}\n"
            "🔕 Кнопка відписки: Так\n\n"
            f"{scope}\n"
            "Повідомлення буде надіслано лише "
            "дозволеним тестовим адміністраторам.\n"
            "Масові клієнтські розсилки недоступні.\n\n"
            "⏳ Підтвердження дійсне 10 хвилин.\n\n"
            "Підтверджуєш відправлення?"
        )

        # Show the exact snapshot bound to the confirmation token.
        await remove_keyboard(callback.message)

        await callback.message.answer(
            "👁 АКТУАЛЬНЕ ПОВІДОМЛЕННЯ РОЗСИЛКИ\n\n"
            "Перевір текст і фото нижче перед відправленням."
        )

        if draft.get("photo_file_id"):
            await callback.message.answer_photo(
                photo=draft["photo_file_id"],
                caption=draft["message_text"],
                parse_mode=None
            )
        else:
            await callback.message.answer(
                draft["message_text"],
                parse_mode=None
            )

        await callback.message.answer(
            text,
            reply_markup=confirmation_keyboard(
                draft_id,
                token
            ),
            parse_mode=None
        )

    except ValueError as error:

        await callback.message.answer(
            f"⚠️ {error}",
            parse_mode=None
        )

    except Exception:

        logging.exception(
            "Broadcast confirmation error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося підтвердити "
            "розсилку. Спробуй ще раз."
        )


@router.callback_query(
    F.data.startswith("bp:send:")
)
async def send_placeholder(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    await callback.answer(
        "⚠️ Це підтвердження застаріло. "
        "Відкрий чернетку та підтвердь "
        "розсилку повторно.",
        show_alert=True
    )
