"""Profile API. Identity is supplied exclusively by the existing Telegram middleware."""
import os, re, asyncio, logging
from datetime import datetime, timezone
from decimal import Decimal
import aiohttp
from aiohttp import web
from nova_poshta import cities, warehouses, ref
from catalog import load_catalog
from new_products import product_key
from checkout import get_price
from loyalty import get_loyalty_account, get_personal_discount

def now(): return datetime.now(timezone.utc).isoformat()

async def db(table, params=None, method='GET', body=None, upsert=False):
    key=os.environ['SUPABASE_KEY']
    headers={'apikey':key,'Authorization':'Bearer '+key,'Prefer':'return=representation'+(',resolution=merge-duplicates' if upsert else '')}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20),headers=headers) as s:
        async with s.request(method,os.environ['SUPABASE_URL'].rstrip('/')+'/rest/v1/'+table,params=params,json=body,allow_redirects=False) as r:
            r.raise_for_status()
            return await r.json() if r.status!=204 else None

def scope(uid): return {'user_id':f'eq.{uid}'}
def first(rows): return rows[0] if rows else None

def clean(v,n):
    if not isinstance(v,str) or not 1<=len(v.strip())<=n: raise ValueError('invalid_field')
    return ' '.join(v.split())

async def saved_contact(uid):
    s=scope(uid)
    c,a,o=await asyncio.gather(db('mini_app_contacts',s),db('mini_app_addresses',{**s,'is_default':'eq.true'}),db('orders',{**s,'select':'customer_name,phone,city,warehouse,np_city_ref,np_warehouse_ref,payment_method','order':'id.desc','limit':'1'}))
    result=dict(first(o) or {})
    if c: result.update({k:c[0][k] for k in ('customer_name','phone')})
    if a: result.update({k:a[0][k] for k in ('city','warehouse','np_city_ref','np_warehouse_ref')})
    return result or None

async def profile(uid):
    s=scope(uid)
    u,a,d,discount,stats,contact,addresses,settings,subs=await asyncio.gather(db('bot_users',{**s,'select':'first_seen,broadcast_subscribed'}),get_loyalty_account(uid),get_personal_discount(uid),db('personal_discounts',{**s,'select':'expires_at,is_active'}),db('rpc/mini_app_profile_stats',method='POST',body={'p_user_id':uid}),saved_contact(uid),db('mini_app_addresses',{**s,'order':'is_default.desc,id.asc'}),db('mini_app_notification_settings',s),db('mini_app_product_subscriptions',{**s,'active':'eq.true','order':'id.asc','limit':'200'}))
    if not u or a is None: raise ValueError('registration_required')
    manager=os.getenv('MANAGER_USERNAME','').strip().lstrip('@')
    return {'registered_at':u[0]['first_seen'],'loyalty':{k:str(a[k]) for k in ('balance','reserved_balance','available_balance')},'personal_discount_percent':d,'discount_expires_at':discount[0]['expires_at'] if d and discount else None,'stats':stats,'contact':contact,'addresses':addresses,'settings':{'broadcast_subscribed':u[0]['broadcast_subscribed'],'price_drop_enabled':bool(settings and settings[0]['price_drop_enabled']),'restock_enabled':bool(settings and settings[0]['restock_enabled'])},'subscriptions':subs,'manager':manager if re.fullmatch(r'[A-Za-z0-9_]{5,32}',manager) else '', 'store_info':{k:os.getenv('MINI_APP_'+k.upper(),'') for k in ('about','delivery','payment','returns')}}

