import os
import re
import time
import asyncio
import aiohttp
from uuid import UUID

URL = 'https://api.novaposhta.ua/v2.0/json/'
_cache = {}
_lock = asyncio.Lock()

class NPUnavailable(Exception):
    pass

def ref(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError):
        return None

async def request(method, props):
    key = os.getenv('NOVA_POSHTA_API_KEY', '').strip()
    if not key:
        raise NPUnavailable()
    cache_key = (method, tuple(sorted(props.items())))
    async with _lock:
        now = time.monotonic()
        cached = _cache.get(cache_key)
        if cached and now - cached[0] < 300:
            return cached[1]
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
                async with session.post(URL, json={'apiKey':key,'modelName':'Address','calledMethod':method,'methodProperties':props}, allow_redirects=False) as response:
                    if response.status != 200:
                        raise NPUnavailable()
                    result = await response.json(content_type=None)
            if not isinstance(result, dict) or result.get('success') is not True or not isinstance(result.get('data'), list):
                raise NPUnavailable()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            raise NPUnavailable() from None
        if len(_cache) >= 256:
            _cache.pop(next(iter(_cache)))
        _cache[cache_key] = (time.monotonic(), result['data'])
        return result['data']

async def cities(query, page=1):
    rows = await request('searchSettlements', {'CityName':query,'Limit':'10','Page':str(page)})
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        for a in row.get('Addresses') or []:
            if not isinstance(a, dict):
                continue
            r = ref(a.get('DeliveryCity'))
            name = a.get('Present') or a.get('MainDescription')
            if r and isinstance(name,str) and name.strip():
                result.append({'ref':r,'name':name[:100]})
    return result[:10]

async def warehouses(city_ref, number, kind, page=1):
    rows = await request('getWarehouses', {'CityRef':city_ref,'WarehouseId':number,'Limit':'50','Page':str(page)})
    result = []
    for a in rows:
        if not isinstance(a,dict):
            continue
        r = ref(a.get('Ref'))
        name = a.get('Description')
        if not r or not isinstance(name,str) or str(a.get('Number')) != number or ref(a.get('CityRef')) != city_ref:
            continue
        locker = 'поштомат' in name.casefold()
        if locker != (kind == 'locker'):
            continue
        result.append({'ref':r,'name':name[:120]})
    return result

async def tracking(ttn):
    if not re.fullmatch(r'[0-9]{14}', ttn):
        raise ValueError('Invalid TTN')
    key = os.getenv('NOVA_POSHTA_API_KEY', '').strip()
    if not key:
        raise NPUnavailable()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.post(URL, json={'apiKey': key, 'modelName': 'TrackingDocument', 'calledMethod': 'getStatusDocuments', 'methodProperties': {'Documents': [{'DocumentNumber': ttn, 'Phone': ''}]}}, allow_redirects=False) as response:
                if response.status != 200:
                    raise NPUnavailable()
                result = await response.json(content_type=None)
        if not isinstance(result, dict) or result.get('success') is not True or not isinstance(result.get('data'), list):
            raise NPUnavailable()
        for row in result['data']:
            if isinstance(row, dict) and str(row.get('Number')) == ttn:
                code = str(row.get('StatusCode', ''))
                status = row.get('Status')
                if re.fullmatch(r'[0-9]{1,4}', code) and int(code)>0 and isinstance(status,str) and status.strip():
                    return {'code': int(code), 'text': ' '.join(status.split())[:500], 'city': str(row.get('CityRecipient') or '')[:100], 'warehouse': str(row.get('WarehouseRecipient') or '')[:150]}
        return None
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        raise NPUnavailable() from None

async def tracking_batch(ttns):
    numbers = list(dict.fromkeys(ttns))
    if not 1 <= len(numbers) <= 20 or any(not isinstance(n, str) or not re.fullmatch(r'[0-9]{14}', n) for n in numbers):
        raise ValueError('Invalid tracking batch')
    key = os.getenv('NOVA_POSHTA_API_KEY', '').strip()
    if not key:
        raise NPUnavailable()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            async with session.post(URL, json={'apiKey':key,'modelName':'TrackingDocument','calledMethod':'getStatusDocuments','methodProperties':{'Documents':[{'DocumentNumber':n,'Phone':''} for n in numbers]}}, allow_redirects=False) as response:
                if response.status != 200:
                    raise NPUnavailable()
                result = await response.json(content_type=None)
        if not isinstance(result,dict) or result.get('success') is not True or not isinstance(result.get('data'),list):
            raise NPUnavailable()
        found = {}
        seen = set()
        for row in result['data']:
            if not isinstance(row,dict):
                continue
            n = str(row.get('Number',''))
            if n not in numbers:
                continue
            if n in seen:
                found.pop(n,None)
                continue
            seen.add(n)
            code = str(row.get('StatusCode',''))
            status = row.get('Status')
            if re.fullmatch(r'[0-9]{1,4}',code) and int(code)>0 and isinstance(status,str) and status.strip():
                found[n] = {'code':int(code),'text':' '.join(status.split())[:500]}
        return found
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        raise NPUnavailable() from None
