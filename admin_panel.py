
import os

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder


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
    if (
        not is_admin(callback.from_user.id)
        or not callback.message
        or callback.message.chat.type != "private"
    ):
        await callback.answer(
            "⛔ Доступ заборонено.",
            show_alert=True
        )
        return

    await callback.answer()

    await callback.message.edit_text(
        admin_text(),
        reply_markup=admin_menu()
    )


@router.callback_query(
    F.data.in_({
        "ap:stats",
        "ap:new",
        "ap:active",
        "ap:completed",
        "ap:cancelled",
        "ap:users",
        "ap:search",
        "ap:broadcast"
    })
)
async def admin_section(callback: CallbackQuery):
    if (
        not is_admin(callback.from_user.id)
        or not callback.message
        or callback.message.chat.type != "private"
    ):
        await callback.answer(
            "⛔ Доступ заборонено.",
            show_alert=True
        )
        return

    await callback.answer(
        "🚧 Розділ у розробці.",
        show_alert=True
    )
