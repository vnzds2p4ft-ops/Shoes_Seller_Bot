import asyncio
import logging
import os
import aiohttp
from aiogram.exceptions import TelegramRetryAfter, TelegramForbiddenError, TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from np_notifications import request, rpc

TITLES = {'refused':'Відмова від посилки', 'review_required':'Потрібна перевірка доставки', 'requested':'Оформлено повернення', 'arrived':'Повернення прибуло', 'returned':'Повернення отримано'}

def admins():
    return sorted({int(x.strip()) for x in os.getenv('ADMIN_IDS','').split(',') if x.strip().isascii() and x.strip().isdigit() and int(x.strip())>0})

async def finish(session, event, result, error=None, delay=60):
    await rpc(session,'finish_np_return_notification',{'p_notification_id':event['id'],'p_attempt':event['notification_attempts'],'p_result':result,'p_error':error,'p_retry_after':delay})

async def process(bot, session, event):
    try:
        rows = await request(session,'GET','orders',params={'id':f"eq.{event['order_id']}",'select':'id,user_id,status,np_ttn,np_return_ttn,np_return_status','limit':'1'})
        claims = await request(session,'GET','np_return_notifications',params={'id':f"eq.{event['id']}",'select':'notification_status,notification_attempts','limit':'1'})
    except Exception:
        await finish(session,event,'retry','Lookup failed'); return
    if not claims or claims[0]['notification_status']!='sending' or claims[0]['notification_attempts']!=event['notification_attempts']:
        return
    order = rows[0] if rows else {}
    role, recipient, kind = event['recipient_role'],event['recipient_id'],event['event_type']
    expected = order.get('np_return_ttn' if kind in ('arrived','returned') else 'np_ttn')
    allowed = (role=='admin' and recipient in admins()) or (role=='customer' and kind=='requested' and recipient==order.get('user_id'))
    if not allowed or expected!=event['ttn'] or order.get('status') not in ('accepted','shipped') or order.get('np_return_status')!=kind or kind not in TITLES:
        await finish(session,event,'cancelled','Obsolete event'); return
    ttn=event['ttn']
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='📍 Відстежити посилку',url=f'https://novaposhta.ua/tracking/?cargo_number={ttn}')]])
    try:
        await asyncio.wait_for(bot.send_message(recipient,f"⚠️ {TITLES[kind]}\nЗамовлення №{event['order_id']}\nТТН: {ttn}",reply_markup=kb,parse_mode=None),30)
    except TelegramRetryAfter as exc:
        delay=int(exc.retry_after)+1
        await finish(session,event,'retry' if delay<=86400 else 'failed','Rate limit',min(delay,86400))
    except (TelegramForbiddenError,TelegramBadRequest) as exc:
        await finish(session,event,'failed',type(exc).__name__)
    except Exception as exc:
        await finish(session,event,'unknown',type(exc).__name__)
    else:
        await finish(session,event,'sent')

async def return_notifications_loop(bot):
    logging.info('NP return notifications worker started')
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        while True:
            try:
                ids=admins()
                events=await request(session,'GET','np_return_events',params={'processed_at':'is.null','select':'id','order':'id.asc','limit':'50'})
                for event in events:
                    try:
                        await rpc(session,'process_np_return_event',{'p_event_id':event['id'],'p_admin_ids':ids})
                    except Exception:
                        logging.warning('NP return event processing failed: %s',event['id'])
                await rpc(session,'recover_np_return_notifications',{'p_timeout_seconds':900})
                for event in await rpc(session,'claim_np_return_notifications',{'p_limit':10}):
                    try:
                        await process(bot,session,event)
                    except Exception:
                        logging.warning('NP return notification processing failed')
            except Exception:
                logging.warning('NP return notification cycle failed')
            await asyncio.sleep(15)
