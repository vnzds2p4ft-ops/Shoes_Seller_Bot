
import aiohttp
import logging

from aiogram import Router, F
from aiogram.types import (
    Message,
    CallbackQuery,
    ForceReply
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from broadcast_builder import (
    get_config,
    ADMIN_IDS
)

from broadcast_audience import (
    check_admin,
    get_owned_draft
)

from broadcast_preview import send_preview


router = Router()

pending_edits = {}


def editor_keyboard(draft):

    draft_id = draft["id"]

    kb = InlineKeyboardBuilder()

    kb.button(
        text="📝 Змінити текст",
        callback_data=f"be:mode:{draft_id}:text"
    )

    kb.button(
        text="📸 Змінити фотографію",
        callback_data=f"be:mode:{draft_id}:photo"
    )

    kb.button(
        text="🖼 Змінити фото та текст",
        callback_data=f"be:mode:{draft_id}:both"
    )

    if draft.get("photo_file_id"):

        kb.button(
            text="🗑 Видалити фотографію",
            callback_data=f"be:remove:{draft_id}"
        )

    kb.button(
        text="⬅️ До передперегляду",
        callback_data=f"bp:open:{draft_id}"
    )

    kb.adjust(1)

    return kb.as_markup()


def cancel_keyboard(draft_id):

    kb = InlineKeyboardBuilder()

    kb.button(
        text="❌ Скасувати редагування",
        callback_data=f"be:cancel:{draft_id}"
    )

    kb.adjust(1)

    return kb.as_markup()


def preview_back_keyboard(draft_id):

    kb = InlineKeyboardBuilder()

    kb.button(
        text="👁 До передперегляду",
        callback_data=f"bp:open:{draft_id}"
    )

    kb.adjust(1)

    return kb.as_markup()


def text_length(text):

    return len(
        text.encode("utf-16-le")
    ) // 2


async def update_message(
    draft_id,
    admin_id,
    changes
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
            json=changes
        ) as response:

            response.raise_for_status()

            result = await response.json()

            return result[0] if result else None


@router.callback_query(
    F.data.startswith("bp:edit:")
)
async def open_editor(callback: CallbackQuery):

    if not await check_admin(callback):
        return

    user_id = callback.from_user.id

    pending = pending_edits.get(user_id)

    if pending and pending.get("saving"):

        await callback.answer(
            "⏳ Зачекай завершення збереження.",
            show_alert=True
        )

        return

    await callback.answer()

    try:

        draft_id = int(
            callback.data.split(":")[-1]
        )

        draft = await get_owned_draft(
            draft_id,
            user_id
        )

        if not draft:

            await callback.message.answer(
                "⚠️ Чернетка недоступна."
            )

            return

        pending_edits.pop(user_id, None)

        await callback.message.edit_text(
            "✏️ РЕДАГУВАННЯ РОЗСИЛКИ\n\n"
            f"Чернетка №{draft_id}\n\n"
            "Обери, що бажаєш змінити:",
            reply_markup=editor_keyboard(draft)
        )

    except Exception:

        logging.exception(
            "Broadcast editor error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося відкрити редагування."
        )


@router.callback_query(
    F.data.startswith("be:mode:")
)
async def select_edit_mode(callback: CallbackQuery):

    if not await check_admin(callback):
        return

    user_id = callback.from_user.id

    pending = pending_edits.get(user_id)

    if pending and pending.get("saving"):

        await callback.answer(
            "⏳ Зачекай завершення збереження.",
            show_alert=True
        )

        return

    await callback.answer()

    try:

        _, _, draft_id, mode = (
            callback.data.split(":")
        )

        draft_id = int(draft_id)

        if mode not in {
            "text", "photo", "both"
        }:

            return

        draft = await get_owned_draft(
            draft_id,
            user_id
        )

        if not draft:

            await callback.message.answer(
                "⚠️ Чернетка недоступна."
            )

            return

        pending_edits.pop(user_id, None)

        if mode == "text":

            limit = (
                1000
                if draft.get("photo_file_id")
                else 4000
            )

            prompt = (
                "📝 НОВИЙ ТЕКСТ РОЗСИЛКИ\n\n"
                "Надішли новий текст у відповідь "
                "на це повідомлення.\n\n"
                f"Максимум {limit} символів."
            )

        elif mode == "photo":

            if text_length(
                draft["message_text"]
            ) > 1000:

                await callback.message.answer(
                    "⚠️ Поточний текст занадто "
                    "довгий для фотографії.\n\n"
                    "Спочатку скороти текст або "
                    "обери зміну фото та тексту."
                )

                return

            prompt = (
                "📸 НОВА ФОТОГРАФІЯ\n\n"
                "Надішли одну фотографію "
                "у відповідь на це повідомлення.\n\n"
                "Поточний текст буде збережено."
            )

        else:

            prompt = (
                "🖼 НОВЕ ФОТО ТА ТЕКСТ\n\n"
                "Надішли одну фотографію "
                "з новим підписом у відповідь "
                "на це повідомлення.\n\n"
                "Максимум 1000 символів."
            )

        await callback.message.answer(
            f"✏️ Редагування чернетки №{draft_id}",
            reply_markup=cancel_keyboard(draft_id)
        )

        sent = await callback.message.answer(
            prompt,
            reply_markup=ForceReply(
                selective=True
            )
        )

        pending_edits[user_id] = {
            "draft_id": draft_id,
            "mode": mode,
            "prompt_id": sent.message_id,
            "chat_id": sent.chat.id,
            "saving": False
        }

    except Exception:

        logging.exception(
            "Broadcast edit mode error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося почати редагування."
        )


def is_edit_reply(message):

    if (
        not message.from_user
        or message.from_user.id not in ADMIN_IDS
        or message.chat.type != "private"
        or not message.reply_to_message
    ):

        return False

    pending = pending_edits.get(
        message.from_user.id
    )

    if not pending:

        return False

    return (
        message.chat.id == pending["chat_id"]
        and message.reply_to_message.message_id
        == pending["prompt_id"]
    )


@router.message(is_edit_reply)
async def receive_edit(message: Message):

    if not is_edit_reply(message):
        return

    user_id = message.from_user.id

    pending = pending_edits[user_id]

    if pending.get("saving"):

        await message.answer(
            "⏳ Зміни вже зберігаються."
        )

        return

    pending["saving"] = True

    draft_id = pending["draft_id"]

    mode = pending["mode"]

    try:

        draft = await get_owned_draft(
            draft_id,
            user_id
        )

        if not draft:

            pending_edits.pop(user_id, None)

            await message.answer(
                "⚠️ Чернетка недоступна."
            )

            return

        changes = {}

        if mode == "text":

            text = (
                message.text or ""
            ).strip()

            limit = (
                1000
                if draft.get("photo_file_id")
                else 4000
            )

            if not text:

                await message.answer(
                    "⚠️ Надішли текстове повідомлення."
                )

                return

            if text_length(text) > limit:

                await message.answer(
                    f"⚠️ Максимум {limit} символів."
                )

                return

            changes["message_text"] = text

        else:

            if (
                not message.photo
                or message.media_group_id
            ):

                await message.answer(
                    "⚠️ Надішли одну фотографію, "
                    "не альбом."
                )

                return

            changes["photo_file_id"] = (
                message.photo[-1].file_id
            )

            if mode == "both":

                text = (
                    message.caption or ""
                ).strip()

                if not text:

                    await message.answer(
                        "⚠️ Додай підпис до фотографії."
                    )

                    return

                if text_length(text) > 1000:

                    await message.answer(
                        "⚠️ Максимум 1000 символів."
                    )

                    return

                changes["message_text"] = text

            elif text_length(
                draft["message_text"]
            ) > 1000:

                await message.answer(
                    "⚠️ Поточний текст занадто "
                    "довгий для фотографії."
                )

                return

        updated = await update_message(
            draft_id,
            user_id,
            changes
        )

        if not updated:

            pending_edits.pop(user_id, None)

            await message.answer(
                "⚠️ Чернетка недоступна."
            )

            return

        pending_edits.pop(user_id, None)

        await message.answer(
            f"✅ Чернетку №{draft_id} оновлено.",
            reply_markup=preview_back_keyboard(
                draft_id
            )
        )

        try:

            await send_preview(
                message,
                updated
            )

        except Exception:

            logging.exception(
                "Updated preview error"
            )

    except Exception:

        logging.exception(
            "Broadcast update error"
        )

        await message.answer(
            "⚠️ Не вдалося підтвердити "
            "збереження змін."
        )

    finally:

        pending["saving"] = False


@router.callback_query(
    F.data.startswith("be:remove:")
)
async def remove_photo(callback: CallbackQuery):

    if not await check_admin(callback):
        return

    user_id = callback.from_user.id

    pending = pending_edits.get(user_id)

    if pending and pending.get("saving"):

        await callback.answer(
            "⏳ Зачекай завершення збереження.",
            show_alert=True
        )

        return

    await callback.answer()

    try:

        draft_id = int(
            callback.data.split(":")[-1]
        )

        draft = await update_message(
            draft_id,
            user_id,
            {
                "photo_file_id": None
            }
        )

        if not draft:

            await callback.message.answer(
                "⚠️ Чернетка недоступна."
            )

            return

        pending_edits.pop(user_id, None)

        await callback.message.answer(
            "✅ Фотографію видалено.\n\n"
            "Текст повідомлення збережено."
        )

        await send_preview(
            callback.message,
            draft
        )

    except Exception:

        logging.exception(
            "Broadcast photo removal error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося підтвердити "
            "видалення фотографії."
        )


@router.callback_query(
    F.data.startswith("be:cancel:")
)
async def cancel_edit(callback: CallbackQuery):

    if not await check_admin(callback):
        return

    user_id = callback.from_user.id

    draft_id = int(
        callback.data.split(":")[-1]
    )

    pending = pending_edits.get(user_id)

    if pending:

        if pending["draft_id"] != draft_id:

            await callback.answer(
                "⚠️ Ця кнопка вже неактуальна.",
                show_alert=True
            )

            return

        if pending.get("saving"):

            await callback.answer(
                "⏳ Зачекай завершення збереження.",
                show_alert=True
            )

            return

        pending_edits.pop(user_id, None)

    await callback.answer()

    await callback.message.edit_text(
        "❌ Редагування скасовано.\n\n"
        "Незбережені зміни відхилено.",
        reply_markup=preview_back_keyboard(
            draft_id
        )
    )
