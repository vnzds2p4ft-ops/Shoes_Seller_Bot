"""Smart Marketing 1.2.1: consent-gated delivery. SQL owns claim and frequency gate."""
import asyncio
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlencode

import aiohttp
from aiohttp import web
from aiogram.exceptions import TelegramRetryAfter, TelegramForbiddenError, TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from mini_app_profile import db
from smart_store import all_rows
from catalog import load_catalog
from new_products import product_key
from checkout import get_price
from favorites import get_favorites

APP_URL = 'https://shoesseller-mini-app.onrender.com'
SCENARIOS = ('abandoned_cart','inactive_14','inactive_30','inactive_60','bonus_reminder','personal_offer','new_arrivals')
TARGETS = {'home','cart','club','catalog','new'}
SEGMENTS = {'all','new','buyers','regular','inactive','vip'}

def admins():
    return {int(x) for x in os.getenv('ADMIN_IDS','').split(',') if x.strip().isdigit() and 0<int(x)<2**63}

def now(): return datetime.now(timezone.utc)
def iso(d): return d.isoformat()
def dt(v): return datetime.fromisoformat(v.replace('Z','+00:00')) if v else None

def newest(*values):
    return max((dt(v) for v in values if v), default=None)

def scope(uid): return {'user_id':f'eq.{uid}'}
async def rpc(name, **body): return await db('rpc/'+name,method='POST',body=body)
async def settings():
    rows=await db('smart_marketing_settings',{'id':'eq.1'})
    return rows[0] if rows else None

async def eligible_ids():
    rows=await all_rows('smart_marketing_test_users',{'select':'user_id','order':'user_id.asc'},500)
    return admins() & {int(r['user_id']) for r in rows}

async def mode_allows(uid, st=None):
    st = st or await settings()
    if not st: return False
    if st['delivery_mode']=='subscribed': return True
    return st['delivery_mode']=='admin_only' and uid in await eligible_ids()

async def get_user(uid):
    rows=await db('bot_users',{**scope(uid),'select':'user_id,first_seen,last_seen,broadcast_subscribed,broadcast_subscribed_at,is_blocked'})
    return rows[0] if rows else None

def consenting(u): return bool(u and u.get('broadcast_subscribed') is True and u.get('is_blocked') is False)

async def clear_activity(uid):
    await db('smart_marketing_activity',scope(uid),'DELETE')

async def touch(uid):
    if not consenting(await get_user(uid)):
        await clear_activity(uid)
        return False
    if not await mode_allows(uid): return False
    await db('smart_marketing_activity',{'on_conflict':'user_id'},'POST',{'user_id':uid,'last_app_seen_at':iso(now())},True)
    return True

async def user_state(uid):
    u=await get_user(uid)
    if not consenting(u):
        await clear_activity(uid)
        return None
    s=scope(uid)
    activity,orders,cart,account,prefs=await asyncio.gather(
        db('smart_marketing_activity',s),
        all_rows('orders',{**s,'select':'id,created_at,status,product_key,article','order':'id.asc'},10000),
        all_rows('mini_app_cart',{**s,'order':'id.asc'},1000),
        db('loyalty_accounts',{**s,'select':'balance,reserved_balance,is_active'}),
        db('smart_store_preferences',{**s,'select':'personalization_enabled'}))
    last_order=max((dt(o['created_at']) for o in orders if o.get('created_at')),default=None)
    last=newest(u.get('first_seen'),u.get('last_seen'),activity[0]['last_app_seen_at'] if activity else None,iso(last_order) if last_order else None)
    completed=[o for o in orders if o['status']=='completed']
    a=account[0] if account else {}
    balance=Decimal(str(a['balance']))-Decimal(str(a['reserved_balance'])) if a.get('is_active') else Decimal(0)
    personal=bool(prefs and prefs[0]['personalization_enabled'])
    interests=set()
    if personal:
        views,favs=await asyncio.gather(db('smart_store_recent_views',{**s,'last_viewed_at':'gte.'+iso(now()-timedelta(days=90)),'order':'last_viewed_at.desc','limit':'100'}),get_favorites(uid))
        interests={v['product_key'] for v in views+favs+completed if v.get('product_key')}
    return {'uid':uid,'user':u,'last':last,'completed':len(completed),'orders':orders,'cart':cart,'balance':balance,'personal':personal,'interests':interests}

