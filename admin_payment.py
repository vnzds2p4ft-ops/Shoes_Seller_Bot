import re
import logging
from decimal import Decimal
from aiogram.utils.keyboard import InlineKeyboardBuilder
from admin_np import authorized
from orders import get_order
from loyalty import _rpc


def payment_text(order):
    paid = Decimal(str(order.get('paid_amount') or 0))
    total = order.get('final_price')
    remaining = '—' if total is None else f'{max(Decimal(0), Decimal(str(total))-paid):.2f} грн'
    status = {'unconfirmed':'Не підтверджено','partially_paid':'Частково оплачено','paid':'Оплачено'}.get(order.get('payment_status'),'Не підтверджено')
    return f'Статус оплати: {status}\nОплачено: {paid:.2f} грн\nЗалишок: {remaining}'

async def panel(message, order):
    oid = order['id']
    text = f'💳 Оплата замовлення №{oid}\n\n{payment_text(order)}'
    if order['status'] in ('new','accepted','shipped'):
        text += f'\n\nПісля перевірки надходження коштів введи /payorder {oid} СУМА\nВкажи загальну підтверджену суму, не окремий платіж.'
    await message.answer(text, parse_mode=None)

async def payment_command(message, command):
    if not authorized(message):
        return
    parts = (command.args or '').split()
    if len(parts)!=2 or not re.fullmatch(r'[0-9]{1,18}',parts[0]) or not re.fullmatch(r'[0-9]{1,10}(?:[.,][0-9]{1,2})?',parts[1]):
        await message.answer('Формат: /payorder НОМЕР ЗАГАЛЬНА_СУМА')
        return
    oid = int(parts[0]); amount = Decimal(parts[1].replace(',','.'))
    try:
        order = await get_order(oid)
        if not order or order['status'] not in ('new','accepted','shipped') or order.get('final_price') is None or not Decimal(str(order.get('paid_amount') or 0)) <= amount <= Decimal(str(order['final_price'])) or amount <= 0:
            await message.answer('⚠️ Замовлення або сума недоступні для підтвердження.')
            return
        kb = InlineKeyboardBuilder()
        kb.button(text='✅ Підтверджую надходження коштів',callback_data=f'oa:{oid}:pay_{amount:.2f}')
        await message.answer(f'Замовлення №{oid}\n{payment_text(order)}\nНова загальна сума: {amount:.2f} грн\nПідтверджуй лише фактично отримані кошти.',reply_markup=kb.as_markup(),parse_mode=None)
    except Exception:
        logging.warning('Payment lookup failed: order=%s',oid)
        await message.answer('⚠️ Не вдалося перевірити замовлення.')

async def confirm(callback, order, action):
    if not authorized(callback):
        return
    amount = action[4:]
    if not re.fullmatch(r'[0-9]{1,10}\.[0-9]{2}',amount):
        return
    try:
        result = await _rpc('confirm_order_payment',{'p_order_id':order['id'],'p_paid_amount':amount,'p_admin_id':callback.from_user.id},timeout=30,mutation=True)
        if not result.get('success'):
            raise RuntimeError('Payment not confirmed')
        current = await get_order(order['id'])
        await panel(callback.message,current)
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        logging.warning('Payment confirmation failed or uncertain: order=%s',order['id'])
        await callback.message.answer('⚠️ Перевір актуальну оплату перед повторним підтвердженням.')
