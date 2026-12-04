"""Loyalty account access. Financial mutations are intentionally separate."""
import os
import asyncio
from decimal import Decimal, InvalidOperation
import json
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import aiohttp


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _require_user_id(value):
    if not _valid_id(value):
        raise ValueError('Invalid user ID')


def _require_admin(admin_id):
    try:
        parts = os.environ.get('ADMIN_IDS', '').split(',')
        if any(not p.strip().isascii() or not p.strip().isdigit() for p in parts):
            raise ValueError
        admins = {int(p.strip()) for p in parts}
        if not all(_valid_id(i) for i in admins):
            raise ValueError
    except ValueError:
        raise PermissionError('Invalid administrator configuration') from None
    if not _valid_id(admin_id) or admin_id not in admins:
        raise PermissionError('Administrator required')


def get_config():
    url = os.environ.get('SUPABASE_URL', '').rstrip('/')
    key = os.environ.get('SUPABASE_KEY', '')
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ('', '/rest/v1')):
        raise ValueError('Invalid Supabase HTTPS URL')
    if not key.strip():
        raise ValueError('Missing Supabase key')
    if not url.endswith('/rest/v1'):
        url += '/rest/v1'
    return url + '/loyalty_accounts', {
        'apikey': key,
        'Content-Type': 'application/json',
    }


def _check_response(response):
    if 300 <= response.status < 400:
        raise aiohttp.ClientResponseError(response.request_info, response.history, status=response.status, message='Unexpected HTTP redirect', headers=response.headers)
    response.raise_for_status()


def _valid_timestamp(value):
    if not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).utcoffset() is not None
    except ValueError:
        return False


POSITIVE_OPERATIONS = frozenset(('cashback', 'referral_inviter', 'referral_invited', 'refund', 'admin_credit'))
NEGATIVE_OPERATIONS = frozenset(('redemption', 'admin_debit', 'cashback_reversal', 'referral_reversal'))


async def ensure_loyalty_account(user_id: int) -> None:
    """Create an account after bot_users registration; never overwrite it."""
    _require_user_id(user_id)
    url, headers = get_config()
    headers['Prefer'] = 'resolution=ignore-duplicates,return=minimal'
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=10)
    ) as session:
        async with session.post(
            url, headers=headers, params={'on_conflict': 'user_id'},
            json={'user_id': user_id}, allow_redirects=False,
        ) as response:
            _check_response(response)


async def get_loyalty_account(user_id: int) -> dict | None:
    """Read account without creating it. Missing account returns None."""
    _require_user_id(user_id)
    url, headers = get_config()
    params = {
        'user_id': f'eq.{user_id}',
        'select': 'user_id,balance,reserved_balance,is_active',
        'limit': '1',
    }
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=10)
    ) as session:
        async with session.get(url, headers=headers, params=params, allow_redirects=False) as response:
            _check_response(response)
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


async def get_personal_discount(user_id: int) -> int:
    """Read the current discount; zero means no active discount."""
    _require_user_id(user_id)
    url, headers = get_config()
    url = url.rsplit('/', 1)[0] + '/personal_discounts'
    params = {
        'user_id': f'eq.{user_id}',
        'select': 'user_id,discount_percent,is_active,expires_at',
        'limit': '2',
    }
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.get(url, headers=headers, params=params, allow_redirects=False) as response:
            _check_response(response)
            rows = await response.json()
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError('Invalid personal discount response')
    if not rows:
        return 0
    row = rows[0]
    if (not isinstance(row, dict) or not _valid_id(row.get('user_id'))
            or row['user_id'] != user_id or type(row.get('is_active')) is not bool
            or type(row.get('discount_percent')) is not int
            or row['discount_percent'] not in (5, 7, 10, 12)
            or 'expires_at' not in row):
        raise ValueError('Invalid personal discount response')
    expires = row['expires_at']
    if expires is not None:
        if not _valid_timestamp(expires):
            raise ValueError('Invalid discount expiry')
        if datetime.fromisoformat(expires.replace('Z', '+00:00')) <= datetime.now(timezone.utc):
            return 0
    return row['discount_percent'] if row['is_active'] else 0


