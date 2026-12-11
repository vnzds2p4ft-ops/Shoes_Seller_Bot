"""Catalog administration; financial planning never changes storefront prices."""
import asyncio
import base64
import binascii
import re
from decimal import Decimal
from datetime import datetime, timezone
from admin_finance import api
from admin_reports import admins
from catalog import load_catalog
from new_products import product_key
from checkout import get_price
from admin_smart_store import encode_image, resolve_article, MODES
from smart_store import GENDERS, SEASONS

TABLES={"collections":"smart_store_collections","banners":"smart_store_banners"}

def text_value(value,limit,empty=False):
    if not isinstance(value,str) or len(value.strip())>limit or (not empty and not value.strip()):
        raise ValueError("invalid_text")
    return value.strip()

def money_value(value,nullable=False):
    if nullable and value in (None,""): return None
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{1,7}(?:[.,][0-9]{1,2})?",value):
        raise ValueError("invalid_amount")
    n=Decimal(value.replace(",","."))
    if not 0<=n<=1000000: raise ValueError("invalid_amount")
    return str(n)

def identifier(raw):
    if not isinstance(raw,str) or not re.fullmatch(r"[1-9][0-9]{0,17}",raw):raise ValueError("invalid_id")
    return int(raw)

def optional_choice(value,choices):
    if value in (None,""):return None
    if not isinstance(value,str) or value not in choices:raise ValueError("invalid_choice")
    return value

async def resolve_product(body):
    key=text_value(body.get("key"),300)
    article=text_value(body.get("article"),300,True)
    matches=[p for p in await load_catalog() if product_key(p)==key and p.get("vendor_code","")==article and get_price(p) is not None and p.get("sizes")]
    if len(matches)!=1:raise ValueError("ambiguous_product")
    return key,article

async def cost_info(uid,key,article,price):
    if uid not in admins():raise PermissionError
    rows=await api("GET","admin_catalog_costs",{"product_key":"eq."+key,"article":"eq."+article,"select":"purchase_cost,target_markup,updated_at","limit":"1"})
    if not rows:return {"purchase_cost":None,"target_markup":"500"}
    r=rows[0]
    cost=Decimal(str(r["purchase_cost"]));markup=Decimal(str(r["target_markup"]))
    sale=Decimal(str(price))
    return {"purchase_cost":str(cost),"target_markup":str(markup),"gross_margin":str(sale-cost),"target_price":str(cost+markup),"updated_at":r["updated_at"]}

async def change(uid,body):
    if uid not in admins():raise PermissionError
    if not isinstance(body,dict):raise ValueError("invalid_body")
    action=body.get("action")
    if action in ("cost","tags"):
        key,article=await resolve_product(body)
        stamp=datetime.now(timezone.utc).isoformat()
        if action=="cost":
            await api("POST","admin_catalog_costs",{"on_conflict":"product_key,article"},{"product_key":key,"article":article,"purchase_cost":money_value(body.get("cost")),"target_markup":money_value(body.get("markup")),"updated_by":uid,"updated_at":stamp},"resolution=merge-duplicates,return=representation")
        else:
            gender=optional_choice(body.get("gender"),GENDERS);season=optional_choice(body.get("season"),SEASONS)
            if gender or season:
                await api("POST","smart_store_product_tags",{"on_conflict":"product_key,article"},{"product_key":key,"article":article,"gender":gender,"season":season,"updated_by":uid,"updated_at":stamp},"resolution=merge-duplicates,return=representation")
            else:
                await api("DELETE","smart_store_product_tags",{"product_key":"eq."+key,"article":"eq."+article},prefer="return=representation")
        return {"ok":True}
    kind=body.get("kind")
    if kind not in TABLES:raise ValueError("invalid_kind")
    table=TABLES[kind]
    if action=="save":
        title=text_value(body.get("title"),100)
        data={"title":title}
        if kind=="collections":
            mode=body.get("mode")
            if mode not in MODES:raise ValueError("invalid_mode")
            lo=money_value(body.get("min_price"),True);hi=money_value(body.get("max_price"),True)
            if lo is not None and hi is not None and Decimal(lo)>Decimal(hi):raise ValueError("invalid_range")
            limit=body.get("item_limit")
            if type(limit) is not int or not 1<=limit<=50:raise ValueError("invalid_limit")
            data.update(description=text_value(body.get("description",""),500,True),mode=mode,brand=text_value(body.get("brand",""),120,True) or None,gender=optional_choice(body.get("gender"),GENDERS),season=optional_choice(body.get("season"),SEASONS),min_price=lo,max_price=hi,item_limit=limit)
        else:
            data.update(subtitle=text_value(body.get("subtitle",""),240,True),button_text=text_value(body.get("button_text"),40))
        if body.get("id") is None:
            rows=await api("POST",table,data={**data,"created_by":uid,"enabled":False},prefer="return=representation")
        else:
            ident=identifier(body["id"])
            rows=await api("PATCH",table,{"id":f"eq.{ident}"},data,"return=representation")
        return {"ok":len(rows)==1}
    if action=="banner_photo" and kind=="banners":
        ident=identifier(body.get("id"))
        encoded=body.get("image")
        if not isinstance(encoded,str) or not 1<=len(encoded)<=750000:raise ValueError("image_size")
        try:raw=base64.b64decode(encoded,validate=True)
        except (ValueError,binascii.Error):raise ValueError("image_format")
        rows=await api("GET",table,{"id":f"eq.{ident}","select":"id","limit":"1"})
        if not rows:return {"ok":False}
        image=await asyncio.to_thread(encode_image,raw)
        created=await api("POST","smart_store_banner_images",data={"mime_type":"image/jpeg","image_data":"\\x"+image.hex(),"created_by":uid},prefer="return=representation")
        if len(created)!=1:return {"ok":False}
        rows=await api("PATCH",table,{"id":f"eq.{ident}"},{"image_id":created[0]["id"]},"return=representation")
        return {"ok":len(rows)==1}
    if action=="banner_target" and kind=="banners":
        ident=identifier(body.get("id"))
        mode=body.get("target_type")
        data={"target_type":mode,"target_product_key":None,"target_article":None,"target_collection_id":None}
        if mode=="product":
            p=await resolve_article(text_value(body.get("target"),300))
            data.update(target_product_key=p["product_key"],target_article=p["article"])
        elif mode=="collection":
            cid=identifier(body.get("target"))
            rows=await api("GET",TABLES["collections"],{"id":f"eq.{cid}","select":"id","limit":"1"})
            if not rows:return {"ok":False}
            data["target_collection_id"]=cid
        elif mode!="catalog":raise ValueError("invalid_target")
        rows=await api("PATCH",table,{"id":f"eq.{ident}"},data,"return=representation")
        return {"ok":len(rows)==1}
    raise ValueError("invalid_action")


