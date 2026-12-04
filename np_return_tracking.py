import asyncio
import logging
import aiohttp
from loyalty import _rpc
from np_notifications import request
from nova_poshta import tracking_batch, tracking

async def refresh_return(row, info=None):
    if info is None:
        info = await tracking(row['np_return_ttn'])
    if not info:
        raise ValueError('Tracking unavailable')
    return await _rpc('update_np_return_tracking', {
        'p_order_id': row['id'], 'p_return_ttn': row['np_return_ttn'],
        'p_expected_checked_at': row.get('np_return_checked_at'),
        'p_status_code': info['code'], 'p_status_text': info['text']}, timeout=20, mutation=True)

async def cycle():
    cursor = 0
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        while True:
            rows = await request(session, 'GET', 'orders', params={'select':'id,np_return_ttn,np_return_checked_at','status':'in.(accepted,shipped)','np_return_ttn':'not.is.null','np_return_status':'neq.returned','id':f'gt.{cursor}','order':'id.asc','limit':'20'})
            if not rows:
                break
            cursor = rows[-1]['id']
            info = await tracking_batch([r['np_return_ttn'] for r in rows])
            for row in rows:
                try:
                    if row['np_return_ttn'] in info:
                        await refresh_return(row, info[row['np_return_ttn']])
                except Exception:
                    logging.warning('NP return tracking failed: order=%s', row['id'])
            await asyncio.sleep(1)

async def return_tracking_loop():
    logging.info('NP return tracking worker started')
    while True:
        try:
            await cycle()
        except Exception:
            logging.warning('NP return tracking cycle failed')
        await asyncio.sleep(900)
