"""Customer-owned order history; no payment, tracking or loyalty mutations."""
import asyncio
import os
import re
from decimal import Decimal
from aiohttp import web
from mini_app_profile import db
from catalog import load_catalog
from new_products import product_key
from checkout import get_price

PAGE = 20
SUMMARY = ('id,product_key,product_name,article,photo_url,size,price,original_price,final_price,'
           'status,created_at,np_ttn,np_status_code,np_status_text,np_checked_at,np_shipped_at,'
           'np_arrived_at,np_delivered_at,np_return_status,np_return_ttn,np_return_status_code,'
           'np_return_status_text,np_return_detected_at,np_return_checked_at,np_returned_at')
DETAIL = SUMMARY + (',customer_name,phone,city,warehouse,payment_method,payment_status,paid_amount,'
                    'paid_at,personal_discount_percent,personal_discount_amount,bonus_used,total_discount,'
                    'promo_id,promo_discount_amount,cashback_rate,cashback_amount,cashback_awarded')
MONEY = ('price','original_price','final_price','paid_amount','personal_discount_amount',
         'bonus_used','total_discount','promo_discount_amount','cashback_amount')
FILTERS = {'all': None, 'active': 'in.(new,accepted,shipped)',
           'completed': 'eq.completed', 'cancelled': 'eq.cancelled'}
SNAPSHOT_KEYS = ('status','np_ttn','np_status_code','np_status_text','np_checked_at','np_shipped_at',
                 'np_arrived_at','np_delivered_at','np_return_status','np_return_ttn','np_return_detected_at',
                 'np_return_status_code','np_return_status_text','np_return_checked_at','np_returned_at')


def money(v):
    if v is None:
        return None
    d = Decimal(str(v))
    if not d.is_finite():
        raise ValueError('invalid_money')
    return format(d, '.2f')


def tracking_url(ttn):
    return 'https://novaposhta.ua/tracking/?cargo_number=' + ttn if isinstance(ttn, str) and re.fullmatch(r'[0-9]{14}', ttn) else None


def order_json(row, detail=False):
    result = {k: row.get(k) for k in (DETAIL if detail else SUMMARY).split(',') if k != 'promo_id'}
    result['id'] = str(row['id'])
    for k in MONEY:
        if k in result:
            result[k] = money(result[k])
    result['total'] = money(row['final_price'] if row.get('final_price') is not None else row['price'])
    result['tracking_url'] = tracking_url(row.get('np_ttn'))
    result['return_tracking_url'] = tracking_url(row.get('np_return_ttn'))
    if detail:
        # A cancelled order has no current amount due; never infer that money was refunded.
        result['remaining_amount'] = None if row['status'] == 'cancelled' else money(max(Decimal(0), Decimal(result['total']) - Decimal(result['paid_amount'])))
        result['cashback_expected'] = money(row['cashback_amount']) if row['status'] in ('new','accepted','shipped') and not row['cashback_awarded'] and row.get('np_return_status') in (None,'none') else '0.00'
        result['cashback_awarded_amount'] = money(row['cashback_amount']) if row['cashback_awarded'] else '0.00'
    return result


def offset_of(request):
    raw = request.query.get('offset', '0')
    if not re.fullmatch(r'[0-9]{1,6}', raw):
        raise web.HTTPBadRequest()
    return int(raw)


def oid_of(request):
    raw = request.match_info['order_id']
    if not re.fullmatch(r'[1-9][0-9]{0,18}', raw) or int(raw) > 9223372036854775807:
        raise web.HTTPBadRequest()
    return raw


def search_filter(q):
    # Quote the complete PostgREST logic value; user input cannot add a filter.
    q = q.strip()
    if len(q) > 100 or any(ord(c) < 32 or ord(c) == 127 for c in q):
        raise web.HTTPBadRequest()
    if not q:
        return None
    number = q.removeprefix('#').removeprefix('№').strip()
    if re.fullmatch(r'[0-9]{1,19}', number) and int(number) <= 9223372036854775807:
        return f'(id.eq.{int(number)},product_name.ilike."*{number}*")'
    # Literal search; wildcard and escape characters are escaped for LIKE.
    literal = ''.join('\\' + c if c in '\\%_*' else c for c in q)
    # PostgREST translates * into %; reject literal * rather than silently broadening.
    if '*' in q:
        raise web.HTTPBadRequest()
    quoted = ('%' + literal + '%').replace('\\','\\\\').replace('"','\\"')
    return '(product_name.ilike."' + quoted + '")'


