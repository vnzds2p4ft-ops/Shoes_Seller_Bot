"""Private customer loyalty cabinet for SHOESSELLER."""
import logging
import os
from urllib.parse import urlencode
from datetime import datetime
from zoneinfo import ZoneInfo
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramBadRequest
from decimal import Decimal

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton

from loyalty import (
    ensure_loyalty_account,
    get_loyalty_account,
    get_loyalty_statistics,
    get_personal_discount,
    get_bonus_history,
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
    live = os.getenv("LOYALTY_PUBLIC_ENABLED", "0") == "1" or str(account["user_id"]) in {x.strip() for x in os.getenv("ADMIN_IDS", "").split(",")}
    discount_text = (f"{discount}%" + ("" if live else " (незабаром)")) if discount else "відсутня"
    cashback_text = ("за покупки" if live else "незабаром") if data["cashback_rate"] else "не нараховується за персональної знижки"
    return (
        "💎 БОНУСНИЙ КАБІНЕТ\n\n"
        "Твій стиль — твоя вигода\n\n"
        "━━━━━━━━━━━━━━━\n\n"
        f"💰 Загальний баланс: {format_money(account['balance'])}\n"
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


PAGE_SIZE = 5
FILTERS = {'all': 'Усі', 'plus': 'Нарахування', 'minus': 'Списання'}
OPERATIONS = {
    'cashback': 'Кешбек', 'referral_inviter': 'Бонус за запрошення',
    'referral_invited': 'Бонус за реєстрацію за запрошенням',
    'refund': 'Повернення бонусів', 'admin_credit': 'Бонус від магазину',
    'redemption': 'Використання бонусів', 'admin_debit': 'Коригування бонусів',
    'cashback_reversal': 'Скасування кешбеку', 'referral_reversal': 'Скасування бонусу за запрошення',
}


def button(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def footer():
    return [[button("💬 Зв'язатися з менеджером", 'contact')],
            [button('⬅️ Головне меню', 'catalog_home')]]


def cabinet_keyboard():
    return keyboard([[button('📋 Історія бонусів', 'lc:history')],
                     [button('👥 Запросити друга', 'lc:invite')],
                     [button('ℹ️ Правила програми', 'lc:rules')],
                     [button('🔄 Оновити інформацію', 'lc:open')],
                     footer()[0], [button('👟 Перейти до каталогу', 'catalog')], footer()[1]])


def back_keyboard(retry=None):
    rows = [[button('🔄 Спробувати ще раз', retry)]] if retry else []
    return keyboard(rows + [[button('⬅️ Бонусний кабінет', 'lc:open')]] + footer())


async def private(callback):
    m = callback.message
    if not isinstance(m, Message) or m.chat.type != ChatType.PRIVATE or m.chat.id != callback.from_user.id:
        await callback.answer('Бонусний кабінет доступний лише в особистому чаті.', show_alert=True)
        return False
    return True


async def display(message, text, markup):
    if message.text is not None:
        try:
            await message.edit_text(text, reply_markup=markup, parse_mode=None)
            return
        except TelegramBadRequest as exc:
            if 'message is not modified' in str(exc).lower():
                return
    await message.answer(text, reply_markup=markup, parse_mode=None)


async def failure(callback, retry, exc):
    logger.warning('Loyalty cabinet error: %s', type(exc).__name__)
    await display(callback.message, '⚠️ Не вдалося завантажити інформацію. Спробуй ще раз.', back_keyboard(retry))


async def inactive(callback):
    await display(callback.message, 'Твій бонусний рахунок неактивний. Звернись до менеджера.', back_keyboard())


@router.callback_query(F.data == 'lc:open')
async def open_cabinet(callback: CallbackQuery, state: FSMContext):
    if not await private(callback):
        return
    if await state.get_state() is not None:
        await callback.answer('Спочатку заверши або скасуй поточну дію.', show_alert=True)
        return
    await callback.answer()
    try:
        data = await load_cabinet(callback.from_user.id)
        if not data['account']['is_active']:
            await inactive(callback)
            return
        await display(callback.message, cabinet_text(data), cabinet_keyboard())
    except Exception as exc:
        await failure(callback, 'lc:open', exc)


def history_text(result, category, page):
    lines = ['📋 ІСТОРІЯ БОНУСІВ', FILTERS[category], '']
    for item in result['items']:
        name = OPERATIONS[item['operation_type']]
        if item.get('order_id') is not None:
            name += f" · замовлення №{item['order_id']}"
        amount = item['amount']
        stamp = datetime.fromisoformat(item['created_at'].replace('Z', '+00:00')).astimezone(ZoneInfo('Europe/Kyiv'))
        lines.extend([name, ('+' if amount > 0 else '−') + format_money(abs(amount)), stamp.strftime('%d.%m.%Y %H:%M'), ''])
    if not result['items']:
        lines.append('За цим фільтром поки немає операцій.')
    lines.append(f'Сторінка {page + 1}')
    return '\n'.join(lines)


def history_keyboard(result, category, page):
    rows = [[button(('✓ ' if k == category else '') + v, f'lc:h:{k}:0')] for k,v in FILTERS.items()]
    nav = []
    if page > 0:
        nav.append(button('⬅️ Назад', f'lc:h:{category}:{page-1}'))
    if result['has_next']:
        nav.append(button('Далі ➡️', f'lc:h:{category}:{page+1}'))
    if nav:
        rows.append(nav)
    return keyboard(rows + [[button('⬅️ Бонусний кабінет', 'lc:open')]] + footer())


@router.callback_query((F.data == 'lc:history') | F.data.startswith('lc:h:'))
async def history(callback: CallbackQuery, state: FSMContext):
    if not await private(callback):
        return
    if await state.get_state() is not None:
        await callback.answer('Спочатку заверши або скасуй поточну дію.', show_alert=True)
        return
    category, page = 'all', 0
    if callback.data != 'lc:history':
        parts = callback.data.split(':')
        if len(parts) != 4 or parts[2] not in FILTERS or not parts[3].isascii() or not parts[3].isdigit() or len(parts[3]) > 6:
            await callback.answer('Некоректна сторінка.', show_alert=True)
            return
        category, page = parts[2], int(parts[3])
    await callback.answer()
    try:
        uid = callback.from_user.id
        account = await get_loyalty_account(uid)
        if account is None:
            await ensure_loyalty_account(uid)
            account = await get_loyalty_account(uid)
        if account is None:
            raise RuntimeError('Account unavailable')
        if not account['is_active']:
            await inactive(callback)
            return
        result = await get_bonus_history(uid, PAGE_SIZE, page * PAGE_SIZE, category=category)
        if page and not result['items']:
            page = 0
            result = await get_bonus_history(uid, PAGE_SIZE, 0, category=category)
        await display(callback.message, history_text(result, category, page), history_keyboard(result, category, page))
    except Exception as exc:
        await failure(callback, f'lc:h:{category}:{page}', exc)


RULES = ('ℹ️ ПРАВИЛА БОНУСНОЇ ПРОГРАМИ\n\n'
         'Умови програми.\n\n'
         '💰 Кешбек: 2% від фактично сплаченої вартості товару без доставки після завершення замовлення. Кешбек обмежено залишком ліміту 500 грн після знижок.\n\n'
         '💳 1 бонус = 1 грн. Бонуси без строку дії. Мінімальної суми використання немає. Загальна знижка — до 500 грн за замовлення.\n\n'
         '🔒 Бонуси резервуються під час оформлення, списуються після завершення та розблоковуються при скасуванні замовлення.\n\n'
         '🏷 За персональної знижки кешбек не нараховується. Накопичені бонуси можна використати в межах загального ліміту.\n\n'
         '👥 За першого завершеного замовлення нового запрошеного друга — по 50 бонусів кожному. Самозапрошення не допускається.\n\n'
         'Бонуси не можна обміняти на гроші або передати іншому покупцю.')


@router.callback_query(F.data.in_({'lc:rules', 'lc:invite', 'lc:catalog', 'lc:home'}))
async def information(callback: CallbackQuery, state: FSMContext):
    if not await private(callback):
        return
    if await state.get_state() is not None:
        await callback.answer('Спочатку заверши або скасуй поточну дію.', show_alert=True)
        return
    await callback.answer()
    if callback.data == 'lc:rules':
        text = RULES
    elif callback.data == 'lc:invite':
        if os.getenv('REFERRAL_PUBLIC_ENABLED') != '1':
            text = '👥 ЗАПРОСИ ДРУГА\n\nРеферальна програма — незабаром.'
        else:
            try:
                data = await load_cabinet(callback.from_user.id)
                if not data['account']['is_active']:
                    await inactive(callback)
                    return
                stats = data['statistics']
                me = await callback.bot.get_me()
                link = f'https://t.me/{me.username}?start=ref_{callback.from_user.id}'
                share = 'https://t.me/share/url?' + urlencode({'url': link, 'text': 'Приєднуйся до SHOESSELLER! Отримай 50 бонусів після першого виконаного замовлення.'})
                text = ('👥 ЗАПРОСИ ДРУГА\n\nТобі — 50 грн, другу — 50 грн після його першого виконаного замовлення.\n\n'
                        f"Запрошено друзів: {stats['invited_friends']}\nУспішних запрошень: {stats['successful_referrals']}\n"
                        f"Винагороди за запрошення: {format_money(Decimal(50)*stats['successful_referrals'])}\n\n🔗 Твоє посилання:\n{link}")
                await display(callback.message, text, keyboard([[InlineKeyboardButton(text='📤 Поділитися посиланням', url=share)], [button('🔄 Оновити статистику', 'lc:invite')], [button('ℹ️ Умови програми', 'lc:rules')], [button('⬅️ Бонусний кабінет', 'lc:open')]] + footer()))
                return
            except Exception as exc:
                await failure(callback, 'lc:invite', exc)
                return
    else:
        text = 'Обери потрібний розділ:'
    await display(callback.message, text, keyboard([[button('⬅️ Бонусний кабінет', 'lc:open')], [button('👟 Перейти до каталогу', 'catalog')]] + footer()))