def matches_segment(segment,s,t):
    if segment=='all':return True
    if segment=='new':return bool(s['user'].get('first_seen') and dt(s['user']['first_seen'])>=t-timedelta(days=7) and s['completed']==0)
    if segment=='buyers':return s['completed']>=1
    if segment=='regular':return s['completed']>=2
    if segment=='vip':return s['completed']>=5
    if segment=='inactive':return bool(s['last'] and s['last']<=t-timedelta(days=30))
    return False

def catalog_index(products):
    out={}
    for p in products:
        if p.get('sizes') and get_price(p) is not None:
            out.setdefault(product_key(p),[]).append(p)
    return out

def available_cart(s,index):
    return any(any(c['size'] in p['sizes'] and p.get('size_stock',{}).get(c['size'],0)>=c['quantity'] for p in index.get(c['product_key'],[])) for c in s['cart'])

def scenario_event(sc,s,index,new,t,brand):
    key=sc['scenario_key']; delay=timedelta(hours=sc['delay_hours']); cooldown=timedelta(hours=sc['cooldown_hours'])
    if not sc['enabled'] or not sc.get('enabled_at'):return None
    enabled=dt(sc['enabled_at'])
    if t<enabled:return None
    # Event identity is stable for an episode. Periodic nudges wait a full interval after activation.
    bucket=int((t-enabled).total_seconds()//cooldown.total_seconds())
    if key=='abandoned_cart':
        latest=max((dt(c['updated_at']) for c in s['cart']),default=None)
        if latest and latest<=t-delay and available_cart(s,index):return 'cart:'+iso(latest)
    elif key.startswith('inactive_'):
        if s['last'] and s['last']<=t-delay:return 'inactive:'+iso(s['last'])
    elif key=='bonus_reminder':
        if s['balance']>0 and s['balance']>=Decimal(str(sc['min_bonus'])) and t>=enabled+delay:return f'bonus:{iso(enabled)}:{bucket}'
    elif key in ('personal_offer','new_arrivals'):
        brands={brand(p) for k in s['interests'] for p in index.get(k,[])}-{'Інші бренди',''} if s['personal'] else set()
        if t<enabled+delay:return None
        if key=='personal_offer':
            if s['personal'] and brands and any(brand(p) in brands for k,ps in index.items() if k not in s['interests'] for p in ps):return f'personal:{iso(enabled)}:{bucket}'
        elif new:
            # Only announce actual currently stocked new arrivals, filtered by known interests when possible.
            eligible=[r for r in new if r['product_key'] in index and (not brands or any(brand(p) in brands for p in index[r['product_key']]))]
            if eligible:return 'new:'+max(r['first_seen'] for r in eligible)
    return None

async def enqueue(uid,source,event,t,campaign=False):
    payload={'user_id':uid,'event_key':event,'message_text':source['message_text'],'button_text':source['button_text'],'target':source['target'],'due_at':iso(t),'expires_at':iso(t+timedelta(days=7))}
    if campaign:
        payload['campaign_id']=source['id']
        if source.get('expires_at'):payload['expires_at']=iso(min(dt(source['expires_at']),t+timedelta(days=7)))
    else:payload['scenario_key']=source['scenario_key']
    try:
        await db('smart_marketing_deliveries',method='POST',body=payload)
        return True
    except aiohttp.ClientResponseError as exc:
        if exc.status!=409:raise
        return False

async def queue_user(s,scenarios,campaigns,index,new,t,brand):
    uid=s['uid']
    # Do not build a backlog while another message is waiting.
    if await db('smart_marketing_deliveries',{**scope(uid),'status':'in.(pending,sending)','expires_at':'gt.'+iso(t),'limit':'1'}):return
    for c in campaigns:
        if matches_segment(c['segment'],s,t) and await enqueue(uid,c,'campaign:'+str(c['id']),t,True):return
    # Only the longest qualifying inactivity stage is considered on a visit episode.
    inactive=sorted((sc for sc in scenarios if sc['scenario_key'].startswith('inactive_') and scenario_event(sc,s,index,new,t,brand)),key=lambda sc:sc['delay_hours'],reverse=True)
    lookup={sc['scenario_key']:sc for sc in scenarios}
    candidates=[lookup[k] for k in ('abandoned_cart','bonus_reminder') if k in lookup]+inactive[:1]+[lookup[k] for k in ('personal_offer','new_arrivals') if k in lookup]
    for sc in candidates:
        event=scenario_event(sc,s,index,new,t,brand)
        if event and await enqueue(uid,sc,event,t):return

async def finish(d,result,error=None,retry=60,message_id=None):
    return await rpc('smart_marketing_finish',p_delivery_id=d['id'],p_attempt=d['attempts'],p_result=result,p_error=error,p_retry_seconds=retry,p_message_id=message_id)

async def deliver(bot,d,allowed,brand,index,new):
    uid=int(d['user_id'])
    st=await settings()
    if not st or not st['enabled'] or os.getenv('SMART_MARKETING_ENABLED','0')!='1':return
    if not await mode_allows(uid,st):return
    # Recheck the original qualifying episode and consent before the atomic SQL claim.
    s=await user_state(uid); t=now(); valid=False
    if s and d.get('scenario_key'):
        sc=await db('smart_marketing_scenarios',{'scenario_key':'eq.'+d['scenario_key']})
        valid=bool(sc and scenario_event(sc[0],s,index,new,t,brand)==d['event_key'])
    elif s and d.get('campaign_id'):
        c=await db('smart_marketing_campaigns',{'id':'eq.'+str(d['campaign_id'])})
        if c and c[0]['status']=='paused':return
        valid=bool(c and c[0]['status']=='scheduled' and matches_segment(c[0]['segment'],s,t) and dt(c[0]['scheduled_at'])<=t and (not c[0]['expires_at'] or dt(c[0]['expires_at'])>t))
    if not valid:
        await db('smart_marketing_deliveries',{'id':'eq.'+str(d['id']),'status':'eq.pending'},'PATCH',{'status':'cancelled','last_error':'eligibility changed'})
        return
    if not await rpc('smart_marketing_claim',p_delivery_id=d['id']):return
    claimed=await db('smart_marketing_deliveries',{'id':'eq.'+str(d['id']),'status':'eq.sending','limit':'1'})
    if not claimed:return
    d=claimed[0]
    st=await settings()
    if not st or not st['enabled'] or os.getenv('SMART_MARKETING_ENABLED','0')!='1' or not await mode_allows(uid,st) or not consenting(await get_user(uid)):
        await finish(d,'cancelled','recipient no longer eligible');return
    # SQL claim serialized; never retry an ambiguous network outcome.
    markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=d['button_text'],web_app=WebAppInfo(url=APP_URL+'/?'+urlencode({'sm':d['tracking_token'],'target':d['target']})))],[InlineKeyboardButton(text='🔕 Відписатися від розсилок',callback_data='sub:off')]])
    try:
        msg=await bot.send_message(uid,d['message_text'],reply_markup=markup,request_timeout=20,parse_mode=None)
    except TelegramRetryAfter as exc:
        await finish(d,'retry','telegram rate limited',max(1,int(exc.retry_after)))
    except (TelegramForbiddenError,TelegramBadRequest):
        await finish(d,'failed','telegram rejected message')
    except asyncio.CancelledError:
        raise
    except Exception:
        await finish(d,'unknown','uncertain Telegram delivery')
    else:
        await finish(d,'sent',message_id=msg.message_id)

