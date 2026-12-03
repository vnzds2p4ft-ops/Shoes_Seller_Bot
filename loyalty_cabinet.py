"""Private customer loyalty cabinet for SHOESSELLER."""
import logging
from decimal import Decimal

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton

from loyalty import (
    ensure_loyalty_account,
    get_loyalty_account,
    get_loyalty_statistics,
    get_personal_discount,
)

router = Router(name="loyalty_cabinet")
logger = logging.getLogger(__name__)


async def load_cabinet(user_id: int) -> dict:
    """Read customer data; repair a missing account without overwriting it."""
    account = await get_loyalty_account(user_id)
    if account is None:
        await ensure_loyalty_account(user_id)
        account = await get_loyalty_account(user_id)
    if account is None:
        raise RuntimeError("Loyalty account unavailable")
    if not account["is_active"]:
        return {"account": account}
    discount = await get_personal_discount(user_id)
    statistics = await get_loyalty_statistics(user_id)
    return {
        "account": account,
        "discount": discount,
        "cashback_rate": 0 if discount else 2,
        "statistics": statistics,
    }


def format_money(value: Decimal) -> str:
    """Format validated monetary values without float conversion."""
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " ₴"


def cabinet_text(data: dict) -> str:
    account = data["account"]
    statistics = data["statistics"]
    discount = data["discount"]
    discount_text = f"{discount}% (незабаром)" if discount else "відсутня"
    cashback_text = "2% (незабаром)" if data["cashback_rate"] else "0%"
    return (
        "💎 БОНУСНИЙ КАБІНЕТ\n\n"
        "Твій стиль — твоя вигода\n\n"
        "━━━━━━━━━━━━━━━\n\n"
        f"💳 Доступні бонуси: {format_money(account['available_balance'])}\n"
        f"🔒 Зарезервовано: {format_money(account['reserved_balance'])}\n\n"
        f"💰 Кешбек: {cashback_text}\n"
        f"🏷 Персональна знижка: {discount_text}\n\n"
        "━━━━━━━━━━━━━━━\n\n"
        "📊 Твоя статистика\n\n"
        f"📥 Нараховано: {format_money(statistics['total_earned'])}\n"
        f"📤 Використано: {format_money(statistics['total_spent'])}\n"
        f"👥 Запрошено друзів: {statistics['invited_friends']}\n"
        f"🤝 Успішних запрошень: {statistics['successful_referrals']}"
    )


CABINET_BUTTONS = (
    ("📋 Історія бонусів", "lc:history"),
    ("👥 Запросити друга", "lc:invite"),
    ("ℹ️ Правила програми", "lc:rules"),
    ("👟 Перейти до каталогу", "lc:catalog"),
    ("⬅️ Головне меню", "lc:home"),
)


def cabinet_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=data)]
        for text, data in CABINET_BUTTONS
    ])


@router.callback_query(F.data.in_({data for _, data in CABINET_BUTTONS}))
async def pending_navigation(callback: CallbackQuery) -> None:
    message = callback.message
    if (
        not isinstance(message, Message)
        or message.chat.type != ChatType.PRIVATE
        or message.chat.id != callback.from_user.id
    ):
        await callback.answer(
            "Бонусний кабінет доступний лише в особистому чаті.",
            show_alert=True,
        )
        return
    await callback.answer("Незабаром цей розділ буде доступний.", show_alert=True)


@router.callback_query(F.data == "lc:open")
async def open_cabinet(callback: CallbackQuery) -> None:
    message = callback.message
    if (
        not isinstance(message, Message)
        or message.chat.type != ChatType.PRIVATE
        or message.chat.id != callback.from_user.id
    ):
        await callback.answer(
            "Бонусний кабінет доступний лише в особистому чаті.",
            show_alert=True,
        )
        return
    await callback.answer()
    try:
        data = await load_cabinet(callback.from_user.id)
    except Exception as exc:
        logger.warning("Cabinet load failed: %s", type(exc).__name__)
        await message.answer(
            "Не вдалося завантажити бонусний кабінет. "
            "Спробуй ще раз пізніше."
        )
        return
    if not data["account"]["is_active"]:
        await message.answer(
            "Твій бонусний рахунок неактивний. "
            "Звернись до менеджера."
        )
        return
    await message.answer(
        cabinet_text(data), parse_mode=None, reply_markup=cabinet_keyboard()
    )
