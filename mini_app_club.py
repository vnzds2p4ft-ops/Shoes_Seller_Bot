"""Read-only SHOESSELLER CLUB API. All customer IDs come from Telegram middleware."""
import asyncio
import os
import re
from decimal import Decimal
from urllib.parse import urlencode
from aiohttp import web
from loyalty import (get_loyalty_account, get_loyalty_statistics,
                     get_bonus_history, get_personal_discount)
from loyalty_cabinet import RULES
from mini_app_profile import db

PAGE_SIZE = 20
REFERRAL_OPERATIONS = ('referral_inviter', 'referral_invited', 'referral_reversal')


def money(value):
    amount = Decimal(str(value))
    if not amount.is_finite() or amount != amount.quantize(Decimal('0.01')):
        raise ValueError('invalid_money')
    return format(amount, '.2f')


def identifier(value):
    return None if value is None else str(value)


def transaction(row):
    # Never expose user/admin identifiers, internal descriptions or idempotency keys.
    return {'id': identifier(row['id']), 'order_id': identifier(row.get('order_id')),
            'operation_type': row['operation_type'], 'amount': money(row['amount']),
            'balance_after': money(row['balance_after']), 'created_at': row['created_at']}


def pagination(request):
    raw = request.query.get('offset', '0')
    if not re.fullmatch(r'[0-9]{1,6}', raw):
        raise web.HTTPBadRequest()
    return int(raw)


async def page(table, filters, offset, serializer):
    rows = await db(table, {**filters, 'order': 'created_at.desc,id.desc',
                            'offset': str(offset), 'limit': str(PAGE_SIZE + 1)})
    if not isinstance(rows, list) or len(rows) > PAGE_SIZE + 1:
        raise RuntimeError('invalid_page')
    return {'items': [serializer(r) for r in rows[:PAGE_SIZE]],
            'offset': offset, 'limit': PAGE_SIZE, 'has_next': len(rows) > PAGE_SIZE,
            'has_previous': offset > 0}


async def inviter_total(uid):
    """Actual gross invitation credits, not estimated from a fixed reward."""
    last = 0
    total = Decimal('0')
    while True:
        rows = await db('loyalty_visible_transactions', {
            'user_id': f'eq.{uid}', 'operation_type': 'eq.referral_inviter',
            'select': 'id,amount', 'id': f'gt.{last}', 'order': 'id.asc', 'limit': '200'})
        if not isinstance(rows, list) or len(rows) > 200:
            raise RuntimeError('invalid_referral_credits')
        for row in rows:
            next_id = int(row['id'])
            amount = Decimal(money(row['amount']))
            if next_id <= last or amount <= 0:
                raise RuntimeError('invalid_referral_credit')
            last = next_id
            total += amount
        if len(rows) < 200:
            return money(total)


def setup_club(app, prefix, bot):
    async def summary(request):
        uid = request['customer'].id
        account, stats, discount, discounts, reward = await asyncio.gather(
            get_loyalty_account(uid), get_loyalty_statistics(uid), get_personal_discount(uid),
            db('personal_discounts', {'user_id': f'eq.{uid}', 'select': 'expires_at', 'limit': '1'}),
            inviter_total(uid))
        if account is None:
            return web.json_response({'error': 'registration_required'}, status=409)
        active = account['is_active']
        loyalty_enabled = os.getenv('LOYALTY_PUBLIC_ENABLED', '0') == '1' or str(uid) in {
            x.strip() for x in os.getenv('ADMIN_IDS', '').split(',')}
        referral_enabled = os.getenv('REFERRAL_PUBLIC_ENABLED', '0') == '1'
        link = share = None
        if active and referral_enabled and bot is not None:
            try:
                me = await asyncio.wait_for(bot.get_me(), timeout=10)
                if re.fullmatch(r'[A-Za-z0-9_]{5,32}', me.username or ''):
                    link = f'https://t.me/{me.username}?start=ref_{uid}'
                    share = 'https://t.me/share/url?' + urlencode({'url': link, 'text': 'Приєднуйся до SHOESSELLER! Отримай 50 бонусів після першого виконаного замовлення.'})
            except Exception:
                # Keep the financial cabinet available if Telegram getMe fails.
                pass
        return web.json_response({
            'loyalty': {k: money(account[k]) for k in ('balance', 'reserved_balance', 'available_balance')},
            'loyalty_active': active, 'loyalty_enabled': loyalty_enabled,
            'personal_discount_percent': discount,
            'discount_expires_at': discounts[0]['expires_at'] if discount and discounts else None,
            'cashback_rate': 2 if active and loyalty_enabled and not discount else 0,
            'statistics': {'total_earned': money(stats['total_earned']), 'total_spent': money(stats['total_spent']),
                           'invited_friends': stats['invited_friends'], 'successful_referrals': stats['successful_referrals'],
                           'referral_rewards_gross': reward},
            'referral_enabled': referral_enabled, 'referral_link': link, 'share_url': share,
            'rules': RULES})

    async def history(request):
        uid = request['customer'].id
        offset = pagination(request)
        category = request.query.get('category', 'all')
        if category not in ('all', 'plus', 'minus'):
            raise web.HTTPBadRequest()
        result = await get_bonus_history(uid, PAGE_SIZE, offset, category)
        return web.json_response({**result, 'items': [transaction(r) for r in result['items']]})

    async def reservations(request):
        uid = request['customer'].id
        def serialize(row):
            return {'id': identifier(row['id']), 'order_id': identifier(row['order_id']),
                    'amount': money(row['amount']), 'status': row['status'],
                    'created_at': row['created_at'], 'updated_at': row['updated_at']}
        return web.json_response(await page('bonus_reservations', {
            'user_id': f'eq.{uid}', 'select': 'id,order_id,amount,status,created_at,updated_at'},
            pagination(request), serialize))

    async def referrals(request):
        uid = request['customer'].id
        def serialize(row):
            # No invitee Telegram ID, username or other personal data is exposed.
            return {'id': identifier(row['id']), 'status': row['status'],
                    'reward_amount': money(row['referrer_reward']) if row['rewarded_at'] else '0.00',
                    'created_at': row['created_at'], 'rewarded_at': row['rewarded_at']}
        return web.json_response(await page('referrals', {
            'referrer_id': f'eq.{uid}', 'select': 'id,status,referrer_reward,created_at,rewarded_at'},
            pagination(request), serialize))

    async def referral_history(request):
        uid = request['customer'].id
        return web.json_response(await page('loyalty_visible_transactions', {
            'user_id': f'eq.{uid}', 'operation_type': 'in.(' + ','.join(REFERRAL_OPERATIONS) + ')',
            'select': 'id,order_id,operation_type,amount,balance_after,created_at'},
            pagination(request), transaction))

    for path, handler in (('/club', summary), ('/club/history', history),
                          ('/club/reservations', reservations), ('/club/referrals', referrals),
                          ('/club/referral-history', referral_history)):
        app.router.add_get(prefix + path, handler)
