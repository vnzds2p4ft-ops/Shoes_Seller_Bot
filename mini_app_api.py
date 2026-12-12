"""Read-only shop API plus existing idempotent customer registration."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
import aiohttp
import logging
import time
from collections import Counter
from decimal import Decimal
from aiohttp import web
from mini_app_auth import validate_init_data
from catalog import load_catalog
from new_products import product_key
from users import register_user
from favorites import get_favorites, add_favorite, remove_favorite
from loyalty import get_loyalty_account, get_personal_discount
from checkout import get_price

ORIGIN = 'https://shoesseller-mini-app.onrender.com'
PREFIX = '/api/v1'


def setup_mini_app_api(app, token, get_brand, bot=None):
    cached_source = None
    cached_rows = []
    home_cache = None
    home_expiry = 0.0
    async def catalog_rows():
        nonlocal cached_source, cached_rows
        products = await load_catalog()
        if products is not cached_source:
            rows = []
            for p in products:
                price = get_price(p)
                if price is None:
                    continue
                rows.append({'product_key':product_key(p),'name':p['name'],'article':p['vendor_code'],'brand':get_brand(p),'price':str(price),'currency':'UAH','sizes':p['sizes'],'pictures':p['pictures'],'available':True,'gender':p.get('gender'),'season':p.get('season')})
            cached_source, cached_rows = products, rows
        return cached_rows

    def error(status, code):
        return web.json_response({'error': code}, status=status)

    @web.middleware
    async def boundary(request, handler):
        if not request.path.startswith(PREFIX + '/'):
            return await handler(request)
        origin = request.headers.get('Origin')
        if origin and origin != ORIGIN:
            return error(403, 'origin_denied')
        try:
            if request.method == 'OPTIONS':
                response = web.Response(status=204)
            else:
                if request.path != PREFIX + '/health' and not (request.method in ('GET','HEAD') and request.path.startswith(PREFIX + '/smart-store/image/')):
                    auth = request.headers.get('Authorization', '')
                    if not auth.startswith('tma '):
                        raise PermissionError
                    try:
                        request['customer'] = validate_init_data(auth[4:], token)
                    except (ValueError, TypeError, UnicodeError, OverflowError):
                        raise PermissionError from None
                response = await handler(request)
        except PermissionError:
            response = error(401, 'invalid_or_expired_telegram_data')
        except web.HTTPException as exc:
            response = error(exc.status, 'http_error')
        except Exception:
            logging.warning('Mini App API request failed: %s', request.method)
            response = error(503, 'temporarily_unavailable')
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Vary'] = 'Origin'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        if origin == ORIGIN:
            response.headers['Access-Control-Allow-Origin'] = ORIGIN
            response.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
            response.headers['Access-Control-Allow-Headers'] = 'Authorization, Content-Type'
        return response

    def identity(user):
        return {'id': str(user.id), 'first_name': user.first_name, 'last_name': user.last_name, 'username': user.username, 'photo_url': user.photo_url}

    async def health(request):
        return web.json_response({'status': 'ok', 'version': '1', 'release': '1.2.0-marketing-pilot'})

    async def auth(request):
        user = request['customer']
        if not await register_user(user):
            return error(503, 'registration_unavailable')
        return web.json_response({'user': identity(user)})

    async def me(request):
        user = request['customer']
        account, discount = await asyncio.gather(get_loyalty_account(user.id), get_personal_discount(user.id))
        if account is None:
            return error(409, 'registration_required')
        return web.json_response({'user': identity(user), 'loyalty': {k: str(account[k]) for k in ('balance','reserved_balance','available_balance')}, 'loyalty_active': account['is_active'], 'personal_discount_percent': discount})

    async def catalog(request):
        try:
            offset = int(request.query.get('offset', '0'))
            limit = int(request.query.get('limit', '20'))
            if not 0 <= offset <= 100000 or not 1 <= limit <= 100:
                raise ValueError
        except ValueError:
            return error(400, 'invalid_pagination')
        q = request.query.get('q', '').strip().casefold()
        brand = request.query.get('brand', '')
        size = request.query.get('size', '')
        if max(len(q), len(brand), len(size)) > 200:
            return error(400, 'invalid_filter')
        try:
            low = Decimal(request.query.get('min_price') or '0')
            high = Decimal(request.query.get('max_price') or '1000000')
            if not low.is_finite() or not high.is_finite() or not 0 <= low <= high <= 1000000:
                raise ValueError
        except (ValueError, ArithmeticError):
            return error(400, 'invalid_price')
        sort = request.query.get('sort', 'default')
        if sort not in ('default', 'price_asc', 'price_desc'):
            return error(400, 'invalid_sort')
        gender = request.query.get('gender', '')
        season = request.query.get('season', '')
        from smart_store import GENDERS, SEASONS, CatalogIndex, catalog_tags
        if (gender and gender not in GENDERS) or (season and season not in SEASONS):
            return error(400, 'invalid_classification')
        source = await catalog_rows()
        if gender or season:
            source = CatalogIndex(source, await catalog_tags()).rows
        rows = []
        for row in source:
            if (gender and row.get('gender') != gender) or (season and row.get('season') != season):
                continue
            if (brand and row['brand'] != brand) or (size and size not in row['sizes']):
                continue
            if not low <= Decimal(row['price']) <= high:
                continue
            if q and not all(word in ' '.join((row['name'], row['article'], row['brand'])).casefold() for word in q.split()):
                continue
            rows.append(row)
        if sort != 'default':
            rows.sort(key=lambda r: (Decimal(r['price']) * (-1 if sort == 'price_desc' else 1), r['product_key']))
        return web.json_response({'items': rows[offset:offset+limit], 'total': len(rows), 'next_offset': offset+limit if offset+limit < len(rows) else None})

    async def home(request):
        nonlocal home_cache, home_expiry
        if home_cache is not None and time.monotonic() < home_expiry:
            return web.json_response(home_cache)
        rows = await catalog_rows()
        recent = []
        history_available = True
        try:
            url = os.environ['SUPABASE_URL'].rstrip('/') + '/rest/v1/products_history'
            key = os.environ['SUPABASE_KEY']
            cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
            by_key = {r['product_key']: r for r in rows}
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), headers={'apikey': key, 'Authorization': 'Bearer ' + key}) as session:
                offset = 0
                while len(recent) < 8:
                    async with session.get(url, params={'select':'product_key,first_seen','is_baseline':'eq.false','first_seen':'gte.'+cutoff,'order':'first_seen.desc,product_key.asc','limit':'100','offset':str(offset)}) as response:
                        response.raise_for_status()
                        batch = await response.json()
                    for h in batch:
                        if h['product_key'] in by_key:
                            recent.append(by_key[h['product_key']])
                    if len(batch) < 100:
                        break
                    offset += len(batch)
        except Exception:
            history_available = False
            logging.warning('Mini App home history unavailable')
        result = {'new_items': recent[:8], 'featured': rows[:8], 'history_available': history_available, 'total': len(rows)}
        if history_available:
            home_cache, home_expiry = result, time.monotonic() + 45
        return web.json_response(result)

    async def product_detail(request):
        key = request.query.get('key', '')
        price_hint = request.query.get('price', '')
        if not key or len(key) > 300 or len(price_hint) > 40:
            return error(400, 'invalid_product')
        products = await load_catalog()
        matches = [p for p in products if product_key(p) == key and get_price(p) is not None]
        if price_hint:
            matches = [p for p in matches if str(get_price(p)) == price_hint]
        if not matches:
            return error(404, 'product_unavailable')
        if len(matches) != 1:
            return error(409, 'ambiguous_product')
        p = matches[0]
        def row(x):
            return {'product_key': product_key(x), 'name': x['name'], 'article': x['vendor_code'], 'brand': get_brand(x), 'price': str(get_price(x)), 'sizes': x['sizes'], 'pictures': x['pictures'], 'available': True}
        manager = os.getenv('MANAGER_USERNAME', '').strip().lstrip('@')
        import re
        if not re.fullmatch(r'[A-Za-z0-9_]{5,32}', manager):
            manager = ''
        similar = [row(x) for x in products if product_key(x) != key and get_brand(x) == get_brand(p) and get_price(x) is not None][:6]
        return web.json_response({'product': row(p), 'description': str(p.get('description') or '')[:20000], 'similar': similar, 'manager': manager})

    async def brands(request):
        counts = Counter(row['brand'] for row in await catalog_rows())
        return web.json_response({'items': [{'name': k, 'count': v} for k,v in sorted(counts.items())]})

    async def favorites(request):
        rows = await get_favorites(request['customer'].id)
        if request.query.get('details') == '1' and rows:
            # Resolve against the same catalog used by cart validation. Do not
            # substitute a different offer when a saved key is ambiguous.
            wanted = {r['product_key'] for r in rows}
            offers = {}
            for p in await catalog_rows():
                key = p['product_key']
                if key in wanted:
                    offers.setdefault(key, []).append(p)
            rows = [{**r, 'product': offers[r['product_key']][0]
                     if len(offers.get(r['product_key'], [])) == 1 else None}
                    for r in rows]
        return web.json_response({'items': rows})

    async def favorite_write(request):
        key = request.query.get('key', '')
        action = request.query.get('action', '')
        if not key or len(key) > 300 or action not in ('add', 'remove'):
            return error(400, 'invalid_favorite')
        uid = request['customer'].id
        if action == 'add':
            product = next((p for p in await load_catalog() if product_key(p) == key), None)
            if product is None:
                return error(404, 'product_unavailable')
            await add_favorite(uid, product)
        else:
            await remove_favorite(uid, key)
        return web.json_response({'items': await get_favorites(uid)})

    async def cart(request):
        uid = request['customer'].id
        url = os.environ['SUPABASE_URL'].rstrip('/') + '/rest/v1/mini_app_cart'
        secret = os.environ['SUPABASE_KEY']
        headers = {'apikey': secret, 'Authorization': 'Bearer ' + secret, 'Prefer': 'return=representation'}
        scope = {'user_id': 'eq.' + str(uid)}
        products = {}
        for p in await load_catalog():
            products.setdefault(product_key(p), []).append(p)
        def resolve(key):
            matches = products.get(key, [])
            return matches[0] if len(matches) == 1 else None
        async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as session:
            async def db(method, params, body=None, extra=None):
                async with session.request(method, url, params=params, json=body, headers=extra) as response:
                    response.raise_for_status()
                    return await response.json()
            if request.method == 'POST':
                q = request.query
                action = q.get('action', '')
                key, size = q.get('key', ''), q.get('size', '')
                if action == 'clear':
                    await db('DELETE', scope)
                elif action == 'add':
                    p = resolve(key)
                    if not p or size not in p['sizes'] or get_price(p) is None:
                        return error(409, 'product_or_size_unavailable')
                    # Atomic increment is implemented by the database RPC.
                    rpc = os.environ['SUPABASE_URL'].rstrip('/') + '/rest/v1/rpc/mini_app_cart_add'
                    async with session.post(rpc, json={'p_user_id': uid, 'p_product_key': key, 'p_size': size, 'p_only': q.get('only') == 'true'}) as response:
                        if response.status == 400:
                            return error(409, 'cart_limit_or_conflict')
                        response.raise_for_status()
                elif action in ('update', 'remove', 'move'):
                    item_id = q.get('id', '')
                    if not item_id.isdigit() or len(item_id) > 18:
                        return error(400, 'invalid_cart_item')
                    target = {**scope, 'id': 'eq.' + item_id}
                    rows = await db('GET', target)
                    if not rows:
                        return error(404, 'cart_item_not_found')
                    row = rows[0]
                    if action == 'move':
                        p = resolve(row['product_key'])
                        if not p:
                            return error(409, 'product_unavailable')
                        await add_favorite(uid, p)
                        if not any(f['product_key'] == row['product_key'] for f in await get_favorites(uid)):
                            return error(503, 'favorite_unavailable')
                    if action in ('remove', 'move'):
                        await db('DELETE', target)
                    else:
                        patch = {'updated_at': datetime.now(timezone.utc).isoformat()}
                        if 'quantity' in q:
                            try:
                                quantity = int(q['quantity'])
                                if not 1 <= quantity <= 10: raise ValueError
                            except ValueError:
                                return error(400, 'invalid_quantity')
                            patch['quantity'] = quantity
                        if 'selected' in q:
                            if q['selected'] not in ('true', 'false'):
                                return error(400, 'invalid_selection')
                            patch['selected'] = q['selected'] == 'true'
                        if 'new_size' in q:
                            p = resolve(row['product_key'])
                            if not p or q['new_size'] not in p['sizes']:
                                return error(409, 'size_unavailable')
                            patch['size'] = q['new_size']
                        try:
                            await db('PATCH', target, patch)
                        except aiohttp.ClientResponseError as exc:
                            if exc.status == 409: return error(409, 'cart_size_already_exists')
                            raise
                else:
                    return error(400, 'invalid_cart_action')
            rows = await db('GET', {**scope, 'order': 'id.asc', 'limit': '1000'})
        result = []
        total = Decimal(0)
        for row in rows:
            p = resolve(row['product_key'])
            price = get_price(p) if p else None
            available = price is not None and row['size'] in p['sizes'] and row['quantity'] <= p.get('size_stock', {}).get(row['size'], 0)
            product = {'product_key': row['product_key'], 'name': p['name'], 'article': p['vendor_code'], 'brand': get_brand(p), 'price': str(price), 'sizes': p['sizes'], 'pictures': p['pictures'], 'available': available} if price is not None else None
            result.append({'id': str(row['id']), 'product_key': row['product_key'], 'size': row['size'], 'quantity': row['quantity'], 'selected': row['selected'], 'available': available, 'product': product})
            if available and row['selected']:
                total += Decimal(str(price)) * row['quantity']
        return web.json_response({'items': result, 'total': str(total)})

    from mini_app_checkout import setup_checkout
    setup_checkout(app, PREFIX, token, bot)
    from mini_app_profile import setup_profile
    setup_profile(app, PREFIX, bot)
    from mini_app_club import setup_club
    setup_club(app, PREFIX, bot)
    from mini_app_orders import setup_orders
    setup_orders(app, PREFIX, get_brand)
    from smart_store import setup_smart_store
    setup_smart_store(app, PREFIX, catalog_rows)
    from smart_marketing import setup_marketing
    setup_marketing(app, PREFIX)
    app.middlewares.append(boundary)
    for method, path, handler in [('GET','/cart',cart),('POST','/cart',cart),('GET','/health',health),('POST','/auth/telegram',auth),('GET','/me',me),('GET','/catalog',catalog),('GET','/home',home),('GET','/product',product_detail),('GET','/brands',brands),('GET','/favorites',favorites),('POST','/favorites',favorite_write)]:
        app.router.add_route(method, PREFIX+path, handler)
    app.router.add_route('OPTIONS', PREFIX+'/{tail:.*}', lambda request: web.Response(status=204))
