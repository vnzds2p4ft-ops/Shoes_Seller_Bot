import asyncio
import logging
import re
import secrets
from decimal import Decimal
from aiogram import Router, F
from aiogram.utils.keyboard import InlineKeyboardBuilder
from loyalty import (_require_admin, get_loyalty_account, get_bonus_history,
                     credit_bonus, reconcile_loyalty, get_personal_discount, set_personal_discount)

router = Router()
# Drafts are deliberately volatile; never reconstruct a lost financial request.
drafts = {}
locks = {}
discount_drafts = {}


def keyboard(*buttons):
    kb = InlineKeyboardBuilder()
    for title, action in buttons:
        kb.button(text=title, callback_data=action)
    kb.adjust(1)
    return kb.as_markup()


def authorized(event):
    try:
        _require_admin(event.from_user.id)
        msg = getattr(event, 'message', event)
        return msg.chat.type == 'private' and msg.chat.id == event.from_user.id
    except (PermissionError, AttributeError):
        return False


async def send(msg, text, *buttons):
    return await msg.answer(text, reply_markup=keyboard(*buttons), parse_mode=None)


@router.callback_query(F.data.startswith('al:'))
async def loyalty_action(cb):
    if not authorized(cb):
        await cb.answer('⛔ Доступ заборонено.', show_alert=True)
        return
    await cb.answer()
    admin = cb.from_user.id
    msg = cb.message
    async with locks.setdefault(admin, asyncio.Lock()):
        try:
            parts = cb.data.split(':')
            action = parts[1]
            if action == 'discount_confirm':
                d = discount_drafts.pop(admin, None) if discount_drafts.get(admin, {}).get('token') == parts[2] else None
                if not d:
                    await msg.answer('Запит застарів. Відкрий знижку повторно.')
                    return
                uid, percent = d['uid'], d['percent']
                if await get_personal_discount(uid) != d['old']:
                    await send(msg, 'Знижку вже змінено. Перевір актуальний стан.', ('⬅️ Знижка', f'al:discount:{uid}'))
                    return
                await set_personal_discount(uid, percent, admin)
                notice = ''
                if percent != d['old']:
                    try:
                        text = (f'🏷 Твоя персональна знижка — {percent}%! Кешбек не нараховується, накопичені бонуси доступні. Загальна знижка до 500 грн.' if percent else '🏷 Персональну знижку скасовано. Кешбек знову доступний за умовами бонусної програми.')
                        await cb.bot.send_message(uid, text, parse_mode=None)
                    except Exception:
                        notice = '\n⚠️ Сповіщення не доставлено.'
                await send(msg, '✅ Знижку оновлено: '+(f'{percent}%' if percent else 'відсутня')+notice, ('⬅️ Знижка', f'al:discount:{uid}'))
                return
            if action == 'discount_cancel':
                d = discount_drafts.get(admin)
                if d and d['token'] == parts[2]:
                    discount_drafts.pop(admin, None)
                    await send(msg, 'Зміну скасовано.', ('⬅️ Знижка', f"al:discount:{d['uid']}"))
                return
            if action == 'audit':
                r = await reconcile_loyalty(admin)
                await send(msg, f"📊 БОНУСНА СИСТЕМА\n\nРахунків: {r['total_accounts']}\nАктивних: {r['active_accounts']}\nБаланс: {r['total_balance']} грн\nРезерв: {r['total_reserved']} грн\nДоступно: {r['total_available']} грн\nОперацій: {r['journal_operations']}\nУзгодженість: {'так' if r['is_consistent'] else 'НІ'}", ('🔄 Оновити', 'al:audit'), ('⬅️ Адмін-панель', 'ap:home'))
                return
            if action in ('confirm', 'cancel'):
                d = drafts.get(admin)
                if not d or d['token'] != parts[2]:
                    await msg.answer('Запит застарів. Перевір історію операцій перед новим нарахуванням.')
                    return
                uid = d['uid']
                if action == 'cancel':
                    if d.get('attempted'):
                        await msg.answer('Операцію вже розпочато. Повтори підтвердження з тим самим ключем.')
                        return
                    drafts.pop(admin, None)
                    await send(msg, 'Нарахування скасовано.', ('⬅️ Бонуси', f'al:open:{uid}'))
                    return
                if 'amount' not in d:
                    return
                d['attempted'] = True
                try:
                    r = await credit_bonus(uid, d['amount'], admin, 'crm_credit:'+d['token'], d['reason'])
                except Exception:
                    logging.warning('CRM credit unresolved: %s', d['token'])
                    await send(msg, '⚠️ Результат не підтверджено. Не створюй нове нарахування. Повтори цей запит або перевір журнал. Ключ: crm_credit:'+d['token'], ('🔄 Повторити', cb.data), ('📋 Історія', f'al:history:{uid}:0'))
                    return
                drafts.pop(admin, None)
                notice = ''
                if not r['duplicate']:
                    try:
                        await cb.bot.send_message(uid, f"💎 Тобі нараховано {d['amount']:.2f} бонусів!\nБаланс: {r['balance']:.2f} грн", parse_mode=None)
                    except Exception:
                        notice = '\n⚠️ Сповіщення не доставлено.'
                else:
                    notice = '\nПовторного нарахування немає. Сповіщення не повторюється.'
                await send(msg, f"✅ Операцію підтверджено.\nНараховано: {d['amount']:.2f} грн\nБаланс: {r['balance']:.2f} грн\nОперація №{r['transaction_id']}"+notice, ('⬅️ Бонуси', f'al:open:{uid}'))
                return
            uid = int(parts[2])
            account = await get_loyalty_account(uid)
            if account is None:
                await msg.answer('Бонусний рахунок не знайдено.')
                return
            back = ('⬅️ Картка клієнта', f'au:card:all:{uid}')
            if action == 'discount':
                current = await get_personal_discount(uid)
                buttons = [(f'{n}%', f'al:discount_pick:{uid}:{n}') for n in (5,7,10,12)]
                if current:
                    buttons.append(('❌ Скасувати знижку', f'al:discount_pick:{uid}:0'))
                await send(msg, f'🏷 ПЕРСОНАЛЬНА ЗНИЖКА\nID: {uid}\nПоточна знижка: '+(f'{current}%' if current else 'відсутня')+'\n\nЗнижка діє до зміни адміністратором. Обери розмір:', *buttons, back)
                return
            if action == 'discount_pick':
                percent = int(parts[3])
                if percent not in (0,5,7,10,12):
                    return
                old = await get_personal_discount(uid)
                if old == percent:
                    await send(msg, 'Знижка вже має це значення.', ('⬅️ Знижка', f'al:discount:{uid}'))
                    return
                token = secrets.token_hex(12)
                discount_drafts[admin] = {'uid':uid,'percent':percent,'old':old,'token':token}
                await send(msg, f'⚠️ ПІДТВЕРДЖЕННЯ\nID: {uid}\nЗнижка: {old}% → {percent}%\nЗміна діятиме для нових замовлень.', ('✅ Підтвердити', f'al:discount_confirm:{token}'), ('❌ Скасувати', f'al:discount_cancel:{token}'))
                return
            if action == 'open':
                buttons = [('📋 Історія бонусів', f'al:history:{uid}:0'), back]
                if account['is_active']:
                    buttons.insert(0, ('➕ Нарахувати бонуси', f'al:credit:{uid}'))
                await send(msg, f"💎 БОНУСИ КЛІЄНТА\nID: {uid}\n\nБаланс: {account['balance']:.2f} грн\nДоступно: {account['available_balance']:.2f} грн\nРезерв: {account['reserved_balance']:.2f} грн\nРахунок: {'активний' if account['is_active'] else 'неактивний'}", *buttons)
            elif action == 'history':
                page = max(0, int(parts[3]))
                r = await get_bonus_history(uid, limit=5, offset=page*5)
                names = {'cashback':'Кешбек','admin_credit':'Ручне нарахування','admin_debit':'Коригування','redemption':'Списання','refund':'Повернення','referral_inviter':'Запрошення друга','referral_invited':'Реферальний бонус','cashback_reversal':'Скасування кешбеку','referral_reversal':'Скасування винагороди'}
                text = f'📋 ІСТОРІЯ БОНУСІВ\nID: {uid}\n\n'
                for row in r['items']:
                    text += f"№{row['id']} · {names[row['operation_type']]}\n{row['amount']:+.2f} грн · баланс {row['balance_after']:.2f}\n{row['created_at'][:10]}\n{str(row.get('description') or '')[:200]}\n\n"
                if not r['items']: text += 'Операцій немає.\n'
                buttons = []
                if r['has_previous']: buttons.append(('⬅️ Назад', f'al:history:{uid}:{page-1}'))
                if r['has_next']: buttons.append(('Далі ➡️', f'al:history:{uid}:{page+1}'))
                await send(msg, text+f'Сторінка {page+1}', *buttons, ('⬅️ Бонуси', f'al:open:{uid}'))
            elif action == 'credit' and account['is_active']:
                if admin in drafts:
                    d = drafts[admin]
                    await send(msg, 'Спочатку заверши попередній запит.', ('⬅️ Попередній запит', f"al:resume:{d['uid']}"))
                    return
                token = secrets.token_hex(12)
                drafts[admin] = {'uid':uid,'token':token}
                await send(msg, f'➕ Нарахування клієнту {uid}\nНадішли команду:\n/finduser bonuscredit {token} 150.50 Причина нарахування', ('❌ Скасувати', f'al:cancel:{token}'))
            elif action == 'resume':
                d = drafts.get(admin)
                if d and d['uid'] == uid:
                    if 'amount' in d:
                        await preview(msg, d)
                    else:
                        await send(msg, f"/finduser bonuscredit {d['token']} 150.50 Причина нарахування", ('❌ Скасувати', f"al:cancel:{d['token']}"))
        except Exception:
            logging.warning('CRM loyalty action failed')
            await msg.answer('⚠️ Не вдалося виконати дію. Перевір актуальний стан.')


