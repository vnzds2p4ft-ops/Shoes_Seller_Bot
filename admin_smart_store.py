"""Private Telegram CRM for Smart Store. No changes to financial data."""
import asyncio
import io
import logging
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo
from aiogram import Router, F
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from loyalty import _require_admin
from catalog import load_catalog
from new_products import product_key
from checkout import get_price
from smart_store import db, GENDERS, SEASONS, CatalogIndex, visible

router=Router()
TABLES={'b':'smart_store_banners','c':'smart_store_collections'}
MODES={'manual','filtered','popular','new'}


def authorized(event):
    m=getattr(event,'message',event)
    try:
        _require_admin(event.from_user.id)
        return m.chat.type=='private' and m.chat.id==event.from_user.id
    except (PermissionError,AttributeError): return False


def kb(*items):
    b=InlineKeyboardBuilder()
    for text,action in items: b.button(text=text,callback_data=action)
    b.adjust(1)
    return b.as_markup()


def integer(value,lo=1,hi=2**63-1):
    v=int(value)
    if not lo<=v<=hi: raise ValueError('Неприпустиме число.')
    return v


def clean(value,n,empty=False):
    v=value.strip()
    if len(v)>n or (not empty and not v): raise ValueError('Перевір довжину тексту.')
    return v


def optional(s): return None if s.strip()=='-' else s.strip()


def date(s):
    if optional(s) is None: return None
    d=datetime.strptime(s.strip(),'%d.%m.%Y %H:%M').replace(tzinfo=ZoneInfo('Europe/Kyiv'))
    # Reject nonexistent or ambiguous local wall-clock times around DST.
    if d.replace(fold=1).utcoffset()!=d.utcoffset(): raise ValueError('Неоднозначний час. Обери іншу годину.')
    return d.isoformat()


def period(start,end):
    a,b=date(start),date(end)
    if a and b and datetime.fromisoformat(a)>=datetime.fromisoformat(b): raise ValueError('Кінець має бути пізніше початку.')
    return {'starts_at':a,'ends_at':b}


def price(s):
    if optional(s) is None:return None
    n=Decimal(s.replace(',','.'))
    if not n.is_finite() or not 0<=n<=1000000 or n!=n.quantize(Decimal('.01')): raise ValueError('Некоректна ціна.')
    return str(n)


async def row(kind,ident):
    r=await db(TABLES[kind],{'id':f'eq.{ident}','limit':'1'})
    if not r: raise ValueError('Запис не знайдено.')
    return r[0]


async def patch(kind,ident,payload):
    r=await db(TABLES[kind],{'id':f'eq.{ident}'},'PATCH',payload)
    if not r: raise ValueError('Запис не знайдено.')
    return r[0]


async def resolve_article(article):
    a=clean(article,300).casefold()
    products=await load_catalog()
    found=[p for p in products if p.get('vendor_code','').strip().casefold()==a and p.get('sizes') and get_price(p) is not None]
    if len(found)!=1: raise ValueError('Артикул не знайдено або він неоднозначний. Перевір актуальний каталог.')
    p=found[0]; return {'product_key':product_key(p),'article':p['vendor_code']}


HELP='''🛠 ВІТРИНА SHOESSELLER
Команди працюють тільки в особистому чаті адміністратора.
Розділювач полів — |, знак - означає відсутність обмеження.

Банери:
/ssbanner Назва | Підзаголовок | Текст кнопки
/ssbedit ID | Назва | Підзаголовок | Текст кнопки
/ssphoto ID — надішли фото з цим підписом або відповідай командою на своє фото
/sstarget ID | catalog
/sstarget ID | product | АРТИКУЛ
/sstarget ID | collection | ID_ПІДБІРКИ

Підбірки:
/sscollection Назва | manual
Режими: manual, filtered, popular, new
/sscedit ID | Назва | Опис | Режим
/ssfilter ID | Бренд або - | male/female/unisex або - | spring/summer/autumn/winter/all_season або - | Мін.ціна або - | Макс.ціна або - | Ліміт (1–50)
/ssadd ID | АРТИКУЛ | Порядок (0–100000)
/ssremove ID | АРТИКУЛ
/sstag АРТИКУЛ | male/female/unisex або - | spring/summer/autumn/winter/all_season або -

Показ (b — банер, c — підбірка):
/ssschedule b | ID | 01.12.2026 09:00 | 31.12.2026 23:59
/ssorder c | ID | 10
/ssenable b | ID | on
/ssenable b | ID | off
Час Києва. Нові записи вимкнені за замовчуванням.'''


