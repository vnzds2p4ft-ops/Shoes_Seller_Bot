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
