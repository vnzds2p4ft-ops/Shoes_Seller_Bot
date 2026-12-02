
import os
import logging

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder

from admin_stats import (
    get_statistics,
    statistics_text,
    PERIODS
)


router = Router()

ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv(
        "ADMIN_IDS", ""
    ).split(",")
    if value.strip().isdigit()
}


def is_admin(user_id):
    return user_id in ADMIN_IDS


def admin_menu():
    kb = InlineKeyboardBuilder()

    buttons = [
        ("📊 Статистика", "ap:stats"),
        ("🆕 Нові замовлення", "ap:new"),
        ("📦 Активні замовлення", "ap:active"),
        ("✅ Виконані замовлення", "ap:completed"),
        ("❌ Скасовані замовлення", "ap:cancelled"),
        ("👥 Клієнти", "ap:users"),
        ("🔍 Пошук замовлення", "ap:search"),
        ("📢 Розсилка", "ap:broadcast")
    ]

    for title, action in buttons:
        kb.button(
            text=title,
            callback_data=action
        )

    kb.button(
        text="🏠 Головне меню",
        callback_data="catalog_home"
    )

    kb.adjust(1)

    return kb.as_markup()


def admin_text():
    return (
        "⚙️ SHOESSELLER ADMIN\n\n"
        "Панель керування магазином.\n\n"
        "Обери необхідний розділ:"
    )


def stats_keyboard(period="all"):
    kb = InlineKeyboardBuilder()

    buttons = [
        ("Сьогодні", "today"),
        ("Вчора", "yesterday"),
        ("7 днів", "week"),
        ("30 днів", "month"),
        ("📅 За весь час", "all")
    ]

    for title, value in buttons:
        if value == period:
            title = f"✓ {title}"

        kb.button(
            text=title,
            callback_data=f"ap:stats:{value}"
        )

    kb.button(
        text="🔄 Оновити статистику",
        callback_data=f"ap:stats:{period}"
    )

    kb.button(
        text="⬅️ Адмін-панель",
        callback_data="ap:home"
    )

    kb.adjust(2, 2, 1, 1, 1)

    return kb.as_markup()


async def check_admin(callback):
    if (
        not is_admin(callback.from_user.id)
        or not callback.message
        or callback.message.chat.type != "private"
    ):
        await callback.answer(
            "⛔ Доступ заборонено.",
            show_alert=True
        )

        return False

    return True


@router.message(Command("admin"))
async def open_admin(message: Message):
    if message.chat.type != "private":
        return

    if not message.from_user:
        return

    if not is_admin(message.from_user.id):
        await message.answer(
            "⛔ Доступ заборонено."
        )
        return

    await message.answer(
        admin_text(),
        reply_markup=admin_menu()
    )


@router.callback_query(F.data == "ap:home")
async def admin_home(callback: CallbackQuery):
    if not await check_admin(callback):
        return

    await callback.answer()

    text = admin_text()
    keyboard = admin_menu()

    if (
        callback.message.text == text
        and callback.message.reply_markup == keyboard
    ):
        return

    await callback.message.edit_text(
        text,
        reply_markup=keyboard
    )


@router.callback_query(F.data == "ap:stats")
@router.callback_query(
    F.data.startswith("ap:stats:")
)
async def admin_statistics(
    callback: CallbackQuery
):
    if not await check_admin(callback):
        return

    await callback.answer()

    parts = callback.data.split(":")

    period = (
        parts[2]
        if len(parts) == 3
        else "all"
    )

    if period not in PERIODS:
        period = "all"

    try:
        stats = await get_statistics(period)

        text = statistics_text(stats)

        keyboard = stats_keyboard(period)

        if (
            callback.message.text == text
            and callback.message.reply_markup == keyboard
        ):
            return

        await callback.message.edit_text(
            text,
            reply_markup=keyboard
        )

    except Exception:
        logging.exception(
            "Admin statistics error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося завантажити "
            "статистику.\n\n"
            "Спробуй трохи пізніше.",
            reply_markup=stats_keyboard(period)
        )


@router.callback_query(
    F.data.in_({
        "ap:new",
        "ap:active",
        "ap:completed",
        "ap:cancelled",
        "ap:users",
        "ap:search",
        "ap:broadcast"
    })
)
async def admin_section(
    callback: CallbackQuery
):
    if not await check_admin(callback):
        return

    await callback.answer(
        "🚧 Розділ у розробці.",
        show_alert=True
    )
