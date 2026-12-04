import re
import asyncio
import secrets
import time
import logging
import aiohttp
from aiogram import Router, F
from aiogram.filters import Command, CommandObject
from aiogram.utils.keyboard import InlineKeyboardBuilder
from admin_np import authorized
from orders import get_order
from loyalty import _rpc, get_config
from nova_poshta import tracking
from np_notifications import request
from np_return_tracking import refresh_return

router=Router()
DRAFTS={}
LABELS={'refused':'Відмова','review_required':'Потрібна перевірка','requested':'Оформлено повернення','in_transit':'У дорозі','arrived':'Прибуло','returned':'Отримано','archive':'Архів'}
ACTIVE={'accepted','shipped'}

def button(kb,text,data):
    kb.button(text=text,callback_data=data)

async def show(message,text,kb):
    kb.adjust(1)
    await message.answer(text,reply_markup=kb.as_markup(),parse_mode=None)

async def rows(table,params):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        return await request(session,'GET',table,params=params)

async def category_counts():
    url, headers = get_config()
    headers = {**headers, 'Prefer': 'count=exact', 'Range-Unit': 'items'}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        async def count(key):
            archive = key == 'archive'
            params = {'select': 'id', 'limit': '1'}
            if not archive:
                params.update(np_return_status='eq.'+key, status='in.(accepted,shipped)')
            table = 'np_return_archive' if archive else 'orders'
            async with session.get(url.rsplit('/',1)[0]+'/'+table, headers=headers,
                                   params=params, allow_redirects=False) as response:
                if response.status not in (200, 206):
                    raise RuntimeError('Return count request failed')
                total = response.headers.get('Content-Range','').rsplit('/',1)[-1]
                if not total.isascii() or not total.isdigit():
                    raise ValueError('Missing exact return count')
                return int(total)
        results = await asyncio.gather(*(count(key) for key in LABELS), return_exceptions=True)
    return {key: value if type(value) is int else None for key,value in zip(LABELS,results)}

async def card(message,order):
    oid=order['id']; kb=InlineKeyboardBuilder(); state=order.get('np_return_status','none')
    if order['status'] in ACTIVE and state!='none':
        if not order.get('np_return_ttn') and state!='returned':
            button(kb,'➕ ТТН повернення',f'rt:input:{oid}:assign')
        if order.get('np_return_ttn'):
            button(kb,'🔄 Оновити повернення',f'rt:refresh:{oid}')
        if state=='returned' and order.get('np_return_status_code')==9 and order.get('np_returned_at'):
            button(kb,'📦 Повторне відправлення',f'rt:input:{oid}:reship')
            button(kb,'❌ Скасувати замовлення',f'rt:cancel:{oid}')
    for field,label in [('np_ttn','Основна ТТН'),('np_return_ttn','ТТН повернення')]:
        ttn=order.get(field)
        if isinstance(ttn,str) and re.fullmatch(r'[0-9]{14}',ttn):
            kb.button(text=label,url=f'https://novaposhta.ua/tracking/?cargo_number={ttn}')
    button(kb,'📋 Історія доставки',f'nt:history:{oid}:0')
    button(kb,'📂 Архів повернень',f'rt:history:{oid}:0')
    button(kb,'⬅️ Повернення','rt:home')
    await show(message,f"⚠️ Замовлення №{oid}\n{LABELS.get(state,state)}\nКлієнт: {order.get('customer_name') or '—'}\nТелефон: {order.get('phone') or '—'}\nTelegram ID: {order.get('user_id')}\nДо сплати за замовленням: {order.get('final_price')} грн\nСплачено: {order.get('paid_amount')} грн\nБонуси за замовленням: {order.get('bonus_used',0)} грн\nОсновна ТТН: {order.get('np_ttn') or '—'}\n{order.get('np_status_text') or '—'}\nТТН повернення: {order.get('np_return_ttn') or '—'}\n{order.get('np_return_status_text') or '—'}",kb)