def setup_profile(app,prefix,bot):
    async def handler(req):
        uid=req['customer'].id; s=scope(uid); action=req.match_info.get('action','')
        try:
            if req.method=='GET':
                result=await profile(uid); u=req['customer']; result['user']={k:getattr(u,k,None) for k in ('first_name','last_name','username','photo_url')}; result['user']['id']=str(uid)
                return web.json_response(result)
            b=await req.json()
            if not isinstance(b,dict): raise ValueError('invalid_request')
            if action=='contact':
                name=clean(b.get('customer_name'),100); phone=re.sub(r'[ ()-]','',clean(b.get('phone'),30))
                if len(name)<2 or not re.fullmatch(r'(?:\+38|38)?0\d{9}',phone): raise ValueError('invalid_contact')
                await db('mini_app_contacts',{'on_conflict':'user_id'},'POST',{'user_id':uid,'customer_name':name,'phone':'+38'+phone[-10:],'updated_at':now()},True)
            elif action=='address':
                city=ref(b.get('city_ref')); wh=ref(b.get('warehouse_ref')); number=str(b.get('warehouse_number','')); kind=b.get('kind')
                if not city or not wh or not re.fullmatch(r'\d{1,8}',number) or kind not in ('branch','locker'): raise ValueError('invalid_address')
                cs,ws=await asyncio.gather(cities(clean(b.get('city_query'),100)),warehouses(city,number,kind))
                cn=next((x['name'] for x in cs if x['ref']==city),None); wn=next((x['name'] for x in ws if x['ref']==wh),None)
                if not cn or not wn: raise ValueError('invalid_address')
                label=b.get('label','')
                if not isinstance(label,str) or len(label)>80: raise ValueError('invalid_label')
                rows=await db('mini_app_addresses',{**s,'limit':'51'})
                if len(rows)>=50 and not any(x['np_city_ref']==city and x['np_warehouse_ref']==wh for x in rows): raise ValueError('address_limit')
                saved=await db('mini_app_addresses',{'on_conflict':'user_id,np_city_ref,np_warehouse_ref'},'POST',{'user_id':uid,'city':cn,'warehouse':wn,'np_city_ref':city,'np_warehouse_ref':wh,'label':label.strip(),'updated_at':now()},True)
                if b.get('is_default') is True or not rows: await db('rpc/mini_app_set_default_address',method='POST',body={'p_user_id':uid,'p_address_id':saved[0]['id']})
            elif action in ('default_address','delete_address'):
                aid=b.get('id');
                if not re.fullmatch(r'[1-9]\d{0,18}',str(aid)): raise ValueError('invalid_address')
                if action=='default_address': await db('rpc/mini_app_set_default_address',method='POST',body={'p_user_id':uid,'p_address_id':int(aid)})
                else: await db('mini_app_addresses',{**s,'id':'eq.'+str(aid)},'DELETE')
            elif action=='settings':
                allowed=('broadcast_subscribed','price_drop_enabled','restock_enabled')
                if not b or any(k not in allowed or type(v) is not bool for k,v in b.items()): raise ValueError('invalid_settings')
                if 'broadcast_subscribed' in b: await db('bot_users',s,'PATCH',{'broadcast_subscribed':b['broadcast_subscribed'],'broadcast_subscribed_at':now() if b['broadcast_subscribed'] else None})
                patch={k:b[k] for k in allowed[1:] if k in b}
                if patch: await db('mini_app_notification_settings',{'on_conflict':'user_id'},'POST',{'user_id':uid,**patch,'updated_at':now()},True)
            elif action=='subscription':
                key=clean(b.get('product_key'),300); event=b.get('event_type'); size=b.get('size',''); active=b.get('active')
                if event not in ('price_drop','restock') or type(active) is not bool or not isinstance(size,str) or len(size)>50 or (event=='restock' and not size.strip()): raise ValueError('invalid_subscription')
                if event=='price_drop': size=''
                if not active:
                    await db('mini_app_product_subscriptions',{**s,'product_key':'eq.'+key,'size':'eq.'+size,'event_type':'eq.'+event},'PATCH',{'active':False,'updated_at':now()})
                else:
                    matches=[p for p in await load_catalog() if product_key(p)==key]
                    if len(matches)!=1: raise ValueError('product_unavailable')
                    p=matches[0]; price=get_price(p)
                    if price is None: raise ValueError('product_unavailable')
                    await db('mini_app_product_subscriptions',{'on_conflict':'user_id,product_key,size,event_type'},'POST',{'user_id':uid,'product_key':key,'size':size,'event_type':event,'baseline_price':str(price) if event=='price_drop' else None,'last_available':size in p['sizes'] if event=='restock' else None,'active':True,'updated_at':now()},True)
            else: raise ValueError('invalid_action')
            return web.json_response({'success':True})
        except ValueError as e: return web.json_response({'error':str(e) if re.fullmatch('[a-z_]+',str(e)) else 'invalid_request'},status=400)
    app.router.add_get(prefix+'/profile',handler)
    app.router.add_post(prefix+'/profile/{action}',handler)
    if bot is not None and os.getenv('MINI_APP_PRODUCT_ALERTS_ENABLED','0')=='1':
        async def context(app):
            task=asyncio.create_task(alert_loop(bot))
            yield
            task.cancel(); await asyncio.gather(task,return_exceptions=True)
        app.cleanup_ctx.append(context)

async def alert_cycle(bot):
    products=await load_catalog(force=True)
    if not products: return
    index={}
    for p in products: index.setdefault(product_key(p),[]).append(p)
    cursor=0
    while True:
        rows=await db('mini_app_product_subscriptions',{'active':'eq.true','id':'gt.'+str(cursor),'order':'id.asc','limit':'100'})
        if not rows: break
        for r in rows:
            cursor=r['id']; uid=r['user_id']; event=r['event_type']; matches=index.get(r['product_key'],[])
            if len(matches)!=1: continue # absence may be feed failure; do not infer restock
            p=matches[0]; price=get_price(p)
            if price is None: continue
            settings=first(await db('mini_app_notification_settings',scope(uid))) or {}
            enabled=settings.get('price_drop_enabled' if event=='price_drop' else 'restock_enabled',False)
            if not enabled: continue
            if event=='price_drop':
                changed=Decimal(str(price))<Decimal(str(r['baseline_price'])); patch={'baseline_price':str(price)}; message=f"Знижено ціну: {p['name']} — {price} грн"
                if Decimal(str(price))==Decimal(str(r['baseline_price'])): continue
            else:
                available=r['size'] in p['sizes']; changed=available and not r['last_available']; patch={'last_available':available}; message=f"Знову в наявності: {p['name']}, розмір {r['size']}"
                if available==r['last_available']: continue
            # Compare-and-set before sending: no duplicate on restart, but a failed send is not retried.
            claimed=await db('mini_app_product_subscriptions',{'id':'eq.'+str(cursor),'active':'eq.true','updated_at':'eq.'+r['updated_at']},'PATCH',{**patch,'updated_at':now()})
            if claimed and changed:
                try: await bot.send_message(uid,message,parse_mode=None)
                except Exception: logging.warning('Mini App product alert send failed')
        if len(rows)<100: break

async def alert_loop(bot):
    while True:
        try: await alert_cycle(bot)
        except Exception: logging.warning('Mini App product alert cycle failed')
        await asyncio.sleep(900)
