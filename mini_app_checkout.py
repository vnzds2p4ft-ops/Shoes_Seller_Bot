"""Authenticated checkout endpoints. All monetary writes use the installed group RPC."""
import os, re, json, logging, asyncio, hashlib, hmac, base64, time
from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN
from uuid import uuid4
import aiohttp
from aiohttp import web
from catalog import load_catalog
from new_products import product_key
from checkout import get_price, get_article, calculate_quote, ADMIN_IDS
from loyalty import get_loyalty_account, get_personal_discount, _rpc
from promocodes import validate_promo
from nova_poshta import cities, warehouses, ref
from orders import get_order, save_admin_messages
from order_admin import admin_keyboard

PAYMENTS = {'cash':'Післяплата','partial':'Післяплата з передоплатою','full':'Повна оплата'}
CENT = Decimal('.01')

def money(v):
    d = Decimal(str(v))
    if not d.is_finite() or d < 0 or d > 10000000 or d != d.quantize(CENT):
        raise ValueError('invalid_amount')
    return d

def allocate(amount, prices, caps):
    """Capped proportional allocation, exact cents, stable tie breaking."""
    if amount > sum(caps): raise ValueError('bonus_limit')
    result = [Decimal(0)] * len(prices)
    remaining = amount
    while remaining:
        active = [i for i in range(len(prices)) if result[i] < caps[i]]
        weight = sum(prices[i] for i in active)
        if not active or not weight: raise ValueError('bonus_limit')
        shares = [(i, remaining * prices[i] / weight) for i in active]
        spent = Decimal(0)
        for i, share in shares:
            add = min(caps[i]-result[i], share.quantize(CENT, rounding=ROUND_DOWN))
            result[i] += add; spent += add
        remaining -= spent
        if not spent:
            for i, _ in sorted(shares, key=lambda x: -x[1]):
                if remaining and result[i] < caps[i]:
                    result[i] += CENT; remaining -= CENT
    return result

async def db(table, params):
    url = os.environ['SUPABASE_URL'].rstrip('/') + '/rest/v1/' + table
    key = os.environ['SUPABASE_KEY']
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), headers={'apikey':key,'Authorization':'Bearer '+key}) as s:
        async with s.get(url, params=params, allow_redirects=False) as r:
            r.raise_for_status(); return await r.json()

async def selected(uid):
    return await db('mini_app_cart', {'user_id':f'eq.{uid}','selected':'eq.true','order':'id.asc','limit':'101'})

async def resolve(rows):
    products = {}
    for p in await load_catalog(force=True): products.setdefault(product_key(p), []).append(p)
    units=[]
    for r in rows:
        matches=products.get(r['product_key'],[])
        if len(matches)!=1: raise ValueError('product_unavailable')
        p=matches[0]; price=get_price(p)
        if price is None or r['size'] not in p['sizes'] or r['quantity']>p.get('size_stock',{}).get(r['size'],0): raise ValueError('stock_changed')
        for _ in range(r['quantity']): units.append((r,p,money(price)))
    if not 1<=len(units)<=100: raise ValueError('invalid_cart_size')
    return units

def clean(v, limit):
    if not isinstance(v,str) or not v.strip() or len(v)>limit: raise ValueError('invalid_contact')
    return ' '.join(v.split())