async def get_loyalty_statistics(user_id: int) -> dict:
    """Read customer statistics without changing financial records."""
    _require_user_id(user_id)
    result = await _rpc('get_loyalty_statistics', {'p_user_id': user_id}, timeout=15)
    if (not isinstance(result, dict) or result.get('success') is not True
            or not _valid_id(result.get('user_id')) or result['user_id'] != user_id):
        raise ValueError('Invalid loyalty statistics response')
    statistics = dict(result)
    for field in ('total_earned', 'total_spent'):
        raw = statistics.get(field)
        if not isinstance(raw, (Decimal, int, str)) or isinstance(raw, bool):
            raise ValueError('Invalid loyalty statistics amount')
        try:
            value = Decimal(str(raw))
            if (not value.is_finite() or value < 0
                    or value != value.quantize(Decimal('0.01'))):
                raise ValueError('Invalid loyalty statistics amount')
        except InvalidOperation:
            raise ValueError('Invalid loyalty statistics amount') from None
        statistics[field] = value
    for field in ('invited_friends', 'successful_referrals'):
        value = statistics.get(field)
        if type(value) is not int or not 0 <= value < 2**63:
            raise ValueError('Invalid referral count')
    if statistics['successful_referrals'] > statistics['invited_friends']:
        raise ValueError('Contradictory referral counts')
    return statistics


async def get_bonus_history(user_id: int, limit: int = 5, offset: int = 0, category: str = "all") -> dict:
    """Read one page of a user's ledger, with a lookahead for navigation."""
    _require_user_id(user_id)
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError('Invalid history limit')
    if type(offset) is not int or offset < 0:
        raise ValueError('Invalid history offset')
    if category not in ("all", "plus", "minus"):
        raise ValueError("Invalid history category")
    url, headers = get_config()
    url = url.rsplit('/', 1)[0] + '/loyalty_visible_transactions'
    params = {
        'user_id': f'eq.{user_id}',
        'select': 'id,user_id,order_id,operation_type,amount,balance_after,description,created_at',
        'order': 'created_at.desc,id.desc',
        'limit': str(limit + 1),
        'offset': str(offset),
    }
    if category != "all":
        params["amount"] = "gt.0" if category == "plus" else "lt.0"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.get(url, headers=headers, params=params, allow_redirects=False) as response:
            _check_response(response)
            rows = await response.json(loads=lambda value: json.loads(value, parse_float=Decimal))
    if not isinstance(rows, list) or len(rows) > limit + 1:
        raise ValueError('Invalid bonus history response')
    items = []
    for row in rows:
        if not isinstance(row, dict) or type(row.get('user_id')) is not int or row['user_id'] != user_id:
            raise ValueError('Invalid bonus history owner')
        if not _valid_id(row.get('id')):
            raise ValueError('Invalid bonus transaction ID')
        operation = row.get('operation_type')
        if not isinstance(operation, str) or operation not in POSITIVE_OPERATIONS | NEGATIVE_OPERATIONS:
            raise ValueError('Invalid bonus operation type')
        if not _valid_timestamp(row.get('created_at')):
            raise ValueError('Invalid bonus transaction timestamp')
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
        if (item['amount'] > 0) != (operation in POSITIVE_OPERATIONS):
            raise ValueError('Invalid bonus operation direction')
        if category != "all" and (item["amount"] > 0) != (category == "plus"):
            raise ValueError("Invalid history filter response")
        if item.get("order_id") is not None and not _valid_id(item["order_id"]):
            raise ValueError("Invalid order ID")
        items.append(item)
    return {'items': items[:limit], 'has_next': len(items) > limit,
            'has_previous': offset > 0, 'offset': offset, 'limit': limit}


