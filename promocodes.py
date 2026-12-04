"""Promo API; all checkout mutations remain atomic in PostgreSQL."""
import re
import aiohttp
from loyalty import _rpc, get_config, _check_response, _require_admin


def normalize_code(code):
    code = code.strip().upper()
    if not re.fullmatch(r'[A-Z0-9_-]{3,32}', code):
        raise ValueError('Invalid code')
    return code


async def validate_promo(user_id, code):
    code = normalize_code(code)
    row = await _rpc('validate_promo_code', {'p_user_id': user_id, 'p_code': code}, timeout=15)
    if isinstance(row, list) and len(row) == 1:
        row = row[0]
    if not isinstance(row, dict) or row.get('code') != code:
        raise ValueError('Invalid promo response')
    return row


async def admin_request(admin_id, table, method='GET', params=None, payload=None):
    _require_admin(admin_id)
    if table not in ('promo_codes', 'promo_redemptions'):
        raise ValueError('Invalid table')
    url, headers = get_config()
    headers['Prefer'] = 'return=representation'
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        async with session.request(method, url.rsplit('/', 1)[0]+'/'+table, headers=headers, params=params, json=payload, allow_redirects=False) as response:
            _check_response(response)
            return await response.json()
