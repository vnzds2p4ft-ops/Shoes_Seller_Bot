"""Loyalty account access. Financial mutations are intentionally separate."""
import os
import asyncio
from decimal import Decimal, InvalidOperation
import json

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
            rows = await response.json(loads=lambda value: json.loads(value, parse_float=Decimal))
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError('Invalid loyalty account response')
    if not rows:
        return None
    return _validate_account(rows[0], user_id)


def _validate_account(row: dict, user_id: int) -> dict:
    if (not isinstance(row, dict) or type(row.get('user_id')) is not int
            or row['user_id'] != user_id
            or type(row.get('is_active')) is not bool):
        raise ValueError('Invalid loyalty account response')
    account = dict(row)
    for field in ('balance', 'reserved_balance'):
        try:
            value = Decimal(str(account[field]))
        except (KeyError, InvalidOperation, ValueError, TypeError):
            raise ValueError('Invalid loyalty balance') from None
        if (not value.is_finite() or value < 0
                or value > Decimal('9999999999999999.99')
                or value != value.quantize(Decimal('0.01'))):
            raise ValueError('Invalid loyalty balance')
        account[field] = value
    if account['reserved_balance'] > account['balance']:
        raise ValueError('Invalid loyalty reserve')
    account['available_balance'] = (
        account['balance'] - account['reserved_balance']
    )
    return account


async def get_bonus_history(user_id: int, limit: int = 5, offset: int = 0) -> dict:
    """Read one page of a user's ledger, with a lookahead for navigation."""
    if type(user_id) is not int or user_id <= 0:
        raise ValueError('Invalid user ID')
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError('Invalid history limit')
    if type(offset) is not int or offset < 0:
        raise ValueError('Invalid history offset')
    url, headers = get_config()
    url = url.rsplit('/', 1)[0] + '/bonus_transactions'
    params = {
        'user_id': f'eq.{user_id}',
        'select': 'id,user_id,order_id,operation_type,amount,balance_after,description,created_at',
        'order': 'created_at.desc,id.desc',
        'limit': str(limit + 1),
        'offset': str(offset),
    }
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.get(url, headers=headers, params=params) as response:
            response.raise_for_status()
            rows = await response.json(loads=lambda value: json.loads(value, parse_float=Decimal))
    if not isinstance(rows, list) or len(rows) > limit + 1:
        raise ValueError('Invalid bonus history response')
    items = []
    for row in rows:
        if not isinstance(row, dict) or type(row.get('user_id')) is not int or row['user_id'] != user_id:
            raise ValueError('Invalid bonus history owner')
        item = dict(row)
        for field in ('amount', 'balance_after'):
            try:
                value = Decimal(str(item[field]))
            except (KeyError, InvalidOperation, ValueError, TypeError):
                raise ValueError('Invalid bonus history amount') from None
            if (not value.is_finite() or abs(value) > Decimal('9999999999999999.99')
                    or value != value.quantize(Decimal('0.01'))):
                raise ValueError('Invalid bonus history amount')
            item[field] = value
        if item['amount'] == 0 or item['balance_after'] < 0:
            raise ValueError('Invalid bonus history amount')
        items.append(item)
    return {'items': items[:limit], 'has_next': len(items) > limit,
            'has_previous': offset > 0, 'offset': offset, 'limit': limit}


async def credit_bonus(user_id: int, amount: Decimal | str | int,
                       admin_id: int, idempotency_key: str,
                       description: str = '') -> dict:
    """Manual credit only. Caller must reuse the same key on retry."""
    if type(user_id) is not int or not 0 < user_id < 2**63:
        raise ValueError('Invalid user ID')
    admins = {int(part.strip()) for part in os.environ.get('ADMIN_IDS', '').split(',')
              if part.strip().isdigit()}
    if type(admin_id) is not int or admin_id <= 0 or admin_id not in admins:
        raise PermissionError('Administrator required')
    if not isinstance(amount, (Decimal, str, int)) or isinstance(amount, bool):
        raise ValueError('Invalid bonus amount')
    try:
        value = Decimal(str(amount))
        if (not value.is_finite() or not 0 < value <= Decimal('9999999999999999.99')
                or value != value.quantize(Decimal('0.01'))):
            raise ValueError('Invalid bonus amount')
    except InvalidOperation:
        raise ValueError('Invalid bonus amount') from None
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
        raise ValueError('Invalid operation key')
    if not isinstance(description, str):
        raise ValueError('Invalid description')
    url, headers = get_config()
    payload = {'p_user_id': user_id, 'p_amount': format(value, '.2f'),
               'p_operation_type': 'admin_credit', 'p_idempotency_key': idempotency_key,
               'p_description': description, 'p_order_id': None, 'p_admin_id': admin_id}
    result = await _rpc('credit_bonus', payload, timeout=15, mutation=True)
    if (not isinstance(result, dict) or result.get('success') is not True
            or type(result.get('duplicate')) is not bool
            or type(result.get('transaction_id')) is not int or result['transaction_id'] <= 0):
        raise LoyaltyOutcomeUnknown('Invalid credit response; reuse original key')
    try:
        balance = Decimal(str(result['balance']))
        if (not balance.is_finite() or not 0 <= balance <= Decimal('9999999999999999.99')
                or balance != balance.quantize(Decimal('0.01'))):
            raise LoyaltyOutcomeUnknown('Invalid credit balance; reuse original key')
    except (KeyError, InvalidOperation):
        raise LoyaltyOutcomeUnknown('Invalid credit balance; reuse original key') from None
    return {**result, 'balance': balance}