@router.callback_query(F.data.startswith('rt:'))
async def action(c):
    if not authorized(c):
        await c.answer('Доступ заборонено',show_alert=True); return
    await c.answer()
    p=c.data.split(':'); uid=c.from_user.id; kb=InlineKeyboardBuilder()
    try:
        if p[1]=='home':
            counts = await category_counts()
            for key,label in LABELS.items():
                value = counts[key] if counts[key] is not None else '—'
                button(kb,f'{label} — {value}',f'rt:list:{key}:0')
            button(kb,'🔄 Оновити','rt:home')
            button(kb,'⬅️ Адмін-панель','ap:home')
            text = '⚠️ Повернення'
            if any(value is None for value in counts.values()):
                text += '\n⚠️ Деякі лічильники недоступні. Спробуй оновити.'
            await show(c.message,text,kb); return
        if p[1]=='list':
            key=p[2]; offset=int(p[3]); archive=key=='archive'
            if key not in LABELS or offset<0: return
            params={'select':'id,order_id,original_ttn' if archive else 'id,np_ttn','order':'id.desc','offset':str(offset),'limit':'11'}
            if not archive: params.update(np_return_status='eq.'+key,status='in.(accepted,shipped)')
            result=await rows('np_return_archive' if archive else 'orders',params)
            for r in result[:10]:
                oid=r['order_id'] if archive else r['id']; button(kb,f"№{oid} · {r.get('original_ttn') or r.get('np_ttn') or '—'}",f'rt:history:{oid}:0' if archive else f'rt:card:{oid}')
            if offset: button(kb,'⬅️ Попередні',f'rt:list:{key}:{max(0,offset-10)}')
            if len(result)>10: button(kb,'Наступні ➡️',f'rt:list:{key}:{offset+10}')
            button(kb,'⬅️ Повернення','rt:home'); await show(c.message,LABELS[key]+(' — порожньо' if not result else ''),kb); return
        oid=int(p[2]); order=await get_order(oid)
        if not order: raise ValueError('Order missing')
        if p[1]=='card': await card(c.message,order); return
        if p[1]=='history':
            offset=int(p[3]); result=await rows('np_return_archive',{'order_id':f'eq.{oid}','select':'*','order':'id.desc','offset':str(offset),'limit':'4'})
            text=f'Архів замовлення №{oid}'
            for r in result[:3]:
                text+=f"\n\n{r['archived_at']}\nОсновна: {r['original_ttn']}\nПовернення: {r['return_ttn']}\nНова: {r['new_ttn']}\nАдмін: {r['admin_id']}"
            if offset: button(kb,'⬅️ Попередні',f'rt:history:{oid}:{max(0,offset-3)}')
            if len(result)>3: button(kb,'Наступні ➡️',f'rt:history:{oid}:{offset+3}')
            button(kb,'⬅️ Замовлення',f'rt:card:{oid}'); await show(c.message,text,kb); return
        if order['status'] not in ACTIVE: raise ValueError('Inactive order')
        if p[1]=='refresh':
            await refresh_return(order); await card(c.message,await get_order(oid)); return
        if p[1] in ('input','cancel'):
            mode=p[3] if p[1]=='input' else 'cancel'
            if mode not in ('assign','reship','cancel'): return
            if mode=='assign' and (order.get('np_return_ttn') or order.get('np_return_status') in ('none','returned')): raise ValueError('Invalid return')
            if mode!='assign' and (order.get('np_return_status')!='returned' or order.get('np_return_status_code')!=9 or not order.get('np_returned_at')): raise ValueError('Return not received')
            token=secrets.token_hex(8); DRAFTS[uid]={'oid':oid,'mode':mode,'token':token,'main':order.get('np_ttn'),'return':order.get('np_return_ttn'),'expires':time.monotonic()+600}
            if mode=='cancel':
                button(kb,'Підтверджую отримання та скасування',f'rt:confirm:{oid}:{token}'); button(kb,'Назад',f'rt:card:{oid}'); await show(c.message,'Підтвердь фізичне отримання повернення. Оплата не повертається автоматично.',kb)
            else: await c.message.answer(f'Введи /returnttn {oid} {token} 12345678901234, замінивши останні 14 цифр на ТТН.')
            return
        if p[1]=='confirm':
            d=DRAFTS.get(uid)
            if not d or d['oid']!=oid or d['token']!=p[3] or d['expires']<time.monotonic() or d['main']!=order.get('np_ttn') or d['return']!=order.get('np_return_ttn'): raise ValueError('Expired confirmation')
            DRAFTS.pop(uid,None); mode=d['mode']
            if mode=='cancel':
                result=await _rpc('transition_loyalty_order',{'p_order_id':oid,'p_status':'cancelled'},timeout=30,mutation=True)
                if not result or result.get('status')!='cancelled': raise ValueError('Cancellation failed')
            else:
                info=await tracking(d['ttn'])
                if not info or info['code'] in (2,3): raise ValueError('Invalid tracking')
                if mode=='assign':
                    result=await _rpc('assign_np_return_ttn',{'p_order_id':oid,'p_return_ttn':d['ttn'],'p_admin_id':uid},timeout=30,mutation=True)
                else:
                    if info['code']!=1: raise ValueError('New shipment required')
                    result=await _rpc('reship_np_order',{'p_order_id':oid,'p_expected_ttn':d['main'],'p_expected_return_ttn':d['return'],'p_new_ttn':d['ttn'],'p_admin_id':uid,'p_status_code':info['code'],'p_status_text':info['text']},timeout=30,mutation=True)
                if not result or result.get('success') is not True: raise ValueError('Operation failed')
            updated=await get_order(oid)
            from order_admin import sync_admin_messages
            try: await sync_admin_messages(c.bot,updated,None)
            except Exception: logging.warning('Return admin sync failed: %s',oid)
            await card(c.message,updated)
    except Exception:
        logging.warning('Return admin action failed'); await c.message.answer('⚠️ Не вдалося виконати дію. Перевір актуальний стан замовлення перед повтором.')

@router.message(Command('returnttn'))
async def input_ttn(message,command:CommandObject):
    if not authorized(message): return
    parts=(command.args or '').split(); uid=message.from_user.id; d=DRAFTS.get(uid)
    if len(parts)!=3 or not d or parts[0]!=str(d['oid']) or parts[1]!=d['token'] or d['expires']<time.monotonic() or d['mode'] not in ('assign','reship') or not re.fullmatch(r'[0-9]{14}',parts[2]):
        await message.answer('Запит недійсний. Відкрий картку повернення знову.'); return
    try:
        info=await tracking(parts[2])
        if not info or info['code'] in (2,3) or (d['mode']=='reship' and info['code']!=1): raise ValueError('Invalid tracking')
        if DRAFTS.get(uid) is not d: return
        d.update(ttn=parts[2],token=secrets.token_hex(8),expires=time.monotonic()+600)
        kb=InlineKeyboardBuilder(); button(kb,'Підтвердити',f"rt:confirm:{d['oid']}:{d['token']}"); button(kb,'Назад',f"rt:card:{d['oid']}")
        await show(message,f"ТТН: {d['ttn']}\n{info['text']}\nМісто: {info['city']}\nПункт: {info['warehouse']}\nПеревір належність накладної. Для повторної відправки підтверджуєш також фізичне отримання повернення.",kb)
    except Exception: await message.answer('⚠️ ТТН не підтверджено.')