def setup_checkout(app, prefix, token, bot=None):
    secret=hmac.digest(token.encode(),b'shoesseller-checkout-v07','sha256')
    def sign(payload):
        raw=base64.urlsafe_b64encode(json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()).decode()
        return raw+'.'+hmac.new(secret,raw.encode(),hashlib.sha256).hexdigest()
    def verify(value,uid):
        if not isinstance(value,str) or len(value)>300000: raise ValueError('invalid_quote')
        raw,sig=value.split('.',1)
        if not hmac.compare_digest(hmac.new(secret,raw.encode(),hashlib.sha256).hexdigest(),sig): raise ValueError('invalid_quote')
        p=json.loads(base64.urlsafe_b64decode(raw));
        if p['uid']!=uid: raise ValueError('invalid_quote')
        return p
    def endpoint(fn):
        async def wrapped(req):
            try: return web.json_response(await fn(req))
            except ValueError as e: return web.json_response({'error':str(e) if re.fullmatch('[a-z_]{1,50}',str(e)) else 'invalid_request'},status=409)
            except aiohttp.ClientResponseError as e:
                if e.status in (400,409,422): return web.json_response({'error':'checkout_conflict'},status=409)
                raise
        return wrapped
    async def city_search(req):
        return {'items':await cities(clean(req.query.get('q'),100))}
    async def warehouse_search(req):
        city=ref(req.query.get('city_ref')); number=req.query.get('number',''); kind=req.query.get('kind','branch')
        if not city or not re.fullmatch(r'[0-9]{1,8}',number) or kind not in ('branch','locker'): raise ValueError('invalid_delivery')
        return {'items':await warehouses(city,number,kind)}
    async def contacts(req):
        from mini_app_profile import saved_contact
        return {'contact':await saved_contact(req['customer'].id),'payments':PAYMENTS}
    async def quote(req):
        user=req['customer']; uid=user.id; b=await req.json()
        if not isinstance(b,dict): raise ValueError('invalid_request')
        from admin_web_settings import checkout_allowed
        if not await checkout_allowed(): raise ValueError('checkout_paused')
        if not ADMIN_IDS: raise ValueError('checkout_unavailable')
        name=clean(b.get('customer_name'),100); phone=clean(b.get('phone'),30)
        phone=re.sub(r'[ ()-]','',phone)
        if not re.fullmatch(r'(?:\+38|38)?0\d{9}',phone): raise ValueError('invalid_phone')
        phone='+38'+phone[-10:]
        city=ref(b.get('city_ref')); wh=ref(b.get('warehouse_ref')); kind=b.get('kind','branch'); number=str(b.get('warehouse_number',''))
        if not city or not wh or kind not in ('branch','locker') or not re.fullmatch(r'\d{1,8}',number): raise ValueError('invalid_delivery')
        city_rows=await cities(clean(b.get('city_query'),100)); city_name=next((x['name'] for x in city_rows if x['ref']==city),None)
        wh_rows=await warehouses(city,number,kind); wh_name=next((x['name'] for x in wh_rows if x['ref']==wh),None)
        if not city_name or not wh_name: raise ValueError('invalid_delivery')
        payment=PAYMENTS.get(b.get('payment')); comment=b.get('comment','')
        if not payment or not isinstance(comment,str) or len(comment)>500 or b.get('consent') is not True: raise ValueError('invalid_checkout')
        units=await resolve(await selected(uid)); account,discount=await asyncio.gather(get_loyalty_account(uid),get_personal_discount(uid))
        if not account or not account['is_active']: raise ValueError('loyalty_unavailable')
        bonus=money(b.get('bonus',0)); promo=b.get('promo_code') or None; promo_index=None; promo_amount=Decimal(0)
        if bonus and uid not in ADMIN_IDS and os.getenv('LOYALTY_PUBLIC_ENABLED','0')!='1': raise ValueError('bonus_disabled')
        if promo:
            if discount or (uid not in ADMIN_IDS and os.getenv('PROMO_PUBLIC_ENABLED','0')!='1'): raise ValueError('promo_unavailable')
            row=await validate_promo(uid,promo); promo=row['code']; promo_amount=money(row['discount_amount'])
            eligible=[i for i,(_,_,p) in enumerate(units) if p>=promo_amount]
            if not eligible: raise ValueError('promo_unavailable')
            promo_index=max(eligible,key=lambda i:units[i][2])
        prices=[u[2] for u in units]; caps=[Decimal(0) if i==promo_index else max(Decimal(0),min(Decimal(500),p)-min(Decimal(500),(p*discount/100).quantize(CENT,rounding=ROUND_HALF_UP))) for i,p in enumerate(prices)]
        maximum=min(sum(caps),account['available_balance'])
        if bonus>maximum: raise ValueError('bonus_limit')
        bonuses=allocate(bonus,prices,caps); items=[]; totals=[]
        for i,(r,p,price) in enumerate(units):
            q=await calculate_quote(price,discount,bonuses[i],promo_amount if i==promo_index else Decimal(0))
            order={'user_id':uid,'username':user.username,'product_key':r['product_key'],'product_name':p['name'],'article':get_article(p),'photo_url':next(iter(p['pictures']),None),'price':str(price),'size':r['size'],'customer_name':name,'phone':phone,'city':city_name,'warehouse':wh_name,'np_city_ref':city,'np_warehouse_ref':wh,'payment_method':payment}
            items.append({'cart_id':r['id'],'cart_updated_at':r['updated_at'],'order':order,'bonus_used':str(bonuses[i]),'expected_discount':discount,'expected_final':q['final_price'],'promo_code':promo if i==promo_index else None}); totals.append(q)
        payload={'uid':uid,'key':uuid4().hex,'expires':int(time.time())+600,'items':items,'comment':comment}
        return {'quote_token':sign(payload),'checkout_key':payload['key'],'items':totals,'max_bonus':str(maximum),'total':str(sum(Decimal(q['final_price']) for q in totals)),'cashback':str(sum(Decimal(q['cashback_amount']) for q in totals))}
    async def status(req):
        key=req.query.get('key','')
        if not re.fullmatch('[a-f0-9]{32}',key): raise ValueError('invalid_key')
        rows=await db('mini_app_checkout_groups',{'user_id':f"eq.{req['customer'].id}",'checkout_key':'eq.'+key,'select':'order_ids','limit':'1'})
        return {'order_ids':[str(x) for x in rows[0]['order_ids']] if rows else [],'found':bool(rows)}
    async def confirm(req):
        uid=req['customer'].id; b=await req.json()
        if not isinstance(b,dict): raise ValueError('invalid_request')
        p=verify(b.get('quote_token'),uid)
        existing=await db('mini_app_checkout_groups',{'user_id':f'eq.{uid}','checkout_key':'eq.'+p['key'],'select':'order_ids','limit':'1'})
        if existing: return {'order_ids':[str(x) for x in existing[0]['order_ids']],'duplicate':True}
        from admin_web_settings import checkout_allowed
        if not await checkout_allowed(): raise ValueError('checkout_paused')
        if time.time()>p['expires']: raise ValueError('quote_expired')
        units=await resolve(await selected(uid)); items=p['items']
        actual=[(r['id'],r['updated_at'],r['product_key'],r['size'],price) for r,_,price in units]
        expected=[(x['cart_id'],x['cart_updated_at'],x['order']['product_key'],x['order']['size'],Decimal(x['order']['price'])) for x in items]
        if actual!=expected: raise ValueError('cart_or_price_changed')
        result=await _rpc('mini_app_create_checkout',{'p_user_id':uid,'p_checkout_key':p['key'],'p_items':items,'p_comment':p['comment']},timeout=60,mutation=True)
        if not result.get('duplicate') and bot:
            for oid in result['order_ids']:
                try:
                    o=await get_order(oid); messages=[]
                    for admin in ADMIN_IDS:
                        try:
                            text=f"🔥 НОВЕ ЗАМОВЛЕННЯ №{oid} (Mini App)\n{o['product_name']} / {o['size']}\nДо оплати: {o.get('final_price') if o.get('final_price') is not None else o['price']} грн\n{o['customer_name']} / {o['phone']}\n{o['city']} / {o['warehouse']}\n{o['payment_method']}\nКоментар: {p['comment']}\nСтатус: 🆕 Нове"
                            sent=await bot.send_message(admin,text,parse_mode=None,reply_markup=admin_keyboard(oid))
                            messages.append({'chat_id':sent.chat.id,'message_id':sent.message_id})
                        except Exception: logging.warning('Mini App admin notification failed: %s',oid)
                    if messages: await save_admin_messages(oid,messages)
                except Exception: logging.warning('Mini App CRM notification failed: %s',oid)
            try: await bot.send_message(uid,'✅ Замовлення оформлено: '+', '.join(map(str,result['order_ids']))+'. Менеджер зв’яжеться з тобою.',parse_mode=None)
            except Exception: logging.warning('Mini App customer notification failed')
        return {**result, 'order_ids':[str(x) for x in result['order_ids']]}
    for method,path,fn in [('GET','/checkout/contacts',contacts),('GET','/checkout/cities',city_search),('GET','/checkout/warehouses',warehouse_search),('POST','/checkout/quote',quote),('POST','/checkout/confirm',confirm),('GET','/checkout/status',status)]:
        app.router.add_route(method,prefix+path,endpoint(fn))
