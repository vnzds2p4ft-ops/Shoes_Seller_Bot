"""Admin promo management, with explicit confirmation before creation."""
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from aiogram import Router, F
from aiogram.utils.keyboard import InlineKeyboardBuilder
from loyalty import _require_admin
from promocodes import admin_request, normalize_code

router = Router()
drafts = {}


def authorized(event):
    msg = getattr(event, 'message', event)
    try:
        _require_admin(event.from_user.id)
        return msg.chat.type == 'private' and msg.chat.id == event.from_user.id
    except (PermissionError, AttributeError):
        return False


def keyboard(*items):
    kb = InlineKeyboardBuilder()
    for text, action in items:
        kb.button(text=text, callback_data=action)
    kb.adjust(1)
    return kb.as_markup()


async def create_command(message):
    if not authorized(message):
        return
    uid = message.from_user.id
    try:
        parts = message.text.split()
        if len(parts) not in (5, 6):
            raise ValueError
        _, code, amount, date, audience, *target = parts
        code = normalize_code(secrets.token_hex(5) if code == '*' else code)
        amount = Decimal(amount.replace(',', '.'))
        if not amount.is_finite() or not 0 < amount <= 500 or amount != amount.quantize(Decimal('.01')):
            raise ValueError
        expiry = (datetime.strptime(date, '%d.%m.%Y').replace(tzinfo=ZoneInfo('Europe/Kyiv')) + timedelta(days=1))
        if expiry <= datetime.now(timezone.utc) or audience not in ('all','new','specific') or (audience == 'specific') != bool(target):
            raise ValueError
        target_id = int(target[0]) if target else None
        if target_id is not None and not 0 < target_id < 2**63:
            raise ValueError
        payload = dict(code=code, discount_amount=str(amount), expires_at=expiry.isoformat(), audience=audience, target_user_id=target_id, admin_id=uid)
    except Exception:
        await message.answer('Формат: /promo SHOES200 200 31.12.2026 all\nАудиторія: all — усі, new — нові покупці, specific — конкретний клієнт (додай Telegram ID).\nЗамість коду можна вказати * для генерації.')
        return
    token = secrets.token_hex(8)
    drafts[uid] = (token, payload)
    await message.answer(f'🎟 СТВОРЕННЯ ПРОМОКОДУ\nКод: {code}\nЗнижка: {amount} грн\nДійсний до: {date} включно\nАудиторія: {dict(all="Усі",new="Нові покупці",specific="Конкретний клієнт")[audience]}\nTelegram ID: {target_id or "—"}', reply_markup=keyboard(('✅ Створити',f'pc:confirm:{token}'),('❌ Скасувати','pc:home')))


@router.callback_query(F.data.startswith('pc:'))
async def manage(callback):
    if not authorized(callback):
        await callback.answer('⛔ Доступ заборонено.', show_alert=True)
        return
    await callback.answer()
    uid = callback.from_user.id
    action = callback.data.split(':')
    try:
        if action[1] == 'home':
            drafts.pop(uid, None)
            await callback.message.answer('🎟 ПРОМОКОДИ SHOESSELLER', reply_markup=keyboard(('➕ Створити промокод','pc:create'),('🟢 Активні промокоди','pc:list:active:0'),('🔴 Неактивні промокоди','pc:list:inactive:0'),('📊 Статистика використання','pc:stats'),('⬅️ Адмін-панель','ap:home')))
        elif action[1] == 'create':
            await callback.message.answer('Надішли команду:\n/promo SHOES200 200 31.12.2026 all\n\nall — усі; new — нові покупці; specific — конкретний клієнт (додай Telegram ID).\n* замість коду — автоматична генерація.')
        elif action[1] == 'confirm':
            draft = drafts.get(uid)
            if not draft or draft[0] != action[2]:
                await callback.message.answer('Чернетка недоступна.')
                return
            drafts.pop(uid, None)
            await admin_request(uid,'promo_codes','POST',payload=draft[1])
            await callback.message.answer('✅ Промокод створено.', reply_markup=keyboard(('🎟 Промокоди','pc:home')))
        elif action[1] == 'list':
            active = action[2] == 'active'
            offset = max(0,int(action[3]))
            now = datetime.now(timezone.utc).isoformat()
            params = {'select':'id,code,discount_amount,expires_at,is_active','order':'id.desc','limit':'11','offset':str(offset)}
            if active:
                params.update(is_active='eq.true',expires_at='gt.'+now)
            else:
                params['or'] = '(is_active.eq.false,expires_at.lte.'+now+')'
            rows = await admin_request(uid,'promo_codes',params=params)
            items = [(f'{r["code"]} · {r["discount_amount"]} грн',f'pc:detail:{r["id"]}') for r in rows[:10]]
            if offset: items.append(('⬅️ Назад',f'pc:list:{action[2]}:{max(0,offset-10)}'))
            if len(rows)>10: items.append(('Далі ➡️',f'pc:list:{action[2]}:{offset+10}'))
            items.append(('🎟 Промокоди','pc:home'))
            await callback.message.answer('Промокоди' if rows else 'Промокодів немає.',reply_markup=keyboard(*items))
        elif action[1] == 'detail':
            pid = int(action[2])
            rows = await admin_request(uid,'promo_codes',params={'id':f'eq.{pid}','select':'*'})
            if not rows: return
            r=rows[0]
            expiry=datetime.fromisoformat(r['expires_at'].replace('Z','+00:00')).astimezone(ZoneInfo('Europe/Kyiv'))
            items=[('🔴 Деактивувати',f'pc:disable:{pid}')] if r['is_active'] else []
            items.append(('🎟 Промокоди','pc:home'))
            await callback.message.answer(f'🎟 {r["code"]}\nЗнижка: {r["discount_amount"]} грн\nДійсний до: {expiry:%d.%m.%Y %H:%M} (не включно)\nАктивний: {"так" if r["is_active"] and expiry>datetime.now(timezone.utc) else "ні"}',reply_markup=keyboard(*items))
        elif action[1] == 'disable':
            await admin_request(uid,'promo_codes','PATCH',params={'id':f'eq.{int(action[2])}'},payload={'is_active':False})
            await callback.message.answer('Промокод деактивовано. Оформлені замовлення зберігають знижку.',reply_markup=keyboard(('🎟 Промокоди','pc:home')))
        elif action[1] == 'stats':
            from admin_stats import fetch_rows
            rows=await fetch_rows('promo_redemptions','id,status,amount','id.asc',precise=True)
            used=[r for r in rows if r['status']=='consumed']
            total=sum((Decimal(str(r['amount'])) for r in used),Decimal(0))
            await callback.message.answer(f'📊 ПРОМОКОДИ\nВикористано: {len(used)}\nЗарезервовано: {sum(r["status"]=="reserved" for r in rows)}\nЗвільнено: {sum(r["status"]=="released" for r in rows)}\nРеалізовані знижки: {total:.2f} грн',reply_markup=keyboard(('🎟 Промокоди','pc:home')))
    except Exception:
        await callback.message.answer('⚠️ Не вдалося виконати дію. Перевір список промокодів перед повторною спробою.',reply_markup=keyboard(('🎟 Промокоди','pc:home')))
