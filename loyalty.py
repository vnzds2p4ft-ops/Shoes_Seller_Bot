"""Loyalty account access. Financial mutations are intentionally separate."""
import os
from decimal import Decimal

import aiohttp


def get_config():
    url = os.environ['SUPABASE_URL'].rstrip('/')
    if not url.endswith('/rest/v1'):
        url += '/rest/v1'
    return url + '/loyalty_accounts', {
        'apikey': os.environ['SUPABASE_KEY'],
        'Content-Type': 'application/json',
    }


async def ensure_loyalty_account(user_id: int) -> None:
    """Create an account after bot_users registration; never overwrite it."""
    url, headers = get_config()
    headers['Prefer'] = 'resolution=ignore-duplicates,return=minimal'
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=10)
    ) as session:
        async with session.post(
            url, headers=headers, params={'on_conflict': 'user_id'},
            json={'user_id': user_id},
        ) as response:
            response.raise_for_status()


async def get_loyalty_account(user_id: int) -> dict | None:
    """Read account without creating it. Missing account returns None."""
    url, headers = get_config()
    params = {
        'user_id': f'eq.{user_id}',
        'select': 'user_id,balance,reserved_balance,is_active',
        'limit': '1',
    }
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=10)
    ) as session:
        async with session.get(url, headers=headers, params=params) as response:
            response.raise_for_status()
            rows = await response.json()
    if not rows:
        return None
    account = rows[0]
    account['balance'] = Decimal(str(account['balance']))
    account['reserved_balance'] = Decimal(str(account['reserved_balance']))
    account['available_balance'] = (
        account['balance'] - account['reserved_balance']
    )
    return account
