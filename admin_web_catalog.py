"""Business catalog: shared live supplier feed and existing merchandising controls."""
import asyncio
from decimal import Decimal
from urllib.parse import urlsplit
from admin_reports import admins
from admin_finance import api
from catalog import load_catalog
from checkout import get_price
from new_products import product_key
from smart_store import visible, catalog_tags, GENDERS, SEASONS
from admin_catalog_pro import cost_info

TABLES={"banners":"smart_store_banners","collections":"smart_store_collections"}
LIMIT=24


def require(uid):
    if uid not in admins(): raise PermissionError


def photos(p):
    result=[]
    for raw in p.get("pictures",[]):
        if not isinstance(raw,str) or len(raw)>2048: continue
        try:
            u=urlsplit(raw)
            if u.scheme=="https" and u.hostname and not u.username and not u.password:
                result.append(raw)
        except ValueError: continue
        if len(result)>=8: break
    return result


def serialize(p,get_brand,full=False):
    v=get_price(p)
    if v is None:return None
    d={"key":product_key(p),"article":p.get("vendor_code",""),"name":p.get("name",""),"brand":get_brand(p),"price":str(v),"sizes":p.get("sizes",[]),"category":p.get("category_id"),"pictures":photos(p),"gender":p.get("gender"),"season":p.get("season")}
    if full:
        d["stock"]=p.get("size_stock",{})
        d["description"]=str(p.get("description") or "")[:5000]
    return d


async def catalog(uid,query,get_brand):
    require(uid)
    q=query.get("q","").strip().casefold()
    brand=query.get("brand","")
    size=query.get("size","")
    sort=query.get("sort","name")
    offset=int(query.get("offset","0"))
    if len(q)>120 or len(brand)>120 or len(size)>30 or not 0<=offset<=100000 or sort not in ("name","low","high"):
        raise ValueError("invalid_filter")
    products=await load_catalog()
    brands=set();sizes=set();rows=[]
    for p in products:
        price=get_price(p)
        if price is None or not p.get("sizes"): continue
        b=get_brand(p)
        brands.add(b);sizes.update(p["sizes"])
        if brand and b!=brand:continue
        if size and size not in p["sizes"]:continue
        if q and q not in (str(p.get("name",""))+" "+str(p.get("vendor_code",""))+" "+b).casefold():continue
        rows.append((p,price))
    if sort=="name": rows.sort(key=lambda t:(str(t[0]["name"]).casefold(),product_key(t[0])))
    else: rows.sort(key=lambda t:(t[1] if sort=="low" else -t[1],str(t[0]["name"]).casefold()))
    return {"total":len(rows),"brands":sorted(brands),"sizes":sorted(sizes,key=lambda x:(len(x),x)),"items":[serialize(p,get_brand) for p,_ in rows[offset:offset+LIMIT]],"next_offset":offset+LIMIT if len(rows)>offset+LIMIT else None}


async def product(uid,query,get_brand):
    require(uid)
    key=query.get("key","");article=query.get("article","");price=query.get("price","")
    if not key or len(key)>300 or len(article)>300 or len(price)>40:raise ValueError("invalid_product")
    products=await load_catalog()
    matches=[p for p in products if product_key(p)==key and p.get("vendor_code","")==article and str(get_price(p))==price]
    if len(matches)!=1:return None
    d=serialize(matches[0],get_brand,True)
    tags=await catalog_tags()
    tag=next((r for r in tags if r["product_key"]==key and r["article"]==article),{})
    d["manual_gender"]=tag.get("gender")
    d["manual_season"]=tag.get("season")
    d["cost"]=await cost_info(uid,key,article,d["price"])
    return d


