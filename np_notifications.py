import asyncio
import logging

import aiohttp
from aiogram.exceptions import TelegramRetryAfter, TelegramForbiddenError, TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from loyalty import get_config

INTERVAL = 15
TITLES = {
    'assigned': '📦 Ваше замовлення оформлено до відправлення!',
    'shipped': '🚚 Ваше замовлення вже в дорозі!',
    'arrived': '📍 Ваше замовлення прибуло!\nВи вже можете забрати свою посилку.',
    'delivered': '✅ Ваше замовлення отримано!',
}

async def request(session, method, path, **kwargs):
    url, headers = get_config()
    async with session.request(method, url.rsplit('/', 1)[0] + '/' + path,
                               headers=headers, allow_redirects=False, **kwargs) as response:
        if response.status != 200:
            raise RuntimeError('NP database request failed')
        return await response.json()

async def rpc(session, name, payload):
    return await request(session, 'POST', 'rpc/' + name, json=payload)

async def finish(session, event, result, error=None, delay=60):
    ok = await rpc(session, 'finish_np_notification', {
        'p_event_id': event['id'], 'p_attempt': event['notification_attempts'],
        'p_result': result, 'p_error': error, 'p_retry_after': delay,
    })
    if ok is not True:
        logging.warning('NP notification result not accepted: event=%s', event['id'])

async def process(bot, session, event):
    # Read current order and claim immediately before sending.
    try:
        rows = await request(session, 'GET', 'orders', params={
            'id': f"eq.{event['order_id']}", 'select': 'id,user_id,np_ttn,status,np_return_status,np_return_ttn', 'limit': '1'})
        claims = await request(session, 'GET', 'np_delivery_history', params={
            'id': f"eq.{event['id']}", 'select': 'notification_status,notification_attempts', 'limit': '1'})
    except Exception:
        await finish(session, event, 'retry', 'Order or claim lookup failed')
        return
    if not claims or claims[0]['notification_status'] != 'sending' or claims[0]['notification_attempts'] != event['notification_attempts']:
        return
    if not rows or rows[0]['np_ttn'] != event['ttn'] or rows[0]['status'] == 'cancelled' or rows[0].get('np_return_status') != 'none' or rows[0].get('np_return_ttn'):
        await finish(session, event, 'failed', 'Obsolete delivery notification')
        return
    user_id = rows[0]['user_id']
    ttn = event['ttn']
    title = TITLES.get(event['event_type'])
    if not title or type(user_id) is not int or user_id <= 0 or not isinstance(ttn, str) or len(ttn) != 14 or not ttn.isascii() or not ttn.isdigit():
        await finish(session, event, 'failed', 'Invalid notification data')
        return
    message = f"{title}\n\nНомер замовлення: #{event['order_id']}\nТТН: {ttn}"
    if event['event_type'] == 'delivered':
        message += '\n\nДякуємо, що обираєте SHOESSELLER! 🖤'
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text='📍 Відстежити посилку', url=f'https://novaposhta.ua/tracking/?cargo_number={ttn}')]])
    try:
        await asyncio.wait_for(bot.send_message(user_id, message, reply_markup=keyboard, parse_mode=None), timeout=30)
    except TelegramRetryAfter as exc:
        delay = max(1, int(exc.retry_after) + 1)
        if delay > 86400:
            await finish(session, event, 'failed', 'Telegram retry delay exceeds limit')
        else:
            await finish(session, event, 'retry', 'Telegram rate limit', delay)
    except (TelegramForbiddenError, TelegramBadRequest) as exc:
        await finish(session, event, 'failed', type(exc).__name__)
    except Exception as exc:
        await finish(session, event, 'unknown', type(exc).__name__)
    else:
        await finish(session, event, 'sent')

async def notifications_loop(bot):
    logging.info('NP notifications worker started')
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        while True:
            try:
                await rpc(session, 'recover_np_notifications', {'p_timeout_seconds': 900})
                events = await rpc(session, 'claim_np_notifications', {'p_limit': 10})
                if not isinstance(events, list):
                    raise RuntimeError('Invalid notification queue')
                for event in sorted(events, key=lambda row: row['id']):
                    try:
                        await process(bot, session, event)
                    except Exception:
                        logging.warning('NP notification processing failed; recovery will handle claim')
            except Exception:
                logging.warning('NP notification cycle failed')
            await asyncio.sleep(INTERVAL)
