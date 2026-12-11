"""Business order management using existing transactional order/payment RPCs."""
import re
import asyncio
import logging
from decimal import Decimal
from admin_finance import api
from admin_reports import admins
from orders import get_order, update_order_status, STATUS_TRANSITIONS
from order_admin import order_locks, sync_admin_messages, CUSTOMER_MESSAGES
from loyalty import _rpc

LIST_FIELDS = "id,status,product_name,article,size,customer_name,phone,price,final_price,created_at,payment_status,paid_amount,np_ttn,np_return_status"
DETAIL_FIELDS = LIST_FIELDS.split(",") + ["username","city","warehouse","payment_method","np_status_text","np_return_ttn","np_return_status_text","original_price","personal_discount_amount","promo_discount_amount","bonus_used","cashback_amount","cashback_awarded"]
CATEGORIES={"all":None,"new":"eq.new","active":"in.(accepted,shipped)","completed":"eq.completed","cancelled":"eq.cancelled","returns":None}
SEARCH_FIELDS=("product_name","article","customer_name","phone","np_ttn")
LIMIT=20


def clean_order(o,detail=False):
    keys=DETAIL_FIELDS if detail else LIST_FIELDS.split(",")
    data={k:o.get(k) for k in keys}
    data["id"]=str(o["id"])
    if detail:
        data["actions"]=sorted(STATUS_TRANSITIONS.get(o["status"],set()))
        if o.get("np_return_status")!="none" or o.get("np_return_ttn"):
            data["actions"]=[]
        data["can_pay"]=o["status"] in ("new","accepted","shipped") and o.get("final_price") is not None
    return data


async def listing(uid,query):
    if uid not in admins():
        raise PermissionError
    category=query.get("category","all")
    if category not in CATEGORIES:
        raise ValueError("invalid_category")
    offset=int(query.get("offset","0"))
    if not 0<=offset<=100000:
        raise ValueError("invalid_offset")
    q=query.get("q","").strip()
    if len(q)>80 or (q and not re.fullmatch(r"[\w\s+\-.'’@#]+",q)):
        raise ValueError("invalid_search")
    params={"select":LIST_FIELDS,"order":"id.desc","limit":str(LIMIT+1),"offset":str(offset)}
    if CATEGORIES[category]:
        params["status"]=CATEGORIES[category]
    if category=="returns":
        params["np_return_status"]="neq.none"
    if q:
        terms=[f'{field}.ilike.*{q}*' for field in SEARCH_FIELDS]
        oid=q.lstrip("#")
        if oid.isdecimal() and oid.isascii() and len(oid)<=18:
            terms.insert(0,f"id.eq.{int(oid)}")
        params["or"]="("+",".join(terms)+")"
    rows=await api("GET","orders",params)
    return {"items":[clean_order(o) for o in rows[:LIMIT]],"next_offset":offset+LIMIT if len(rows)>LIMIT else None}


def order_id(raw):
    if not isinstance(raw,str) or not re.fullmatch(r"[1-9][0-9]{0,17}",raw):
        raise ValueError("invalid_order_id")
    return int(raw)


async def detail(uid,raw):
    if uid not in admins():
        raise PermissionError
    o=await get_order(order_id(raw))
    return clean_order(o,True) if o else None