async def merchandising(uid,query):
    require(uid)
    kind=query.get("kind","collections")
    if kind not in TABLES:raise ValueError("invalid_kind")
    offset=int(query.get("offset","0"))
    if not 0<=offset<=100000:raise ValueError("invalid_offset")
    fields="id,title,enabled,starts_at,ends_at,sort_order,"+("subtitle,button_text,target_type,target_article,target_collection_id,image_id" if kind=="banners" else "description,mode,brand,gender,season,item_limit,min_price,max_price")
    rows=await api("GET",TABLES[kind],{"select":fields,"order":"sort_order.asc,id.asc","offset":str(offset),"limit":"21"})
    return {"items":[{**r,"id":str(r["id"]),"visible":visible(r)} for r in rows[:20]],"next_offset":offset+20 if len(rows)>20 else None}


async def change(uid,body):
    require(uid)
    if not isinstance(body,dict):raise ValueError("invalid_body")
    kind=body.get("kind")
    if kind not in TABLES:raise ValueError("invalid_kind")
    action=body.get("action")
    if action=="toggle":
        raw=body.get("id")
        if not isinstance(raw,str) or not raw.isascii() or not raw.isdecimal() or len(raw)>18 or int(raw)<=0 or type(body.get("expected")) is not bool or type(body.get("enabled")) is not bool:
            raise ValueError("invalid_toggle")
        rows=await api("PATCH",TABLES[kind],{"id":"eq."+raw,"enabled":"eq."+str(body["expected"]).lower()},{"enabled":body["enabled"]},"return=representation")
        return {"ok":len(rows)==1}
    if action=="add_collection_item" and kind=="collections":
        raw=body.get("id");key=body.get("key");article=body.get("article")
        if not isinstance(raw,str) or not raw.isascii() or not raw.isdecimal() or len(raw)>18 or int(raw)<=0 or not isinstance(key,str) or not 1<=len(key)<=300 or not isinstance(article,str) or not 1<=len(article)<=300:
            raise ValueError("invalid_product")
        rows=await api("GET",TABLES[kind],{"id":"eq."+raw,"select":"id,mode","limit":"1"})
        if not rows or rows[0]["mode"]!="manual":return {"ok":False}
        products=await load_catalog()
        matches=[p for p in products if product_key(p)==key and p.get("vendor_code")==article and p.get("sizes") and get_price(p) is not None]
        if len(matches)!=1:return {"ok":False}
        await api("POST","smart_store_collection_items",{"on_conflict":"collection_id,product_key,article"},{"collection_id":int(raw),"product_key":key,"article":article,"sort_order":0},"resolution=ignore-duplicates,return=representation")
        return {"ok":True}
    raise ValueError("invalid_action")


