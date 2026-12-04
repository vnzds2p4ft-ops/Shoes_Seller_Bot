import os
import re
import time
import secrets
import logging
from aiogram import Router, F
from aiogram.filters import CommandObject
from aiogram.utils.keyboard import InlineKeyboardBuilder
from orders import get_order
from loyalty import _rpc
from nova_poshta import tracking

router = Router()
drafts = {}
ACTIVE = {'accepted', 'shipped'}


def authorized(event):
    msg = getattr(event, 'message', None) or event
    user = event.from_user
    return bool(user and msg.chat.type == 'private' and msg.chat.id == user.id and str(user.id) in {x.strip() for x in os.getenv('ADMIN_IDS','').split(',')})


def delivery_text(order):
    return f"🚚 ТТН: {order.get('np_ttn') or '—'}\nСтатус доставки: {order.get('np_status_text') or '—'}"


async def panel(message, order):
    kb = InlineKeyboardBuilder()
    oid = order['id']
    if order.get('np_return_status', 'none') != 'none':
        kb.button(text='⚠️ Повернення', callback_data=f'rt:card:{oid}')
    if order['status'] in ACTIVE and order.get('np_return_status', 'none') == 'none':
        kb.button(text='✏️ Замінити ТТН' if order.get('np_ttn') else '➕ Додати ТТН', callback_data=f'nt:input:{oid}')
        if order.get('np_ttn'):
            kb.button(text='🔄 Оновити доставку', callback_data=f'nt:refresh:{oid}')
    kb.button(text='📋 Історія доставки', callback_data=f'nt:history:{oid}:0')
    kb.adjust(1)
    await message.answer(f"🚚 ДОСТАВКА №{oid}\n\n{delivery_text(order)}", reply_markup=kb.as_markup(), parse_mode=None)


async def ttn_command(message, command: CommandObject):
    if not authorized(message):
        return
    parts = (command.args or '').split()
    if len(parts)!=3 or not re.fullmatch(r'[0-9]{1,18}',parts[0]) or not re.fullmatch(r'[0-9a-f]{16}',parts[1]) or not re.fullmatch(r'[0-9]{14}',parts[2]):
        await message.answer('Використай команду з картки доставки та додай 14 цифр ТТН.')
        return
    oid, token, ttn = int(parts[0]), parts[1], parts[2]
    uid = message.from_user.id
    draft = drafts.get(uid)
    if not draft or draft['token'] != token or draft['oid'] != oid or draft['expires'] < time.monotonic():
        await message.answer('Запит застарів. Відкрий картку доставки знову.')
        return
    try:
        order = await get_order(oid)
        if not order or order['status'] not in ACTIVE or order.get('np_ttn') != draft['expected']:
            raise ValueError('Order changed')
        info = await tracking(ttn)
        if not info or info['code'] in (2,3):
            await message.answer('⚠️ Не вдалося підтвердити чинну ТТН.')
            return
        if drafts.get(uid) is not draft:
            return
        # New token invalidates any older confirmation buttons.
        token = secrets.token_hex(8)
        draft.update(token=token, ttn=ttn, info=info, expires=time.monotonic()+600)
        kb = InlineKeyboardBuilder()
        kb.button(text='✅ Підтвердити ТТН', callback_data=f'nt:confirm:{oid}:{token}')
        kb.button(text='❌ Скасувати', callback_data=f'nt:cancel:{oid}:{token}')
        kb.adjust(1)
        await message.answer(f"Замовлення №{oid}\nТТН: {ttn}\nСтатус: {info['text']}\nМісто за замовленням: {order['city']}\nПункт за замовленням: {order['warehouse']}\nМісто за ТТН: {info['city'] or 'Немає даних'}\nПункт за ТТН: {info['warehouse'] or 'Немає даних'}\n\nПеревір, що накладна належить саме цьому замовленню. API не підтверджує належність автоматично.",reply_markup=kb.as_markup(),parse_mode=None)
    except Exception:
        logging.warning('NP verification failed for order %s',oid)
        await message.answer('⚠️ Перевірка не вдалася. ТТН не збережено.')


