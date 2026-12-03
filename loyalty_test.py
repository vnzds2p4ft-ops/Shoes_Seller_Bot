"""Temporary read-only loyalty diagnostics."""
import os
from aiogram.types import Message
from loyalty import get_loyalty_account

TEST_ADMINS = {5243326152, 7852256502}


def allowed(message: Message) -> bool:
    admins = {int(x.strip()) for x in os.getenv('ADMIN_IDS', '').split(',')
              if x.strip().isdigit()}
    return bool(message.from_user and message.chat.type == 'private'
                and message.from_user.id in TEST_ADMINS & admins)


async def loyalty_test(message: Message):
    if not allowed(message):
        return
    if (message.text or '').split()[1:] == ['missing']:
        try:
            missing = await get_loyalty_account(-948380001)
            text = ('✅ PASS: бонусний рахунок відсутній.' if missing is None
                    else '⚠️ FAIL: тестовий рахунок існує.')
        except Exception:
            text = '⚠️ FAIL: не вдалося перевірити відсутність рахунку.'
        await message.answer(text)
        return
    try:
        account = await get_loyalty_account(message.from_user.id)
        if account is None:
            await message.answer('🧪 Діагностика: бонусний рахунок відсутній.')
            return
        status = 'Активний' if account['is_active'] else 'Неактивний'
        text = (
            '🧪 Діагностика бонусного рахунку\n\n'
            f'Статус: {status}\n'
            f'Баланс: {account["balance"]:.2f} грн\n'
            f'Резерв: {account["reserved_balance"]:.2f} грн\n'
            f'Доступно: {account["available_balance"]:.2f} грн\n\n'
            '✅ Дані отримано через Python.'
        )
    except Exception:
        text = '⚠️ Не вдалося отримати бонусний рахунок. Баланс не підтверджено.'
    await message.answer(text)
