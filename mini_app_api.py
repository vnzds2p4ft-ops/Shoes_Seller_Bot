"""Read-only shop API plus existing idempotent customer registration."""
import asyncio
import logging
from collections import Counter
from decimal import Decimal
from aiohttp import web
from mini_app_auth import validate_init_data
from catalog import load_catalog
from new_products import product_key
from users import register_user
from favorites import get_favorites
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
        rows = []
        for p in await load_catalog():
            b = get_brand(p)
            price = get_price(p)
            if price is None or (brand and b != brand) or (size and size not in p['sizes']):
                continue
            if q and q not in ' '.join((p['name'], p['vendor_code'], b)).casefold():
                continue
            rows.append({'product_key': product_key(p), 'name': p['name'], 'article': p['vendor_code'], 'brand': b, 'price': str(price), 'currency': 'UAH', 'sizes': p['sizes'], 'pictures': p['pictures'], 'available': True})
        return web.json_response({'items': rows[offset:offset+limit], 'total': len(rows), 'next_offset': offset+limit if offset+limit < len(rows) else None})

    async def brands(request):
        counts = Counter(get_brand(p) for p in await load_catalog() if get_price(p) is not None)
        return web.json_response({'items': [{'name': k, 'count': v} for k,v in sorted(counts.items())]})

    async def favorites(request):
        rows = await get_favorites(request['customer'].id)
        return web.json_response({'items': rows})

    app.middlewares.append(boundary)
    for method, path, handler in [('GET','/health',health),('POST','/auth/telegram',auth),('GET','/me',me),('GET','/catalog',catalog),('GET','/brands',brands),('GET','/favorites',favorites)]:
        app.router.add_route(method, PREFIX+path, handler)
    app.router.add_route('OPTIONS', PREFIX+'/{tail:.*}', lambda request: web.Response(status=204))