async def owned(request, fields=DETAIL):
    rows = await db('orders', {'user_id': f'eq.{request["customer"].id}', 'id': 'eq.' + oid_of(request),
                                'select': fields, 'limit': '1'})
    if not rows:
        raise web.HTTPNotFound()
    return rows[0]


def page_json(rows, offset, serialize):
    if not isinstance(rows, list) or len(rows) > PAGE + 1:
        raise RuntimeError('invalid_page')
    return {'items': [serialize(r) for r in rows[:PAGE]], 'offset': offset,
            'next_offset': offset + PAGE if len(rows) > PAGE else None, 'has_next': len(rows) > PAGE}


def event_json(row):
    return {**{k: row.get(k) for k in ('ttn','event_type','status_code','status_text','created_at')}, 'id': str(row['id'])}


def archive_json(row):
    result = {k: row.get(k) for k in ('original_ttn','return_ttn','new_ttn','archived_at')}
    snap = row.get('delivery_snapshot')
    result['delivery_snapshot'] = {k: snap[k] for k in SNAPSHOT_KEYS if k in snap} if isinstance(snap, dict) else {}
    result['id'] = str(row['id'])
    return result


def setup_orders(app, prefix, get_brand):
    async def listing(request):
        offset = offset_of(request)
        category = request.query.get('status', 'all')
        if category not in FILTERS:
            raise web.HTTPBadRequest()
        params = {'user_id': f'eq.{request["customer"].id}', 'select': SUMMARY,
                  'order': 'created_at.desc,id.desc','offset': str(offset), 'limit': str(PAGE+1)}
        if FILTERS[category]:
            params['status'] = FILTERS[category]
        query = search_filter(request.query.get('q',''))
        if query:
            params['or'] = query
        return web.json_response(page_json(await db('orders', params), offset, order_json))

    async def detail(request):
        row = await owned(request)
        result = order_json(row, True)
        manager = os.getenv('MANAGER_USERNAME','').strip().lstrip('@')
        result['manager'] = manager if re.fullmatch(r'[A-Za-z0-9_]{5,32}', manager) else ''
        # promo_codes contains current code text, not an immutable historical snapshot.
        result['promo_code'] = None
        if row.get('promo_id') is not None and Decimal(result['promo_discount_amount']) > 0:
            codes = await db('promo_codes', {'id': 'eq.' + str(int(row['promo_id'])), 'select': 'code','limit':'1'})
            if codes:
                result['promo_code'] = codes[0]['code']
        return web.json_response({'order': result})

    async def history(request):
        row = await owned(request, 'id')
        offset = offset_of(request)
        kind = request.query.get('kind','delivery')
        config = {'delivery': ('np_delivery_history','id,ttn,event_type,status_code,status_text,created_at','created_at',event_json),
                  'returns': ('np_return_events','id,ttn,event_type,status_code,status_text,created_at','created_at',event_json),
                  'archive': ('np_return_archive','id,original_ttn,return_ttn,new_ttn,delivery_snapshot,archived_at','archived_at',archive_json)}
        if kind not in config:
            raise web.HTTPBadRequest()
        table, fields, date, serializer = config[kind]
        rows = await db(table, {'order_id': 'eq.'+str(row['id']), 'select': fields,
                                'order': date+'.desc,id.desc','offset':str(offset),'limit':str(PAGE+1)})
        return web.json_response(page_json(rows, offset, serializer))

    async def repeat(request):
        # Read-only quote: the existing cart API rechecks availability on add.
        row = await owned(request, 'id,product_key,article,size,price,original_price')
        matches = [p for p in await load_catalog() if product_key(p) == row['product_key'] and get_price(p) is not None]
        if len(matches) != 1:
            return web.json_response({'error': 'product_unavailable' if not matches else 'ambiguous_product'},status=409)
        p = matches[0]
        price = money(get_price(p))
        previous = money(row['original_price'] if row.get('original_price') is not None else row['price'])
        product = {'product_key': product_key(p),'name':p['name'],'article':p['vendor_code'],
                   'brand':get_brand(p),'price':price,'currency':'UAH','sizes':p['sizes'],'pictures':p['pictures'],'available':True}
        return web.json_response({'product': product, 'size': row['size'], 'size_available': row['size'] in p['sizes'],
                                  'previous_price':previous,'price_changed':price != previous})

    for path, handler in (('/orders', listing),('/orders/{order_id}',detail),
                          ('/orders/{order_id}/history',history),('/orders/{order_id}/repeat',repeat)):
        app.router.add_get(prefix+path,handler)