async def detail(m,kind,ident):
    r=await row(kind,ident)
    status='показується' if visible(r) else ('заплановано / поза строком' if r['enabled'] else 'вимкнено')
    text=f'#{ident} · {r["title"]}\nСтан: {status}\nПорядок: {r["sort_order"]}\nПочаток: {r.get("starts_at") or "—"}\nКінець: {r.get("ends_at") or "—"}'
    if kind=='b':
        text+=f'\nПідзаголовок: {r["subtitle"]}\nКнопка: {r["button_text"]}\nФото: {"є" if r["image_id"] else "немає"}\nПерехід: {r["target_type"]} {r.get("target_article") or r.get("target_collection_id") or ""}\n\n/ssbedit {ident} | Назва | Підзаголовок | Кнопка\n/ssphoto {ident} (підпис фото)\n/sstarget {ident} | catalog'
    else:
        text+=f'\nРежим: {r["mode"]}\nБренд: {r.get("brand") or "—"}\nСтать: {r.get("gender") or "—"}\nСезон: {r.get("season") or "—"}\nЦіна: {r.get("min_price")} – {r.get("max_price")}\nЛіміт: {r["item_limit"]}\n\n/sscedit {ident} | Назва | Опис | Режим\n/ssadd {ident} | АРТИКУЛ | 0\n/ssremove {ident} | АРТИКУЛ'
        if r['mode']=='manual':
            items=await db('smart_store_collection_items',{'collection_id':f'eq.{ident}','order':'sort_order.asc,article.asc','limit':'21','select':'article,sort_order'})
            text+='\n\nТовари (перші 20):\n'+'\n'.join(f'{x["sort_order"]}: {x["article"]}' for x in items[:20])
            if len(items)>20:text+='\n…'
    await m.answer(text,parse_mode=None,reply_markup=kb(('🔴 Вимкнути' if r['enabled'] else '🟢 Увімкнути',f'ss:enable:{kind}:{ident}:{0 if r["enabled"] else 1}'),('⚙️ Команди редагування','ss:help'),('⬅️ До списку',f'ss:list:{kind}:0'),('🏠 Вітрина','ss:home')))


@router.callback_query(F.data.startswith('ss:'))
async def manage(cb):
    if not authorized(cb):
        await cb.answer('⛔ Доступ заборонено',show_alert=True);return
    await cb.answer()
    a=cb.data.split(':'); m=cb.message
    try:
        if a[1]=='home':
            await m.answer('🛍 ВІТРИНА SHOESSELLER\nКеруй банерами та підбірками без деплою.',parse_mode=None,reply_markup=kb(('🖼 Банери','ss:list:b:0'),('📚 Підбірки','ss:list:c:0'),('➕ Створити банер','ss:new:b'),('➕ Створити підбірку','ss:new:c'),('🏷 Класифікація товарів','ss:tags'),('📖 Усі команди','ss:help'),('⬅️ Адмін-панель','ap:home')))
        elif a[1]=='help': await m.answer(HELP,parse_mode=None,reply_markup=kb(('⬅️ Вітрина','ss:home')))
        elif a[1]=='tags': await m.answer('Познач лише підтверджені характеристики:\n/sstag АРТИКУЛ | male/female/unisex або - | spring/summer/autumn/winter/all_season або -\nДва знаки - видаляють ручне перевизначення.',parse_mode=None)
        elif a[1]=='new': await m.answer('/ssbanner Назва | Підзаголовок | Текст кнопки' if a[2]=='b' else '/sscollection Назва | manual\nРежими: manual, filtered, popular, new',parse_mode=None)
        elif a[1]=='list':
            kind=a[2]; offset=integer(a[3],0,100000)
            rows=await db(TABLES[kind],{'order':'sort_order.asc,id.asc','offset':str(offset),'limit':'11','select':'id,title,enabled,starts_at,ends_at'})
            buttons=[(('🟢 ' if visible(r) else '⚪ ')+f'#{r["id"]} '+r['title'][:45],f'ss:detail:{kind}:{r["id"]}') for r in rows[:10]]
            if offset: buttons.append(('⬅️ Назад',f'ss:list:{kind}:{max(0,offset-10)}'))
            if len(rows)>10:buttons.append(('Далі ➡️',f'ss:list:{kind}:{offset+10}'))
            buttons.append(('🏠 Вітрина','ss:home'))
            await m.answer(('Банери' if kind=='b' else 'Підбірки') if rows else 'Поки немає записів.',parse_mode=None,reply_markup=kb(*buttons))
        elif a[1]=='detail':await detail(m,a[2],integer(a[3]))
        elif a[1]=='enable':
            if a[4] not in ('0','1'):raise ValueError('Невірна дія.')
            await patch(a[2],integer(a[3]),{'enabled':a[4]=='1'})
            await detail(m,a[2],integer(a[3]))
    except ValueError as e: await m.answer(str(e),parse_mode=None)
    except Exception: logging.exception('Smart Store CRM action failed');await m.answer('Не вдалося виконати дію. Спробуй ще раз.',parse_mode=None)


