"""Private customer loyalty cabinet for SHOESSELLER."""
import logging

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Message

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
        "💎 БОНУСНИЙ КАБІНЕТ\n\n"
        "Твій стиль — твоя вигода\n\n"
        "Бонусний кабінет готується до запуску."
    )
