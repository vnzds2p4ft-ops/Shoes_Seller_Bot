"""Temporary loyalty diagnostics with a restricted test credit."""
import os
from aiogram.types import Message
from loyalty import get_loyalty_account, get_bonus_history, credit_bonus, LoyaltyOutcomeUnknown, reconcile_loyalty

TEST_ADMINS = {5243326152, 7852256502}
EMPTY_HISTORY_USER_ID = 9000000948470001
CREDIT_TEST_USER_ID = 7852256502
CREDIT_TEST_KEY = "test_9485_python_credit_v1"


def allowed(message: Message) -> bool:
    admins = {int(x.strip()) for x in os.getenv('ADMIN_IDS', '').split(',')
              if x.strip().isdigit()}
    return bool(message.from_user and message.chat.type == 'private'
                and message.from_user.id in TEST_ADMINS & admins)


async def loyalty_test(message: Message):
    if not allowed(message):
        return
    args = (message.text or '').split()[1:]
    if args and args[0] == 'reconcile':
        if args != ['reconcile']:
            await message.answer('Команда не приймає параметрів.')
            return
        await reconciliation_test(message)
        return
    if args and args[0] == 'credit':
        if args != ['credit']:
            await message.answer('Команда не приймає параметрів.')
            return
        await credit_test(message)
        return
    if args and args[0] == 'history':
        await history_test(message, args[1:])
        return
    if args == ['history_empty']:
        await empty_history_test(message)
        return
    if args == ['missing']:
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


async def history_test(message: Message, args: list[str]):
    if not allowed(message):
        return
    if args and (len(args) != 1 or not args[0].isascii()
                 or not args[0].isdigit() or len(args[0]) > 4
                 or not 1 <= int(args[0]) <= 1000):
        await message.answer('Вкажіть сторінку від 1 до 1000.')
        return
    page = int(args[0]) if args else 1
    try:
        result = await get_bonus_history(message.from_user.id, limit=5,
                                         offset=(page - 1) * 5)
        items = result['items']
        lines = ['🧪 Діагностика історії бонусів', '',
                 f'Сторінка: {page}', f'Операцій: {len(items)}']
        if not items:
            lines.append('На цій сторінці немає операцій.')
        for item in items:
            lines.extend(['', f'Операція №{item["id"]}',
                          f'Тип: {item["operation_type"]}',
                          f'Сума: {item["amount"]:+.2f} грн',
                          f'Баланс після операції: {item["balance_after"]:.2f} грн',
                          f'Дата (UTC): {item["created_at"]}'])
        lines.extend(['', 'Попередня сторінка: ' + ('так' if result['has_previous'] else 'ні'),
                      'Наступна сторінка: ' + ('так' if result['has_next'] else 'ні'),
                      '✅ Історію отримано через Python.'])
        text = '\n'.join(lines)
    except Exception:
        text = '⚠️ Не вдалося отримати історію бонусів.'
    await message.answer(text, parse_mode=None)


async def empty_history_test(message: Message):
    if not allowed(message):
        return
    try:
        account = await get_loyalty_account(EMPTY_HISTORY_USER_ID)
        if account is None:
            await message.answer('⚠️ FAIL: тестовий бонусний рахунок відсутній.')
            return
        result = await get_bonus_history(EMPTY_HISTORY_USER_ID, limit=5, offset=0)
        if (result['items'] != [] or result['has_previous'] is not False
                or result['has_next'] is not False):
            text = '⚠️ FAIL: історія або ознаки сторінок не відповідають очікуванням.'
        else:
            text = (
                '🧪 Діагностика порожньої історії\n\n'
                'Сторінка: 1\n'
                'Операцій: 0\n'
                'Історія бонусних операцій відсутня.\n\n'
                'Попередня сторінка: ні\n'
                'Наступна сторінка: ні\n\n'
                '✅ PASS: порожню історію оброблено коректно.'
            )
    except Exception:
        text = '⚠️ FAIL: не вдалося перевірити порожню історію.'
    await message.answer(text, parse_mode=None)


async def credit_test(message: Message):
    if not allowed(message) or message.from_user.id != CREDIT_TEST_USER_ID:
        return
    try:
        result = await credit_bonus(
            user_id=CREDIT_TEST_USER_ID,
            amount='100.25',
            admin_id=CREDIT_TEST_USER_ID,
            idempotency_key=CREDIT_TEST_KEY,
            description='TEST: Python credit verification',
        )
        text = (
            '🧪 Діагностика нарахування бонусів\n\n'
            'Сума операції: 100.25 грн\n'
            f'Операція №{result["transaction_id"]}\n'
            f'Баланс: {result["balance"]:.2f} грн\n'
            'Повторний запит: ' + ('так' if result['duplicate'] else 'ні') + '\n\n'
            '✅ PASS: ' + ('операція вже виконана, повторного нарахування немає.'
                         if result['duplicate'] else 'бонуси нараховано через Python.')
        )
    except LoyaltyOutcomeUnknown:
        text = ('⚠️ Результат нарахування невідомий. '
                'Повторіть ту саму команду /loyaltytest credit.')
    except Exception:
        text = ('⚠️ Не вдалося підтвердити нарахування. '
                'Для перевірки повторіть лише ту саму команду.')
    await message.answer(text, parse_mode=None)


async def reconciliation_test(message: Message):
    if not allowed(message):
        return
    try:
        r = await reconcile_loyalty(message.from_user.id)
        text = (
            '🧪 Діагностика фінансової цілісності\n\n'
            f'Користувачів: {r["total_users"]}\n'
            f'Бонусних рахунків: {r["total_accounts"]}\n'
            f'Активних рахунків: {r["active_accounts"]}\n\n'
            '💰 Фінансові показники\n'
            f'Загальний баланс: {r["total_balance"]:.2f} грн\n'
            f'Зарезервовано: {r["total_reserved"]:.2f} грн\n'
            f'Доступно: {r["total_available"]:.2f} грн\n'
            f'Баланс журналу: {r["journal_balance"]:.2f} грн\n'
            f'Фінансових операцій: {r["journal_operations"]}\n'
            f'Сума активних резервів: {r["reservations_total"]:.2f} грн\n\n'
            '🛡 Перевірка цілісності\n'
            f'Розбіжності балансів: {r["balance_mismatches"]}\n'
            f'Розбіжності резервів: {r["reserve_mismatches"]}\n'
            f'Відсутні рахунки: {r["missing_accounts"]}\n'
            f'Некоректні операції: {r["invalid_journal_rows"]}\n'
            f'Некоректні резерви: {r["invalid_reservations"]}\n'
            f'Некоректні баланси: {r["invalid_balances"]}\n'
            f'Рахунки з розбіжностями: {r["inconsistent_accounts"]}\n'
            f'Час перевірки (UTC): {r["checked_at"]}\n\n'
            + ('✅ Фінансова цілісність підтверджена.'
               if r['is_consistent'] is True
               else '⚠️ Виявлено розбіжності. Потрібна перевірка в Supabase.')
        )
    except Exception:
        text = '⚠️ Не вдалося виконати фінансову звірку. Цілісність не підтверджено.'
    await message.answer(text, parse_mode=None)
