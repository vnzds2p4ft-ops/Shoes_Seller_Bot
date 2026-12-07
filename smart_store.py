"""Smart Store 1.1, read-only live merchandising and opt-in activity."""
import asyncio
import logging
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from aiohttp import web
from mini_app_profile import db
from favorites import get_favorites

GENDERS = {'male','female','unisex'}
SEASONS = {'spring','summer','autumn','winter','all_season'}
OTHER = 'Інші бренди'


def visible(row, now=None):
    now = now or datetime.now(timezone.utc)
    def date(v): return datetime.fromisoformat(v.replace('Z','+00:00')) if v else None
    return bool(row['enabled'] and (not row.get('starts_at') or date(row['starts_at']) <= now)
                and (not row.get('ends_at') or now < date(row['ends_at'])))


async def all_rows(table, params=None, cap=10000):
    out = []
    while len(out) < cap:
        limit = min(500, cap-len(out))
        batch = await db(table, {**(params or {}), 'limit':str(limit), 'offset':str(len(out))})
        out.extend(batch)
        if len(batch) < limit: return out
    # Never silently serve a truncated admin configuration.
    if await db(table,{**(params or {}),'limit':'1','offset':str(cap)}):
        raise RuntimeError('Smart Store row limit exceeded')
    return out


class CatalogIndex:
    def __init__(self, rows, tags=()):
        self.rows = [dict(r) for r in rows if r.get('available') and r.get('sizes')]
        self.keys = defaultdict(list)
        self.articles = defaultdict(list)
        overrides = {(r['product_key'],r['article']):r for r in tags}
        for r in self.rows:
            t = overrides.get((r['product_key'],r['article']),{})
            for field in ('gender','season'):
                r[field] = t.get(field) or r.get(field)
            self.keys[r['product_key']].append(r)
            self.articles[r['article'].strip().casefold()].append(r)
    def resolve(self, key, article=''):
        rows = self.keys.get(key,[])
        if article: rows = [r for r in rows if r['article']==article]
        return rows[0] if len(rows)==1 else None
    def historical(self, key, article):
        # Older orders may contain a different article extracted from description.
        exact = self.resolve(key, article)
        return exact or self.resolve(key)
    def by_article(self, article):
        rows = self.articles.get(article.strip().casefold(),[])
        return rows[0] if len(rows)==1 else None


def unique(rows, limit):
    out=[]; seen=set()
    for r in rows:
        if not r: continue
        k=(r['product_key'],r['article'])
        if k not in seen:
            seen.add(k); out.append(r)
        if len(out)>=limit: break
    return out


def matches(r,c):
    return (not c.get('brand') or r['brand'].casefold()==c['brand'].casefold()) and (not c.get('gender') or r.get('gender')==c['gender']) and (not c.get('season') or r.get('season')==c['season']) and (c.get('min_price') is None or Decimal(r['price'])>=Decimal(str(c['min_price']))) and (c.get('max_price') is None or Decimal(r['price'])<=Decimal(str(c['max_price'])))


def collection_items(c, index, members, popular, new):
    mode=c['mode']
    if mode=='manual': source=[index.resolve(m['product_key'],m['article']) for m in members if m['collection_id']==c['id']]
    elif mode=='popular': source=popular
    elif mode=='new': source=new
    else: source=index.rows
    return unique((r for r in source if r and matches(r,c)),c['item_limit'])


async def catalog_tags():
    return await all_rows('smart_store_product_tags',{'select':'product_key,article,gender,season','order':'product_key.asc,article.asc'})


