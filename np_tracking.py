import asyncio
import logging
import secrets
import aiohttp
from orders import get_config
from loyalty import _rpc
from nova_poshta import tracking_batch

INTERVAL = 900
BATCH_SIZE = 20

async def active_orders():
    url, headers = get_config()
    cursor = 0
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30), headers=headers) as session:
        while True:
            async with session.get(url, params={'select':'id,np_ttn,np_checked_at','status':'in.(accepted,shipped)','np_ttn':'not.is.null','id':f'gt.{cursor}','order':'id.asc','limit':'100'}, allow_redirects=False) as response:
                if response.status != 200:
                    raise RuntimeError('Tracking list unavailable')
                rows = await response.json()
            if not isinstance(rows,list):
                raise RuntimeError('Invalid tracking list')
            if not rows:
                return
            for row in rows:
                if type(row.get('id')) is not int or row['id'] <= cursor:
                    raise RuntimeError('Invalid tracking cursor')
                cursor = row['id']
                yield row

async def process_batch(rows):
    info = await tracking_batch([r['np_ttn'] for r in rows])
    failed = 0
    for row in rows:
        status = info.get(row['np_ttn'])
        if not status:
            failed += 1
            continue
        try:
            result = await _rpc('update_np_tracking', {'p_order_id':row['id'],'p_ttn':row['np_ttn'],'p_expected_checked_at':row.get('np_checked_at'),'p_status_code':status['code'],'p_status_text':status['text'],'p_event_key':'np:auto:'+secrets.token_hex(16),'p_admin_id':None},timeout=20,mutation=True)
            if not isinstance(result,dict) or result.get('success') is not True:
                failed += 1
        except Exception:
            failed += 1
    return failed

async def run_cycle():
    batch = []
    total = failed = 0
    async for row in active_orders():
        batch.append(row)
        if len(batch) == BATCH_SIZE:
            failed += await process_batch(batch)
            total += len(batch)
            batch = []
            await asyncio.sleep(1)
    if batch:
        failed += await process_batch(batch)
        total += len(batch)
    logging.info('NP tracking cycle: checked=%s skipped_or_failed=%s',total,failed)
    return failed == 0

async def tracking_loop():
    delay = 60
    while True:
        try:
            ok = await run_cycle()
        except Exception:
            logging.warning('NP tracking cycle failed; saved data retained')
            ok = False
        if ok:
            delay = 60
            await asyncio.sleep(INTERVAL)
        else:
            await asyncio.sleep(delay)
            delay = min(INTERVAL, delay * 2)