COMMANDS=('ssbanner','ssbedit','sstarget','sscollection','sscedit','ssfilter','ssadd','ssremove','sstag','ssschedule','ssorder','ssenable','ssphoto')


def encode_image(raw):
    from PIL import Image, ImageOps
    if not 0<len(raw)<=10*1024*1024:raise ValueError('Фото завелике (до 10 МБ).')
    with Image.open(io.BytesIO(raw)) as im:
        if im.format not in ('JPEG','PNG','WEBP') or im.width*im.height>16000000:raise ValueError('Потрібне звичайне фото JPEG, PNG або WebP.')
        im=ImageOps.exif_transpose(im).convert('RGB'); im.thumbnail((1600,1600))
        for q in (85,70,50):
            out=io.BytesIO(); im.save(out,format='JPEG',quality=q,optimize=True)
            if out.tell()<=2097152:return out.getvalue()
    raise ValueError('Не вдалося стиснути фото.')


async def upload(m,uid,ident):
    await row('b',ident)
    source=m if m.photo else m.reply_to_message
    if not source or not source.photo:raise ValueError('Надішли фото з підписом /ssphoto ID або відповідай цією командою на фото.')
    if not source.from_user or source.from_user.id!=uid:raise ValueError('Використай своє фото.')
    photo=source.photo[-1]
    if photo.file_size and photo.file_size>10*1024*1024:raise ValueError('Фото завелике.')
    buf=io.BytesIO();await m.bot.download(photo,destination=buf,timeout=30)
    raw=await asyncio.to_thread(encode_image,buf.getvalue())
    images=await db('smart_store_banner_images',method='POST',body={'mime_type':'image/jpeg','image_data':'\\x'+raw.hex(),'created_by':uid})
    await patch('b',ident,{'image_id':images[0]['id']})