async def reconcile_loyalty(admin_id: int) -> dict:
    """Read-only reconciliation; restricted to configured administrators."""
    admins = {int(part.strip()) for part in os.environ.get('ADMIN_IDS', '').split(',')
              if part.strip().isdigit()}
    if type(admin_id) is not int or admin_id <= 0 or admin_id not in admins:
        raise PermissionError('Administrator required')
    url, headers = get_config()
    result = await _rpc('reconcile_loyalty', {}, timeout=30)
    return _validate_reconciliation(result)


def _validate_reconciliation(result: dict) -> dict:
    if (not isinstance(result, dict) or result.get('success') is not True
            or type(result.get('is_consistent')) is not bool):
        raise ValueError('Invalid reconciliation response')
    report = dict(result)
    counts = ('total_users', 'total_accounts', 'active_accounts', 'missing_accounts',
              'journal_operations', 'balance_mismatches', 'reserve_mismatches',
              'invalid_balances', 'invalid_journal_rows', 'invalid_reservations',
              'inconsistent_accounts')
    for field in counts:
        if type(report.get(field)) is not int or report[field] < 0:
            raise ValueError('Invalid reconciliation count')
    details = report.get('details')
    if (not isinstance(details, list) or len(details) != report['inconsistent_accounts']
            or any(not isinstance(item, dict) for item in details)
            or report['is_consistent'] != (report['inconsistent_accounts'] == 0)):
        raise ValueError('Invalid reconciliation details')
    for field in ('total_balance', 'total_reserved', 'total_available',
                  'journal_balance', 'reservations_total'):
        try:
            value = Decimal(str(report[field]))
        except (KeyError, InvalidOperation, ValueError):
            raise ValueError('Invalid reconciliation amount') from None
        # Preserve NaN in an inconsistent report so corruption remains visible.
        if not value.is_finite() and report['is_consistent']:
            raise ValueError('Invalid consistent reconciliation amount')
        report[field] = value
    if not isinstance(report.get('checked_at'), str) or not report['checked_at']:
        raise ValueError('Invalid reconciliation timestamp')
    return report


class LoyaltyOutcomeUnknown(RuntimeError):
    """Credit may have committed; retry only with the original key and payload."""


async def _rpc(name, payload, *, timeout, mutation=False):
    url, headers = get_config()
    endpoint = url.rsplit('/', 1)[0] + '/rpc/' + name
    uncertain = False
    for attempt in range(2):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
                async with session.post(endpoint, headers=headers, json=payload) as response:
                    response.raise_for_status()
                    return await response.json(loads=lambda value: json.loads(value, parse_float=Decimal))
        except aiohttp.ClientResponseError as exc:
            retryable = exc.status in (408, 500, 502, 503, 504)
            if not retryable:
                if mutation and uncertain:
                    raise LoyaltyOutcomeUnknown('Credit outcome unknown; reuse original key') from None
                raise
            uncertain = True
            if attempt == 1:
                if mutation:
                    raise LoyaltyOutcomeUnknown('Credit outcome unknown; reuse original key') from None
                raise
        except (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, asyncio.TimeoutError, ValueError):
            uncertain = True
            if attempt == 1:
                if mutation:
                    raise LoyaltyOutcomeUnknown('Credit outcome unknown; reuse original key') from None
                raise
        await asyncio.sleep(0.5)