def setup_smart_store(app,prefix,catalog_rows):
    cached=None; expiry=0; lock=asyncio.Lock()
    async def snapshot():
        nonlocal cached,expiry
        async with lock:
            if cached is not None and time.monotonic()<expiry: return cached
            rows,tags,banners,collections,members,pop,history=await asyncio.gather(
                catalog_rows(),catalog_tags(),
                all_rows('smart_store_banners',{'enabled':'eq.true','order':'sort_order.asc,id.asc'},500),
                all_rows('smart_store_collections',{'enabled':'eq.true','order':'sort_order.asc,id.asc'},500),
                all_rows('smart_store_collection_items',{'order':'collection_id.asc,sort_order.asc,product_key.asc,article.asc'}),
                db('rpc/smart_store_popular',method='POST',body={'p_limit':200}),
                all_rows('products_history',{'select':'product_key,first_seen','is_baseline':'eq.false','first_seen':'gte.'+(datetime.now(timezone.utc)-timedelta(days=7)).isoformat(),'order':'first_seen.desc,product_key.asc'},10000))
            index=CatalogIndex(rows,tags)
            popular=unique((index.historical(r['product_key'],r['article']) for r in pop),200)
            new=unique((index.resolve(r['product_key']) for r in history),100)
            sections=[]
            for c in collections:
                items=collection_items(c,index,members,popular,new)
                if items: sections.append((c,items))
            cached=(index,banners,sections,popular,new); expiry=time.monotonic()+30
            return cached

    def section(c,items):
        return {'id':str(c['id']),'title':c['title'],'description':c['description'],'items':items}

    def live_banners(banners,index,sections):
        active_ids={c['id'] for c,items in sections if visible(c) and items}
        result=[]
        for b in banners:
            if not visible(b): continue
            target=b['target_type']; product=None
            if target=='collection' and b['target_collection_id'] not in active_ids: continue
            if target=='product':
                product=index.resolve(b['target_product_key'],b.get('target_article') or '')
                if not product: continue
            result.append({'id':str(b['id']),'title':b['title'],'subtitle':b['subtitle'],'button_text':b['button_text'],
                'image_path':prefix+'/smart-store/image/'+str(b['image_id']) if b.get('image_id') else None,
                'target_type':target,'target_product':product,'target_collection_id':str(b['target_collection_id']) if b.get('target_collection_id') else None})
        return result

    async def home(req):
        index,banners,sections,popular,new=await snapshot()
        counts=Counter(r['brand'] for r in index.rows)
        return web.json_response({'banners':live_banners(banners,index,sections),
            'collections':[section(c,items) for c,items in sections if visible(c)],
            'popular':popular[:8],'new_items':new[:8], 'total':len(index.rows),
            'brands':[{'name':b,'count':n} for b,n in sorted(counts.items(),key=lambda x:(x[0]==OTHER,-x[1],x[0]))],
            'genders':[{'name':g,'count':sum(r.get('gender')==g for r in index.rows)} for g in sorted(GENDERS)]})

    async def personal(req):
        uid=req['customer'].id; scope={'user_id':f'eq.{uid}'}
        if req.method=='POST':
            body=await req.json()
            if not isinstance(body,dict) or type(body.get('enabled')) is not bool: raise web.HTTPBadRequest()
            await db('rpc/smart_store_set_personalization',method='POST',body={'p_user_id':uid,'p_enabled':body['enabled']})
            return web.json_response({'enabled':body['enabled']})
        prefs=await db('smart_store_preferences',{**scope,'select':'personalization_enabled'})
        if not prefs or not prefs[0]['personalization_enabled']:
            return web.json_response({'enabled':False,'recent':[],'favorite_brands':[],'recommendations':[],'purchase_recommendations':[]})
        index,*_=await snapshot()
        views,favs,orders=await asyncio.gather(
            db('smart_store_recent_views',{**scope,'last_viewed_at':'gte.'+(datetime.now(timezone.utc)-timedelta(days=90)).isoformat(),'order':'last_viewed_at.desc','limit':'100'}),
            get_favorites(uid),db('orders',{**scope,'status':'eq.completed','select':'product_key,article','order':'id.desc','limit':'100'}))
        recent=unique((index.resolve(v['product_key'],v['article']) for v in views),100)
        favorite=unique((index.resolve(f['product_key']) for f in favs),100)
        bought=unique((index.historical(o['product_key'],o.get('article') or '') for o in orders),100)
        def recommend(source):
            weights=Counter(r['brand'] for r in source if r['brand']!=OTHER)
            exclude={(r['product_key'],r['article']) for r in source}
            return unique(sorted((r for r in index.rows if r['brand'] in weights and (r['product_key'],r['article']) not in exclude),key=lambda r:-weights[r['brand']]),8)
        return web.json_response({'enabled':True,'recent':recent[:12], 'favorite_brands':recommend(favorite),'recommendations':recommend(recent+favorite),'purchase_recommendations':recommend(bought)})

    async def view(req):
        body=await req.json()
        if not isinstance(body,dict) or not isinstance(body.get('product_key'),str) or not isinstance(body.get('article',''),str): raise web.HTTPBadRequest()
        index,*_=await snapshot()
        p=index.resolve(body['product_key'],body.get('article',''))
        if not p: raise web.HTTPNotFound()
        recorded=await db('rpc/smart_store_record_view',method='POST',body={'p_user_id':req['customer'].id,'p_product_key':p['product_key'],'p_article':p['article']})
        return web.json_response({'recorded':recorded})

    async def image(req):
        try: image_id=str(uuid.UUID(req.match_info['id']))
        except ValueError: raise web.HTTPNotFound()
        # Anonymous access only for a currently published banner; check live DB, not stale cache.
        rows=await db('smart_store_banners',{'image_id':'eq.'+image_id,'enabled':'eq.true','select':'id,enabled,starts_at,ends_at'})
        active_ids={str(r['id']) for r in rows if visible(r)}
        if not active_ids: raise web.HTTPNotFound()
        index,banners,sections,*_=await snapshot()
        if not any(b['id'] in active_ids and b['image_path']==prefix+'/smart-store/image/'+image_id for b in live_banners(banners,index,sections)):
            raise web.HTTPNotFound()
        data=await db('smart_store_banner_images',{'id':'eq.'+image_id,'select':'mime_type,image_data'})
        if not data: raise web.HTTPNotFound()
        r=data[0]; raw=r['image_data']
        if r['mime_type'] not in ('image/jpeg','image/png','image/webp') or not raw.startswith('\\x'): raise web.HTTPNotFound()
        content=bytes.fromhex(raw[2:])
        if not 0<len(content)<=2097152: raise web.HTTPNotFound()
        return web.Response(body=content,content_type=r['mime_type'])

    async def purge(app):
        async def loop():
            while True:
                try: await db('rpc/smart_store_purge_views',method='POST',body={})
                except Exception: logging.warning('Smart Store history cleanup failed')
                await asyncio.sleep(86400)
        task=asyncio.create_task(loop())
        yield
        task.cancel(); await asyncio.gather(task,return_exceptions=True)
    app.cleanup_ctx.append(purge)
    app.router.add_get(prefix+'/smart-store',home)
    app.router.add_get(prefix+'/smart-store/personal',personal)
    app.router.add_post(prefix+'/smart-store/personal',personal)
    app.router.add_post(prefix+'/smart-store/view',view)
    app.router.add_get(prefix+'/smart-store/image/{id}',image)