async def credit_bonus(user_id: int, amount: Decimal | str | int,
                       admin_id: int, idempotency_key: str,
                       description: str = '') -> dict:
    """Manual credit only. Caller must reuse the same key on retry."""
    _require_user_id(user_id)
    _require_admin(admin_id)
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
    if not isinstance(description, str) or len(description) > 500:
        raise ValueError('Invalid description')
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
    _require_admin(admin_id)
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
    if report['is_consistent']:
        errors = ('missing_accounts', 'balance_mismatches', 'reserve_mismatches',
                  'invalid_balances', 'invalid_journal_rows', 'invalid_reservations', 'inconsistent_accounts')
        if (any(report[k] for k in errors)
                or report['total_users'] != report['total_accounts']
                or report['active_accounts'] > report['total_accounts']
                or report['total_balance'] < 0 or report['total_reserved'] < 0
                or report['total_available'] < 0
                or report['total_balance'] - report['total_reserved'] != report['total_available']
                or report['total_balance'] != report['journal_balance']
                or report['total_reserved'] != report['reservations_total']):
            raise ValueError('Contradictory reconciliation report')
    return report


class LoyaltyOutcomeUnknown(RuntimeError):
    """Credit may have committed; retry only with the original key and payload."""


def _retry_delay(headers):
    raw = (headers or {}).get('Retry-After')
    if not raw:
        return 0.5
    try:
        if raw.isascii() and raw.isdigit():
            delay = int(raw)
        else:
            stamp = parsedate_to_datetime(raw)
            if stamp.tzinfo is None:
                return 0.5
            delay = (stamp - datetime.now(timezone.utc)).total_seconds()
        return max(0.5, delay)
    except (ValueError, TypeError, OverflowError):
        return 0.5


async def _rpc(name, payload, *, timeout, mutation=False):
    url, headers = get_config()
    endpoint = url.rsplit('/', 1)[0] + '/rpc/' + name
    uncertain = False
    for attempt in range(2):
        delay = 0.5
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
                async with session.post(endpoint, headers=headers, json=payload, allow_redirects=False) as response:
                    _check_response(response)
                    return await response.json(loads=lambda value: json.loads(value, parse_float=Decimal))
        except aiohttp.ClientResponseError as exc:
            retryable = exc.status in (408, 429, 500, 502, 503, 504)
            uncertain = uncertain or retryable or 200 <= exc.status < 400
            delay = _retry_delay(exc.headers)
            if not retryable or attempt == 1 or delay > 10:
                if mutation and uncertain:
                    raise LoyaltyOutcomeUnknown('Credit outcome unknown; reuse original key') from None
                raise
        except (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, asyncio.TimeoutError, ValueError):
            uncertain = True
            if attempt == 1:
                if mutation:
                    raise LoyaltyOutcomeUnknown('Credit outcome unknown; reuse original key') from None
                raise
        await asyncio.sleep(delay)


async def set_personal_discount(user_id: int, percent: int, admin_id: int) -> int:
    """Set a permanent discount or deactivate it; admin-only application API."""
    _require_user_id(user_id)
    _require_admin(admin_id)
    if type(percent) is not int or percent not in (0, 5, 7, 10, 12):
        raise ValueError('Invalid discount')
    url, headers = get_config()
    url = url.rsplit('/', 1)[0] + '/personal_discounts'
    payload = {'admin_id': admin_id, 'is_active': bool(percent),
               'updated_at': datetime.now(timezone.utc).isoformat(), 'expires_at': None}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        if percent:
            payload.update(user_id=user_id, discount_percent=percent)
            headers['Prefer'] = 'resolution=merge-duplicates,return=minimal'
            async with session.post(url, headers=headers, params={'on_conflict':'user_id'}, json=payload, allow_redirects=False) as response:
                _check_response(response)
        else:
            headers['Prefer'] = 'return=minimal'
            async with session.patch(url, headers=headers, params={'user_id':f'eq.{user_id}'}, json=payload, allow_redirects=False) as response:
                _check_response(response)
    actual = await get_personal_discount(user_id)
    if actual != percent:
        raise RuntimeError('Discount changed concurrently')
    return actual
