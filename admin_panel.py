
import os
import logging

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery
from aiogram.exceptions import TelegramBadRequest
from aiogram.utils.keyboard import InlineKeyboardBuilder

from admin_stats import (
    get_statistics,
    statistics_text,
    PERIODS
)

from admin_finance import command as finance_command, report as finance_report, HELP as FINANCE_HELP

from admin_orders import router as admin_orders_router
from admin_users import router as admin_users_router
from admin_search import router as admin_search_router
from admin_broadcast import router as admin_broadcast_router


from admin_loyalty import router as loyalty_router

from admin_returns import router as returns_router

from admin_smart_store import router as smart_store_router

router = Router()
router.include_router(smart_store_router)
from admin_smart_marketing import router as marketing_router
router.include_router(marketing_router)
router.include_router(returns_router)
router.include_router(loyalty_router)
from admin_promocodes import router as promo_router
router.include_router(promo_router)

router.include_router(admin_orders_router)
router.include_router(admin_users_router)
router.include_router(admin_search_router)
router.include_router(admin_broadcast_router)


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
        ("💰 Фінанси", "ap:finance:all"),
        ("🛍 Вітрина", "ss:home"),
        ("📣 Smart Marketing", "sm:home"),
        ("🆕 Нові замовлення", "ap:new"),
        ("📦 Активні замовлення", "ap:active"),
        ("⚠️ Повернення", "rt:home"),
        ("✅ Виконані замовлення", "ap:completed"),
        ("❌ Скасовані замовлення", "ap:cancelled"),
        ("👥 Клієнти", "ap:users"),
        ("💎 Бонусна система", "al:audit"),
        ("🎟 Промокоди", "pc:home"),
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
        callback_data=f"ap:refresh:{period}"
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


async def safe_edit(message, text, keyboard):

    if message.photo:

        await message.answer(
            text,
            reply_markup=keyboard
        )

        try:
            await message.edit_reply_markup(
                reply_markup=None
            )

        except TelegramBadRequest as error:
            if "message is not modified" not in str(error).lower():
                logging.warning(
                    "Old admin keyboard removal failed"
                )

        return

    try:
        await message.edit_text(
            text,
            reply_markup=keyboard
        )

    except TelegramBadRequest as error:
        if "message is not modified" not in str(error).lower():
            raise


async def safe_answer(callback, text=None):
    try:
        await callback.answer(
            text=text
        )

    except TelegramBadRequest as error:
        if "query is too old" not in str(error).lower():
            raise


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

    args = (message.text or "").split(maxsplit=2)
    if len(args) > 1 and args[1].lower() in ("finance", "cost", "expense", "expenses", "voidexpense"):
        try:
            result = await finance_command(message, args[1].lower(), args[2] if len(args) > 2 else "")
            await message.answer(result, parse_mode=None)
        except ValueError as error:
            await message.answer(str(error), parse_mode=None)
        except Exception:
            logging.exception("Finance command failed")
            await message.answer("⚠️ Не вдалося обробити фінансову команду. Перевір журнал перед повтором.")
        return
    await message.answer(
        admin_text(),
        reply_markup=admin_menu()
    )


@router.callback_query(F.data == "ap:home")
async def admin_home(callback: CallbackQuery):
    if not await check_admin(callback):
        return

    await safe_answer(callback)

    await safe_edit(
        callback.message,
        admin_text(),
        admin_menu()
    )


@router.callback_query(F.data == "ap:stats")
@router.callback_query(
    F.data.startswith("ap:stats:")
)
@router.callback_query(
    F.data.startswith("ap:refresh:")
)
async def admin_statistics(
    callback: CallbackQuery
):
    if not await check_admin(callback):
        return

    parts = callback.data.split(":")

    period = (
        parts[2]
        if len(parts) == 3
        else "all"
    )

    if period not in PERIODS:
        period = "all"

    refreshing = callback.data.startswith(
        "ap:refresh:"
    )

    try:
        stats = await get_statistics(period)

        text = statistics_text(stats)

        keyboard = stats_keyboard(period)

        await safe_edit(
            callback.message,
            text,
            keyboard
        )

        if refreshing:
            await safe_answer(
                callback,
                "✅ Статистику оновлено"
            )
        else:
            await safe_answer(callback)

    except Exception:
        logging.exception(
            "Admin statistics error"
        )

        await safe_answer(
            callback,
            "⚠️ Помилка завантаження"
        )

        await callback.message.answer(
            "⚠️ Не вдалося завантажити "
            "статистику.\n\n"
            "Спробуй трохи пізніше.",
            reply_markup=stats_keyboard(period)
        )




def finance_keyboard(period):
    kb = InlineKeyboardBuilder()
    for key, title in PERIODS.items():
        kb.button(text=("✓ " if key == period else "") + title, callback_data=f"ap:finance:{key}")
    kb.button(text="📝 Як внести дані", callback_data="ap:financehelp")
    kb.button(text="⬅️ Адмін-панель", callback_data="ap:home")
    kb.adjust(2, 2, 1, 1, 1)
    return kb.as_markup()


@router.callback_query(F.data.startswith("ap:finance:"))
async def finance_screen(callback: CallbackQuery):
    if not await check_admin(callback):
        return
    await safe_answer(callback)
    period = callback.data.split(":")[-1]
    if period not in PERIODS:
        period = "all"
    try:
        report = await finance_report(period)
        await safe_edit(callback.message, report, finance_keyboard(period))
    except Exception:
        logging.exception("Finance report failed")
        await callback.message.answer("⚠️ Фінансові дані тимчасово недоступні.", reply_markup=finance_keyboard(period))


@router.callback_query(F.data == "ap:financehelp")
async def finance_help(callback: CallbackQuery):
    if not await check_admin(callback):
        return
    await safe_answer(callback)
    await callback.message.answer(FINANCE_HELP, parse_mode=None, reply_markup=finance_keyboard("all"))