async def preview(msg, d):
    await send(msg, f"⚠️ ПІДТВЕРДЖЕННЯ\nID клієнта: {d['uid']}\nСума: {d['amount']:.2f} грн\nПричина: {d['reason']}\nКлюч: crm_credit:{d['token']}", ('✅ Підтвердити', f"al:confirm:{d['token']}"), ('❌ Скасувати', f"al:cancel:{d['token']}"))


async def receive_credit(message):
    if not authorized(message):
        return
    admin = message.from_user.id
    async with locks.setdefault(admin, asyncio.Lock()):
        parts = (message.text or '').split(maxsplit=4)
        d = drafts.get(admin)
        if len(parts) != 5 or not d or parts[2] != d['token']:
            await message.answer('Відкрий нарахування у картці клієнта та використай запропоновану команду.')
            return
        if 'amount' in d:
            await preview(message, d)
            return
        raw = parts[3].replace(',', '.')
        reason = parts[4].strip()
        if not re.fullmatch(r'[0-9]{1,16}(?:\.[0-9]{1,2})?', raw) or not 1 <= len(reason) <= 500 or Decimal(raw) <= 0:
            await message.answer('Вкажи додатну суму (до двох знаків після коми) та причину до 500 символів.')
            return
        d.update(amount=Decimal(raw), reason=reason)
        await preview(message, d)