async def change(uid,body,bot):
    if uid not in admins():
        raise PermissionError
    if not isinstance(body,dict):
        raise ValueError("invalid_body")
    oid=order_id(body.get("id"))
    kind=body.get("kind")
    if kind not in ("status","payment"):
        raise ValueError("invalid_action")
    async with order_locks.setdefault(oid,asyncio.Lock()):
        o=await get_order(oid)
        if not o or o["status"]!=body.get("expected_status"):
            return {"ok":False,"error":"order_changed"}
        if kind=="payment":
            raw=body.get("amount")
            if not isinstance(raw,str) or not re.fullmatch(r"[0-9]{1,10}(?:[.,][0-9]{1,2})?",raw):
                raise ValueError("invalid_amount")
            amount=Decimal(raw.replace(",","."))
            if o["status"] not in ("new","accepted","shipped") or o.get("final_price") is None or amount<=0 or not Decimal(str(o.get("paid_amount") or 0))<=amount<=Decimal(str(o["final_price"])):
                return {"ok":False,"error":"payment_unavailable"}
            result=await _rpc("confirm_order_payment",{"p_order_id":oid,"p_paid_amount":str(amount),"p_admin_id":uid},timeout=30,mutation=True)
            if not isinstance(result,dict) or result.get("success") is not True:
                return {"ok":False,"error":"payment_unconfirmed"}
            current=await get_order(oid)
            return {"ok":True,"order":clean_order(current,True) if current else None}
        action=body.get("status")
        if action not in STATUS_TRANSITIONS.get(o["status"],set()) or o.get("np_return_status")!="none" or o.get("np_return_ttn"):
            return {"ok":False,"error":"status_unavailable"}
        updated=await update_order_status(oid,action)
        if not updated:
            return {"ok":False,"error":"order_changed"}
        warning=False
        # Same transactional function as Telegram; only notify after a successful transition.
        try:
            await sync_admin_messages(bot,updated,None)
        except Exception:
            warning=True
            logging.warning("Web order keyboard sync failed: %s",oid)
        text=CUSTOMER_MESSAGES[action].format(id=oid)
        if action=="completed" and updated.get("cashback_awarded"):
            text+=f"\n💎 Нараховано кешбек: {updated['cashback_amount']} грн."
        if action in ("completed","cancelled") and Decimal(str(updated.get("bonus_used") or 0))>0:
            label="Списано бонусів" if action=="completed" else "Розблоковано бонусів"
            text+=f"\n💎 {label}: {updated['bonus_used']} грн."
        if action=="cancelled" and updated.get("promo_id"):
            text+="\n🎟 Промокод звільнено. Повторне використання можливе за умовами акції."
        reward=updated.get("referral_reward") if action=="completed" else None
        if isinstance(reward,dict) and reward.get("referred_id")==updated["user_id"] and reward.get("amount")==50:
            text+="\n🎁 Нараховано 50 бонусів за запрошення."
            try:
                await bot.send_message(reward["referrer_id"],"🎁 Твій друг виконав перше замовлення! Нараховано 50 бонусів.",parse_mode=None)
            except Exception:
                warning=True
        if action!="cancelled":
            text+="\n\nДякуємо, що обираєш SHOESSELLER! 👟"
        try:
            await bot.send_message(updated["user_id"],text,parse_mode=None)
        except Exception:
            warning=True
            logging.warning("Web order customer notification failed: %s",oid)
        return {"ok":True,"order":clean_order(updated,True),"notification_warning":warning}