@router.message(Command(*COMMANDS))
@router.message(F.photo, F.caption.startswith('/ssphoto'))
async def command(m):
    if not authorized(m):return
    uid=m.from_user.id
    text=m.text or m.caption or ''; cmd,_,args=text.partition(' ');cmd=cmd.split('@')[0][1:]
    p=[x.strip() for x in args.split('|')]
    target=None
    try:
        if cmd=='ssbanner' and len(p)==3:
            r=await db(TABLES['b'],method='POST',body={'title':clean(p[0],100),'subtitle':clean(p[1],240,True),'button_text':clean(p[2],40),'created_by':uid});target=('b',r[0]['id'])
        elif cmd=='ssbedit' and len(p)==4:
            ident=integer(p[0]); await patch('b',ident,{'title':clean(p[1],100),'subtitle':clean(p[2],240,True),'button_text':clean(p[3],40)});target=('b',ident)
        elif cmd=='sstarget' and len(p) in (2,3):
            ident=integer(p[0]); mode=p[1]; payload={'target_type':mode,'target_product_key':None,'target_article':None,'target_collection_id':None}
            if mode=='catalog' and len(p)==2:pass
            elif mode=='product' and len(p)==3:
                prod=await resolve_article(p[2]);payload.update(target_product_key=prod['product_key'],target_article=prod['article'])
            elif mode=='collection' and len(p)==3:
                cid=integer(p[2]);await row('c',cid);payload['target_collection_id']=cid
            else:raise ValueError('Невірний перехід.')
            await patch('b',ident,payload);target=('b',ident)
        elif cmd=='sscollection' and len(p)==2 and p[1] in MODES:
            r=await db(TABLES['c'],method='POST',body={'title':clean(p[0],100),'mode':p[1],'created_by':uid});target=('c',r[0]['id'])
        elif cmd=='sscedit' and len(p)==4 and p[3] in MODES:
            ident=integer(p[0]); await patch('c',ident,{'title':clean(p[1],100),'description':clean(p[2],500,True),'mode':p[3]});target=('c',ident)
        elif cmd=='ssfilter' and len(p)==7:
            ident=integer(p[0]);brand=optional(p[1]);gender=optional(p[2]);season=optional(p[3]);lo=price(p[4]);hi=price(p[5]);limit=integer(p[6],1,50)
            if (gender and gender not in GENDERS) or (season and season not in SEASONS) or (lo is not None and hi is not None and Decimal(lo)>Decimal(hi)):raise ValueError('Некоректні фільтри.')
            await patch('c',ident,{'brand':clean(brand,120) if brand else None,'gender':gender,'season':season,'min_price':lo,'max_price':hi,'item_limit':limit});target=('c',ident)
        elif cmd=='ssadd' and len(p)==3:
            ident=integer(p[0]);r=await row('c',ident)
            if r['mode']!='manual':raise ValueError('Ручне додавання доступне в режимі manual.')
            product=await resolve_article(p[1]);await db('smart_store_collection_items',{'on_conflict':'collection_id,product_key,article'},'POST',{'collection_id':ident,**product,'sort_order':integer(p[2],0,100000)},True);target=('c',ident)
        elif cmd=='ssremove' and len(p)==2:
            ident=integer(p[0]);await row('c',ident)
            # Remove even when the item has disappeared from live inventory. Match locally.
            from smart_store import all_rows
            rows=await all_rows('smart_store_collection_items',{'collection_id':f'eq.{ident}','order':'product_key.asc,article.asc'})
            found=[r for r in rows if r['article'].casefold()==p[1].casefold()]
            if len(found)!=1:raise ValueError('Артикул не знайдено або неоднозначний.')
            r=found[0];await db('smart_store_collection_items',{'collection_id':f'eq.{ident}','product_key':'eq.'+r['product_key'],'article':'eq.'+r['article']},'DELETE');target=('c',ident)
        elif cmd=='sstag' and len(p)==3:
            prod=await resolve_article(p[0]);gender=optional(p[1]);season=optional(p[2])
            if (gender and gender not in GENDERS) or (season and season not in SEASONS):raise ValueError('Некоректні ознаки.')
            if gender or season:await db('smart_store_product_tags',{'on_conflict':'product_key,article'},'POST',{**prod,'gender':gender,'season':season,'updated_by':uid},True)
            else:await db('smart_store_product_tags',{k:'eq.'+v for k,v in prod.items()},'DELETE')
        elif cmd in ('ssschedule','ssorder','ssenable') and len(p)==(4 if cmd=='ssschedule' else 3) and p[0] in TABLES:
            kind=p[0];ident=integer(p[1]);payload=period(p[2],p[3]) if cmd=='ssschedule' else {'sort_order':integer(p[2],0,100000)} if cmd=='ssorder' else {'enabled':{'on':True,'off':False}[p[2]]}
            await patch(kind,ident,payload);target=(kind,ident)
        elif cmd=='ssphoto' and len(p)==1:
            ident=integer(p[0]);await upload(m,uid,ident);target=('b',ident)
        else:raise ValueError('Невірний формат команди. Відкрий «Вітрина» → «Усі команди».')
        await m.answer('✅ Збережено.',parse_mode=None)
        if target:await detail(m,*target)
    except (ValueError,ArithmeticError,KeyError) as e:await m.answer(str(e) if isinstance(e,ValueError) else 'Некоректні параметри.',parse_mode=None)
    except Exception:logging.exception('Smart Store CRM command failed');await m.answer('Не вдалося зберегти. Перевір параметри або спробуй ще раз.',parse_mode=None)