CATALOG_CSS = """
.cat-controls{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin-bottom:12px}.cat-controls input{grid-column:1/-1;background:#25252c;color:inherit;border:1px solid var(--border);border-radius:11px;padding:12px;font:inherit;min-width:0;width:100%}.cat-controls select{min-width:0;width:100%;font-size:12px}.cat-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.cat-card{border:1px solid var(--border);background:#19191e;border-radius:14px;padding:0;text-align:left;overflow:hidden;min-width:0}.cat-card img,.cat-photo{display:block;width:100%;aspect-ratio:1;object-fit:contain;background:#25252c}.cat-no-photo{display:grid;place-items:center;aspect-ratio:1;background:#25252c;color:var(--muted);font-size:12px}.cat-copy{padding:10px}.cat-copy strong{display:block;margin:6px 0;overflow-wrap:anywhere;font-size:13px}.cat-price{font-size:19px;font-weight:750;color:#ff6474}.cat-sizes{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0}.cat-sizes span{background:#25252c;border:1px solid var(--border);border-radius:8px;padding:7px;font-size:12px}.cat-gallery{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.cat-gallery img{border-radius:12px}.cat-tabs{display:flex;gap:7px;margin:0 0 13px}.cat-tabs button{flex:1;font-size:12px}.cat-tabs .active{border-color:#7b3946;color:#ff6474}.merch-card{margin:10px 0}.merch-card h3{margin:0 0 8px;font-size:15px}.merch-card button{margin-top:10px}.cat-description{white-space:pre-wrap;overflow-wrap:anywhere;max-height:250px;overflow:auto;font-size:12px;color:var(--muted)}@media(min-width:900px){.cat-grid{grid-template-columns:repeat(4,minmax(0,1fr))}.cat-gallery{grid-template-columns:repeat(4,minmax(0,1fr))}.cat-controls{grid-template-columns:2fr repeat(3,minmax(0,1fr)) auto}.cat-controls input{grid-column:auto}}
"""
CATALOG_JS = """
let catMode='catalog',catQuery='',catBrand='',catSize='',catSort='name',catOffset=0,catSelected=null;
function catImage(src,cls){if(!src)return node('div','cat-no-photo','Без фото');const im=node('img',cls||'');im.loading='lazy';im.referrerPolicy='no-referrer';im.alt='Фото товару';im.src=src;im.addEventListener('error',()=>im.replaceWith(node('div','cat-no-photo','Фото недоступне')),{once:true});return im;}
function catSelect(items,value,label){const select=node('select');select.setAttribute('aria-label',label);for(const [k,t] of items){const option=node('option','',t);option.value=k;select.append(option);}select.value=value;return select;}
function catTabs(){const r=node('div','cat-tabs');for(const [key,title] of [['catalog','Каталог'],['collections','Підбірки'],['banners','Банери']]){const b=node('button',catMode===key?'active':'',title);b.addEventListener('click',()=>{catMode=key;catOffset=0;catSelected=null;load();});r.append(b);}panel.append(r);}
function catPages(next,step){const r=node('div','orders-pages');if(catOffset>0){const b=node('button','','← Назад');b.addEventListener('click',()=>{catOffset=Math.max(0,catOffset-step);load();});r.append(b);}if(next!==null){const b=node('button','','Далі →');b.addEventListener('click',()=>{catOffset=next;load();});r.append(b);}panel.append(r);}
function showCatalog(d){const controls=node('div','cat-controls'),q=node('input');q.type='search';q.placeholder='Назва або артикул';q.maxLength=120;q.value=catQuery;const b=catSelect([['','Усі бренди'],...d.brands.map(x=>[x,x])],catBrand,'Бренд'),s=catSelect([['','Усі розміри'],...d.sizes.map(x=>[x,x])],catSize,'Розмір'),sort=catSelect([['name','За назвою'],['low','Від дешевих'],['high','Від дорогих']],catSort,'Сортування'),go=node('button','primary','Знайти');function apply(){catQuery=q.value.trim();catBrand=b.value;catSize=s.value;catSort=sort.value;catOffset=0;load();}go.addEventListener('click',apply);q.addEventListener('keydown',e=>{if(e.key==='Enter')apply();});for(const x of [b,s,sort])x.addEventListener('change',apply);controls.append(q,b,s,sort,go);panel.append(controls,node('p','muted','Знайдено моделей / цінових груп: '+d.total+' · лише наявні у фіді'));const g=node('div','cat-grid');for(const p of d.items){const card=node('button','cat-card');const copy=node('div','cat-copy');copy.append(node('span','muted',p.brand),node('strong','',p.name),node('div','cat-price',cash(p.price)),node('p','muted','Розміри: '+p.sizes.join(', ')));card.append(catImage(p.pictures[0]),copy);card.addEventListener('click',()=>{catSelected=p;load();});g.append(card);}if(!d.items.length)panel.append(node('p','empty-chart','Товарів за фільтрами немає.'));panel.append(g);catPages(d.next_offset,24);note('Ціна продажу та наявність — зі спільного фіду. Закупівлю можна внести у картці товару.');}
function showCatalogProduct(p){const back=node('button','','← До каталогу');back.addEventListener('click',()=>{catSelected=null;load();});panel.append(back);const b=block(p.name),gallery=node('div','cat-gallery');for(const src of p.pictures)gallery.append(catImage(src,'cat-photo'));if(!p.pictures.length)gallery.append(catImage(null));b.append(gallery,node('p','cat-price',cash(p.price)));orderLines('Характеристики',[['Бренд',p.brand],['Артикул',p.article],['Категорія постачальника',p.category],['Стать',p.manual_gender||p.gender],['Сезон',p.manual_season||p.season],['Закупівельна ціна',p.cost?.purchase_cost==null?'Не підтверджено':cash(p.cost.purchase_cost)],['Валова маржа',p.cost?.gross_margin==null?'Не розраховано':cash(p.cost.gross_margin)]]);const stock=block('Наявність за розмірами'),r=node('div','cat-sizes');for(const size of p.sizes){r.append(node('span','',size+' · '+(p.stock[size]??'—')+' шт.'));}stock.append(r);if(p.description)block('Опис постачальника').append(node('div','cat-description',p.description));const a=block('Додати до ручної підбірки'),button=node('button','full','Обрати підбірку');a.append(button);button.addEventListener('click',async()=>{button.disabled=true;try{let offset=0,items=[];let pages=0;do{const d=await(await request('merchandising?kind=collections&offset='+offset)).json();items.push(...d.items.filter(x=>x.mode==='manual'));offset=d.next_offset;pages++;}while(offset!==null&&pages<10);if(!items.length){msg('Ручних підбірок не знайдено серед перших 200 записів. Перевір CRM.');button.disabled=false;return;}const select=catSelect(items.map(x=>[x.id,x.title]),items[0].id,'Підбірка'),add=node('button','full primary','Додати товар');a.append(select,add);add.addEventListener('click',async()=>{if(!confirm('Додати товар до обраної підбірки?'))return;add.disabled=true;try{const d=await(await request('merch-change',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind:'collections',action:'add_collection_item',id:select.value,key:p.key,article:p.article})})).json();if(!d.ok)throw Error('Підбірка або товар змінилися.');msg('Товар додано або вже є у підбірці.');}catch(e){msg(e.message);}finally{add.disabled=false;}});}catch(e){msg(e.message);button.disabled=false;}});}
function showMerch(d){for(const item of d.items){const b=block(item.title);b.classList.add('merch-card');b.append(node('p','muted','#'+item.id+' · '+(item.visible?'Показується':item.enabled?'Увімкнено, поза розкладом':'Вимкнено')),node('p','',item.subtitle||item.description||'—'),node('p','muted',item.mode?'Режим: '+item.mode:'Перехід: '+item.target_type));const toggle=node('button','full',item.enabled?'Вимкнути':'Увімкнути');toggle.addEventListener('click',async()=>{if(!confirm((item.enabled?'Вимкнути ':'Увімкнути ')+item.title+'?'))return;toggle.disabled=true;try{const r=await(await request('merch-change',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind:catMode,action:'toggle',id:item.id,expected:item.enabled,enabled:!item.enabled})})).json();if(!r.ok)throw Error('Запис змінився. Онови сторінку.');await load();msg('Зміни збережено. Вітрина оновиться після завершення кешу.');}catch(e){msg(e.message);}finally{toggle.disabled=false;}});b.append(toggle);}if(!d.items.length)panel.append(node('p','empty-chart','Записів немає.'));catPages(d.next_offset,20);note('Зміни застосовуються до спільної вітрини після оновлення кешу.');}
async function renderCatalog(signal,current){catTabs();let d;if(catMode==='catalog'){if(catSelected){try{d=await(await request('catalog-product?'+new URLSearchParams({key:catSelected.key,article:catSelected.article,price:catSelected.price}),{signal})).json();}catch(e){if(e.status===404&&current===seq){catSelected=null;await load();msg('Товар або ціна змінилися. Каталог оновлено.');return;}throw e;}if(current!==seq)return;showCatalogProduct(d);productPro(d);}else{d=await(await request('catalog?'+new URLSearchParams({q:catQuery,brand:catBrand,size:catSize,sort:catSort,offset:String(catOffset)}),{signal})).json();if(current!==seq)return;showCatalog(d);}}else{d=await(await request('merchandising?'+new URLSearchParams({kind:catMode,offset:String(catOffset)}),{signal})).json();if(current!==seq)return;showMerch(d);merchPro(d);}markUpdated();msg('');}
"""
