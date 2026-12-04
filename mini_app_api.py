"""Read-only shop API plus existing idempotent customer registration."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
import aiohttp
import logging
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


def setup_mini_app_api(app, token, get_brand):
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
                if request.path != PREFIX + '/health':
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
            logging.warning('Mini App API request failed')
            response = error(503, 'temporarily_unavailable')
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Vary'] = 'Origin'
        if origin == ORIGIN:
            response.headers['Access-Control-Allow-Origin'] = ORIGIN
            response.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
            response.headers['Access-Control-Allow-Headers'] = 'Authorization, Content-Type'
        return response

    def identity(user):
        return {'id': str(user.id), 'first_name': user.first_name, 'last_name': user.last_name, 'username': user.username, 'photo_url': user.photo_url}

    async def health(request):
        return web.json_response({'status': 'ok', 'version': '1'})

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
        rows = []
        for p in await load_catalog():
            b = get_brand(p)
            price = get_price(p)
            if price is None or (brand and b != brand) or (size and size not in p['sizes']):
                continue
            if not low <= Decimal(str(price)) <= high:
                continue
            if q and not all(word in ' '.join((p['name'], p['vendor_code'], b)).casefold() for word in q.split()):
                continue
            rows.append({'product_key': product_key(p), 'name': p['name'], 'article': p['vendor_code'], 'brand': b, 'price': str(price), 'currency': 'UAH', 'sizes': p['sizes'], 'pictures': p['pictures'], 'available': True})
        if sort != 'default':
            rows.sort(key=lambda r: (Decimal(r['price']) * (-1 if sort == 'price_desc' else 1), r['product_key']))
        return web.json_response({'items': rows[offset:offset+limit], 'total': len(rows), 'next_offset': offset+limit if offset+limit < len(rows) else None})

    async def home(request):
        products = await load_catalog()
        rows = []
        for p in products:
            price = get_price(p)
            if price is None:
                continue
            rows.append({'product_key': product_key(p), 'name': p['name'], 'article': p['vendor_code'], 'brand': get_brand(p), 'price': str(price), 'sizes': p['sizes'], 'pictures': p['pictures'], 'available': True})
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
        return web.json_response({'new_items': recent[:8], 'featured': rows[:8], 'history_available': history_available, 'total': len(rows)})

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
        counts = Counter(get_brand(p) for p in await load_catalog() if get_price(p) is not None)
        return web.json_response({'items': [{'name': k, 'count': v} for k,v in sorted(counts.items())]})

    async def favorites(request):
        rows = await get_favorites(request['customer'].id)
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

    app.middlewares.append(boundary)
    for method, path, handler in [('GET','/health',health),('POST','/auth/telegram',auth),('GET','/me',me),('GET','/catalog',catalog),('GET','/home',home),('GET','/product',product_detail),('GET','/brands',brands),('GET','/favorites',favorites),('POST','/favorites',favorite_write)]:
        app.router.add_route(method, PREFIX+path, handler)
    app.router.add_route('OPTIONS', PREFIX+'/{tail:.*}', lambda request: web.Response(status=204))