PRO_CSS = """
.pro-form{display:grid;gap:8px;margin-top:10px}.pro-form label{font-size:12px;color:var(--muted);display:grid;gap:5px}.pro-form input,.pro-form textarea,.pro-form select{width:100%;min-width:0;font:inherit;color:inherit;background:#25252c;border:1px solid var(--border);border-radius:10px;padding:10px}.pro-form textarea{min-height:70px;resize:vertical}.pro-form input[type=file]{font-size:12px}.pro-form .pro-preview{font-size:13px;color:#ff8190;line-height:1.6}.pro-form button{margin-top:3px}
"""
PRO_JS = """
const genderOptions=[['','Автоматично / без фільтра'],['male','Чоловічі'],['female','Жіночі'],['unisex','Унісекс']];
const seasonOptions=[['','Автоматично / без фільтра'],['spring','Весна'],['summer','Літо'],['autumn','Осінь'],['winter','Зима'],['all_season','Всесезонні']];
function proField(form,title,value,options=null,multiline=false){const label=node('label','',title),x=options?catSelect(options,String(value??''),title):node(multiline?'textarea':'input');if(!options)x.value=value??'';label.append(x);form.append(label);return x;}
function proForm(parent){const f=node('div','pro-form');parent.append(f);return f;}
async function proSave(body,b,reload=true){b.disabled=true;try{const r=await(await request('catalog-pro',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();if(!r.ok)throw Error('Зміни не збережено.');if(reload&&tab==='catalog')await load();msg('Збережено. Зміни вітрини можуть відобразитися після оновлення кешу.');}catch(e){msg(e.message);}finally{b.disabled=false;}}
function productPro(p){const b=block('Закупівля та планова націнка'),f=proForm(b),cost=proField(f,'Закупівельна ціна, грн',p.cost?.purchase_cost),markup=proField(f,'Цільова націнка, грн',p.cost?.target_markup??'500'),preview=node('p','pro-preview'),save=node('button','primary','Зберегти закупівлю та ціль');cost.inputMode=markup.inputMode='decimal';function render(){const a=Number(cost.value.replace(',','.')),m=Number(markup.value.replace(',','.'));preview.textContent=cost.value.trim()&&markup.value.trim()&&Number.isFinite(a)&&Number.isFinite(m)&&a>=0&&m>=0?'Валова маржа за поточною ціною: '+cash(Number(p.price)-a)+' · Цільова ціна: '+cash(a+m):'Введи підтверджену закупівлю.';}cost.addEventListener('input',render);markup.addEventListener('input',render);render();f.append(preview,save,node('p','muted','Лише планування до знижок, кешбеку та витрат. Ціна клієнта не змінюється.'));save.addEventListener('click',()=>{if(confirm('Зберегти закупівлю та планову націнку?'))proSave({action:'cost',key:p.key,article:p.article,cost:cost.value.trim(),markup:markup.value.trim()},save);});
const t=block('Ручні характеристики'),tf=proForm(t),gender=proField(tf,'Стать',p.manual_gender,genderOptions),season=proField(tf,'Сезон',p.manual_season,seasonOptions),bs=node('button','primary','Зберегти характеристики');tf.append(bs);bs.addEventListener('click',()=>{if(confirm('Змінити характеристики товару на вітрині?'))proSave({action:'tags',key:p.key,article:p.article,gender:gender.value,season:season.value},bs);});}
function merchEditor(parent,kind,item=null){const f=proForm(parent),title=proField(f,'Назва',item?.title||''),fields={};if(kind==='collections'){fields.description=proField(f,'Опис',item?.description||'',null,true);fields.mode=proField(f,'Режим',item?.mode||'manual',[['manual','Ручна'],['filtered','За фільтрами'],['popular','Популярні'],['new','Новинки']]);fields.brand=proField(f,'Бренд (необов’язково)',item?.brand||'');fields.gender=proField(f,'Стать',item?.gender,genderOptions);fields.season=proField(f,'Сезон',item?.season,seasonOptions);fields.min_price=proField(f,'Ціна від',item?.min_price??'');fields.max_price=proField(f,'Ціна до',item?.max_price??'');fields.item_limit=proField(f,'Ліміт товарів (1–50)',item?.item_limit??20);}else{fields.subtitle=proField(f,'Підзаголовок',item?.subtitle||'');fields.button_text=proField(f,'Текст кнопки',item?.button_text||'Перейти');}const save=node('button','primary',item?'Зберегти':'Створити (вимкнено)');f.append(save);save.addEventListener('click',()=>{if(!confirm(item?'Зберегти зміни?':'Створити новий запис?'))return;const data={action:'save',kind,id:item?.id??null,title:title.value};for(const [k,v] of Object.entries(fields))data[k]=k==='item_limit'?Number(v.value):v.value;proSave(data,save);});}
function merchPro(d){const kind=catMode,create=block(kind==='collections'?'Нова підбірка':'Новий банер');const details=node('details');details.append(node('summary','','Створити'));create.append(details);merchEditor(details,kind);for(const [i,item] of d.items.entries()){const cards=Array.from(panel.querySelectorAll('.merch-card'));const b=cards[i];if(!b)continue;const edit=node('details');edit.append(node('summary','','Редагувати'));b.append(edit);merchEditor(edit,kind,item);if(kind==='banners'){const f=proForm(b),file=node('input');file.type='file';file.accept='image/jpeg,image/png,image/webp';const upload=node('button','','Завантажити фото банера');f.append(file,upload,node('p','muted','JPEG, PNG або WebP, до 10 МБ.'));upload.addEventListener('click',async()=>{if(!file.files?.[0]||file.files[0].size>10*1024*1024){msg('Обери фото до 10 МБ.');return;}upload.disabled=true;try{const source=file.files[0],url=URL.createObjectURL(source),img=new Image();try{img.src=url;await img.decode();const c=document.createElement('canvas'),scale=Math.min(1,1200/Math.max(img.width,img.height));c.width=Math.max(1,Math.round(img.width*scale));c.height=Math.max(1,Math.round(img.height*scale));const ctx=c.getContext('2d');ctx.fillStyle='#fff';ctx.fillRect(0,0,c.width,c.height);ctx.drawImage(img,0,0,c.width,c.height);let encoded='';for(const q of [.85,.7,.5,.35]){encoded=c.toDataURL('image/jpeg',q).split(',')[1];if(encoded.length<=750000)break;}if(!encoded||encoded.length>750000)throw Error('Не вдалося стиснути фото.');await proSave({kind,action:'banner_photo',id:item.id,image:encoded},upload);}finally{URL.revokeObjectURL(url);}}catch(e){msg(e.message);}finally{upload.disabled=false;}});const target=proField(f,'Перехід банера',item.target_type,[['catalog','Каталог'],['product','Товар за артикулом'],['collection','Підбірка за ID']]),id=proField(f,'Артикул або ID підбірки',item.target_article||item.target_collection_id||''),sb=node('button','','Зберегти перехід');f.append(sb);sb.addEventListener('click',()=>{if(confirm('Змінити перехід банера?'))proSave({action:'banner_target',kind,id:item.id,target_type:target.value,target:id.value.trim()},sb);});}}}
"""