ORDERS_CSS = """
.orders-tools{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px}.orders-tools input,.order-pay input{min-width:0;width:100%;background:#25252c;border:1px solid var(--border);border-radius:11px;color:inherit;padding:12px;font:inherit}.order-filters{display:flex;gap:6px;overflow-x:auto;margin:12px 0;padding-bottom:5px}.order-filters button{white-space:nowrap;flex-shrink:0;font-size:12px;padding:8px 11px}.order-filters button.active{color:#ff6173;border-color:#72343e;background:#322128}.order-list{display:grid;gap:9px}.order-card{display:block;text-align:left;width:100%;background:#19191e;border:1px solid var(--border);border-radius:14px;padding:13px}.order-card strong{display:block;margin:8px 0;overflow-wrap:anywhere}.order-top,.order-bottom{display:flex;align-items:center;justify-content:space-between;gap:8px}.order-badge{display:inline-block;font-size:11px;border-radius:8px;padding:5px 8px;background:#303039;color:#e2e2e8;white-space:nowrap}.order-badge.new{background:#39252c;color:#ff7b8b}.order-badge.accepted{background:#3c3421;color:#efc973}.order-badge.completed{background:#21352c;color:#8fe0a9}.order-badge.cancelled{background:#35262b;color:#d7a1aa}.order-badge.shipped{background:#253345;color:#9ac8fb}.order-bottom{margin-top:8px}.order-bottom b{font-size:17px}.order-detail-line{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr);gap:10px;padding:8px 0;border-bottom:1px solid #292930;font-size:13px;overflow-wrap:anywhere}.order-detail-line span:first-child{color:var(--muted)}.order-detail-line span:last-child{text-align:right}.order-action-row{display:flex;flex-wrap:wrap;gap:8px}.order-action-row button{flex:1 1 120px}.order-pay{display:grid;gap:8px}.orders-pages{display:flex;justify-content:space-between;margin:12px 0;gap:8px}.order-contact{color:#ff6474}.order-back{margin-bottom:8px}.order-info{font-size:12px;color:var(--muted);line-height:1.5}.order-card:focus-visible,.order-filters button:focus-visible{outline:2px solid var(--red)}
"""
ORDERS_JS = """
const orderLabels={new:'Нове',accepted:'Прийнято',shipped:'Відправлено',completed:'Виконано',cancelled:'Скасовано'};
const orderActions={accepted:'Прийняти',shipped:'Відправлено',completed:'Виконано',cancelled:'Скасувати'};
const orderPayments={unconfirmed:'Не підтверджено',partially_paid:'Частково оплачено',paid:'Оплачено'};
let orderCategory='all',orderSearch='',orderOffset=0,orderSelected=null;
function orderDate(s){if(!s)return '—';const d=new Date(s);return Number.isFinite(+d)?new Intl.DateTimeFormat('uk-UA',{timeZone:'Europe/Kyiv',dateStyle:'short',timeStyle:'short'}).format(d):'—';}
function orderBadge(o){return node('span','order-badge '+(Object.hasOwn(orderLabels,o.status)?o.status:''),orderLabels[o.status]||o.status);}
function orderValue(o){return cash(o.final_price??o.price);}
function orderLines(title,items){const b=block(title);for(const [k,v] of items){const r=node('div','order-detail-line');r.append(node('span','',k),node('span','',String(v??'—')));b.append(r);}return b;}
function openOrder(id){orderSelected=id;load();}
function backOrders(){orderSelected=null;load();}
function showOrders(d){const tools=node('div','orders-tools'),input=node('input'),search=node('button','','Знайти');input.type='search';input.placeholder='№, ім’я, телефон, артикул, ТТН';input.setAttribute('aria-label','Пошук замовлень');input.maxLength=80;input.value=orderSearch;function apply(){orderSearch=input.value.trim();orderOffset=0;load();}search.addEventListener('click',apply);input.addEventListener('keydown',e=>{if(e.key==='Enter')apply();});tools.append(input,search);panel.append(tools);const filters=node('div','order-filters');for(const [key,title] of [['all','Усі'],['new','Нові'],['active','Активні'],['completed','Виконані'],['cancelled','Скасовані'],['returns','Повернення']]){const b=node('button',key===orderCategory?'active':'',title);b.addEventListener('click',()=>{orderCategory=key;orderOffset=0;load();});filters.append(b);}panel.append(filters);const list=node('div','order-list');for(const o of d.items){const b=node('button','order-card'),top=node('div','order-top'),bottom=node('div','order-bottom');top.append(node('span','muted','#'+o.id+' · '+orderDate(o.created_at)),orderBadge(o));bottom.append(node('span','muted',(o.customer_name||'—')+' · '+(orderPayments[o.payment_status]||'Не підтверджено')),node('b','',orderValue(o)));b.append(top,node('strong','',o.product_name||'Товар'),node('div','muted','Артикул '+(o.article||'—')+' · розмір '+(o.size||'—')),bottom);if(o.np_return_status&&o.np_return_status!=='none')b.append(node('p','order-info','Є ознаки повернення'));b.addEventListener('click',()=>openOrder(o.id));list.append(b);}if(!d.items.length){const empty=node('div','empty-chart');empty.append(node('strong','','Замовлень немає'),node('span','','Нові замовлення з магазину з’являться тут.'));list.append(empty);}panel.append(list);const pages=node('div','orders-pages');if(orderOffset>0){const prev=node('button','','← Назад');prev.addEventListener('click',()=>{orderOffset=Math.max(0,orderOffset-20);load();});pages.append(prev);}if(d.next_offset!==null){const next=node('button','','Далі →');next.addEventListener('click',()=>{orderOffset=d.next_offset;load();});pages.append(next);}panel.append(pages);}
async function submitOrder(o,body,button){button.disabled=true;try{const r=await(await request('order-change',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:o.id,expected_status:o.status,...body})})).json();if(!r.ok)throw new Error('Дію не підтверджено. Онови замовлення.');await load();if(tab==='orders')msg(r.notification_warning?'Збережено, але не всі сповіщення доставлені.':'Зміни збережено.');}catch(e){if(tab==='orders')msg(e.message+' Перевір актуальний стан перед повтором.');}finally{button.disabled=false;}}
function showOrder(o){const back=node('button','order-back','← До списку');back.addEventListener('click',backOrders);panel.append(back);const h=block('Замовлення №'+o.id),top=node('div','order-top');top.append(node('strong','',orderValue(o)),orderBadge(o));h.append(top,node('p','',o.product_name||'Товар'),node('p','muted',orderDate(o.created_at)));orderLines('Товар',[['Артикул',o.article],['Розмір',o.size],['Початкова ціна',o.original_price==null?'—':cash(o.original_price)],['Персональна знижка',cash(o.personal_discount_amount||0)],['Промокод',cash(o.promo_discount_amount||0)],['Бонуси',cash(o.bonus_used||0)],['До сплати',orderValue(o)],['Кешбек',cash(o.cashback_amount||0)]]);const client=orderLines('Отримувач',[['Ім’я',o.customer_name],['Телефон',o.phone],['Місто',o.city],['Відділення',o.warehouse],['Telegram',o.username?'@'+o.username:'—']]);if(o.phone&&/^\\+?[0-9 ()-]{7,25}$/.test(o.phone)){const a=node('a','order-contact','Зателефонувати');a.href='tel:'+o.phone.replace(/[^+0-9]/g,'');client.append(a);}if(o.username&&/^[A-Za-z0-9_]{5,32}$/.test(o.username)){const a=node('a','order-contact','Написати в Telegram');a.href='https://t.me/'+o.username;a.target='_blank';a.rel='noopener noreferrer';a.style.display='block';a.style.marginTop='8px';client.append(a);}
const pay=orderLines('Оплата',[['Спосіб',o.payment_method],['Статус',orderPayments[o.payment_status]||'Не підтверджено'],['Отримано',cash(o.paid_amount||0)],['Залишок',o.final_price==null?'—':cash(Math.max(0,Number(o.final_price)-Number(o.paid_amount||0)))]]);if(o.can_pay){const form=node('div','order-pay'),input=node('input'),b=node('button','primary','Підтвердити оплату');input.inputMode='decimal';input.placeholder='Загальна отримана сума, грн';input.setAttribute('aria-label','Загальна отримана сума');input.value=Number(o.paid_amount||0)>0?String(o.paid_amount):'';form.append(node('p','order-info','Вкажи загальну фактично отриману суму, а не окремий платіж.'),input,b);b.addEventListener('click',()=>{const amount=input.value.trim();if(!/^[0-9]{1,10}(?:[.,][0-9]{1,2})?$/.test(amount)){msg('Введи коректну суму.');return;}if(confirm('Підтвердити фактичне надходження '+amount+' грн?'))submitOrder(o,{kind:'payment',amount},b);});pay.append(form);}
orderLines('Доставка та повернення',[['ТТН',o.np_ttn],['Статус доставки',o.np_status_text],['ТТН повернення',o.np_return_ttn],['Статус повернення',o.np_return_status_text||o.np_return_status]]);const a=block('Дії із замовленням'),row=node('div','order-action-row');for(const key of o.actions||[]){const b=node('button',key==='accepted'?'primary':'',orderActions[key]||key);b.addEventListener('click',()=>{const warning=key==='cancelled'&&Number(o.paid_amount||0)>0?' Кошти автоматично не повертаються.':'';if(confirm('Змінити статус: '+orderActions[key]+'?'+warning))submitOrder(o,{kind:'status',status:key},b);});row.append(b);}a.append(row);if(!o.actions?.length)a.append(node('p','order-info','Немає доступних переходів. Для повернень використовуй CRM у Telegram.'));a.append(node('p','order-info','Редагування ТТН і оформлення повернення поки доступні через Telegram CRM.'));}
async function renderOrders(signal,current){const path=orderSelected?'order-detail?id='+encodeURIComponent(orderSelected):'orders?'+new URLSearchParams({category:orderCategory,q:orderSearch,offset:String(orderOffset)});const d=await(await request(path,{signal})).json();if(current!==seq)return;if(orderSelected)showOrder(d);else showOrders(d);markUpdated();msg('');}
"""