@router.callback_query(F.data.startswith('nt:'))
async def delivery_action(callback):
    if not authorized(callback):
        await callback.answer('Доступ заборонено.',show_alert=True)
        return
    await callback.answer()
    uid = callback.from_user.id
    try:
        _, action, raw, *extra = callback.data.split(':')
        oid = int(raw)
        order = await get_order(oid)
        if not order:
            await callback.message.answer('Замовлення не знайдено.')
            return
        if action == 'open':
            await panel(callback.message,order)
        elif action == 'history':
            offset = max(0,int(extra[0]))
            rows = await _rpc('get_np_delivery_history',{'p_order_id':oid,'p_limit':6,'p_offset':offset},timeout=15)
            labels = {'assigned':'Додано ТТН','replaced':'Замінено ТТН','status_changed':'Змінено статус','shipped':'Відправлено','arrived':'Прибуло','delivered':'Отримано','return_detected':'Повернення'}
            lines = [f"📋 Історія доставки №{oid}"]
            for row in rows[:5]:
                lines.append(f"{labels.get(row['event_type'],row['event_type'])}\n{row['ttn']} · {str(row.get('created_at',''))[:19]} UTC\n{str(row.get('status_text') or '')[:200]}")
            kb = InlineKeyboardBuilder()
            if offset: kb.button(text='⬅️ Назад',callback_data=f'nt:history:{oid}:{max(0,offset-5)}')
            if len(rows)>5: kb.button(text='Далі ➡️',callback_data=f'nt:history:{oid}:{offset+5}')
            kb.button(text='🚚 Доставка',callback_data=f'nt:open:{oid}')
            kb.adjust(1)
            await callback.message.answer('\n\n'.join(lines) if rows else lines[0]+'\nПодій поки немає.',reply_markup=kb.as_markup(),parse_mode=None)
        elif action == 'cancel':
            draft = drafts.get(uid)
            if draft and extra and draft['token']==extra[0] and draft['oid']==oid:
                drafts.pop(uid,None)
            await callback.message.answer('Запит закрито.')
        elif order['status'] not in ACTIVE:
            await callback.message.answer('Редагування доставки недоступне.')
        elif action == 'input':
            token = secrets.token_hex(8)
            drafts[uid] = {'oid':oid,'token':token,'expected':order.get('np_ttn'),'expires':time.monotonic()+600}
            await callback.message.answer(f'Надішли команду, замінивши НОМЕР на 14 цифр ТТН:\n/ttn {oid} {token} НОМЕР',parse_mode=None)
        elif action == 'confirm':
            draft = drafts.get(uid)
            if not draft or not extra or draft['token']!=extra[0] or draft['oid']!=oid or draft['expires']<time.monotonic() or 'info' not in draft:
                await callback.message.answer('Підтвердження застаріло.')
                return
            drafts.pop(uid,None)
            info = draft['info']
            result = await _rpc('assign_np_ttn',{'p_order_id':oid,'p_ttn':draft['ttn'],'p_expected_ttn':draft['expected'],'p_admin_id':uid,'p_event_key':'np:assign:'+draft['token'],'p_status_code':info['code'],'p_status_text':info['text']},timeout=20,mutation=True)
            await saved(callback,result)
        elif action == 'refresh' and order.get('np_ttn'):
            info = await tracking(order['np_ttn'])
            if not info or info['code'] in (2,3):
                await callback.message.answer('Не вдалося отримати чинний статус.')
                return
            result = await _rpc('update_np_tracking',{'p_order_id':oid,'p_ttn':order['np_ttn'],'p_expected_checked_at':order.get('np_checked_at'),'p_status_code':info['code'],'p_status_text':info['text'],'p_event_key':'np:refresh:'+secrets.token_hex(16),'p_admin_id':uid},timeout=20,mutation=True)
            await saved(callback,result)
    except Exception:
        logging.warning('NP admin operation failed')
        await callback.message.answer('⚠️ Дію не підтверджено. Можливо, ТТН уже використано або замовлення змінилося. Відкрий актуальну картку доставки.')


async def saved(callback,result):
    if not isinstance(result,dict) or result.get('success') is not True or not isinstance(result.get('order'),dict):
        raise ValueError('Unexpected RPC result')
    from order_admin import sync_admin_messages
    order = await get_order(result['order']['id'])
    if not order:
        raise ValueError('Order unavailable')
    await sync_admin_messages(callback.bot,order,None)
    await callback.message.answer('✅ Дані доставки збережено.')
    await panel(callback.message,order)