_candidate_cursor=0

async def cycle(bot,brand):
    global _candidate_cursor
    await rpc('smart_marketing_recover')
    st=await settings()
    if not st or not st['enabled'] or os.getenv('SMART_MARKETING_ENABLED','0')!='1':return
    pilot=st['delivery_mode']=='admin_only'
    if pilot:
        allowed=await eligible_ids()
        if not allowed:return
    elif st['delivery_mode']=='subscribed':
        # Bounded keyset scan; subsequent cycles continue where the previous one ended.
        rows=await db('bot_users',{'select':'user_id','broadcast_subscribed':'eq.true','is_blocked':'eq.false','user_id':'gt.'+str(_candidate_cursor),'order':'user_id.asc','limit':'100'})
        allowed={int(r['user_id']) for r in rows}
        _candidate_cursor=max(allowed) if len(rows)==100 else 0
    else:return
    t=now()
    await db('smart_marketing_deliveries',{'status':'eq.pending','expires_at':'lte.'+iso(t)},'PATCH',{'status':'cancelled','last_error':'expired'})
    await db('smart_marketing_campaigns',{'status':'eq.scheduled','expires_at':'lte.'+iso(t)},'PATCH',{'status':'completed','updated_at':iso(t)})
    sc,campaigns,products,new=await asyncio.gather(
        db('smart_marketing_scenarios',{'enabled':'eq.true','order':'scenario_key.asc'}),
        all_rows('smart_marketing_campaigns',{'status':'eq.scheduled','scheduled_at':'lte.'+iso(t),'order':'scheduled_at.asc,id.asc'},500),
        load_catalog(),all_rows('products_history',{'is_baseline':'eq.false','first_seen':'gte.'+iso(t-timedelta(days=7)),'select':'product_key,first_seen','order':'first_seen.asc,product_key.asc'},10000))
    index=catalog_index(products)
    campaigns=[c for c in campaigns if not c['expires_at'] or dt(c['expires_at'])>t]
    for uid in sorted(allowed):
        try:
            s=await user_state(uid)
            if s:
                await queue_user(s,sc,campaigns,index,new,t,brand)
                # Attribute orders from either channel after a confirmed app open; only recent orders.
                for o in s['orders']:
                    if dt(o['created_at'])>=t-timedelta(days=7):await rpc('smart_marketing_attribute_order',p_order_id=o['id'])
            else:
                await db('smart_marketing_deliveries',{**scope(uid),'status':'eq.pending'},'PATCH',{'status':'cancelled','last_error':'opted out or blocked'})
        except Exception:
            logging.warning('Smart Marketing candidate evaluation failed',exc_info=False)
    filt={'status':'eq.pending','due_at':'lte.'+iso(now()),'order':'due_at.asc,id.asc','limit':'25'}
    if pilot: filt['user_id']='in.('+','.join(map(str,sorted(allowed)))+')'
    pending=await db('smart_marketing_deliveries',filt)
    for d in pending:
        try:await deliver(bot,d,allowed,brand,index,new)
        except Exception:logging.warning('Smart Marketing delivery processing failed',exc_info=False)
        await asyncio.sleep(.3)

async def worker(bot,brand):
    logging.info('Smart Marketing 1.2.1 worker started')
    while True:
        try:await cycle(bot,brand)
        except asyncio.CancelledError:raise
        except Exception:logging.warning('Smart Marketing cycle failed',exc_info=False)
        await asyncio.sleep(60)


def setup_marketing(app,prefix):
    async def activity(req):
        return web.json_response({'recorded':await touch(req['customer'].id)})
    async def opened(req):
        if not await mode_allows(req['customer'].id):
            return web.json_response({'recorded':False})
        body=await req.json()
        try: token=str(uuid.UUID(body['token']))
        except (ValueError,TypeError,KeyError,AttributeError):raise web.HTTPBadRequest()
        return web.json_response({'recorded':await rpc('smart_marketing_record_open',p_user_id=req['customer'].id,p_token=token)})
    app.router.add_post(prefix+'/marketing/activity',activity)
    app.router.add_post(prefix+'/marketing/open',opened)
