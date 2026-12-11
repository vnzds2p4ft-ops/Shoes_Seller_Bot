"""Private customer workspace backed by the shared Telegram database."""
import asyncio
import re
import uuid
import logging
from admin_reports import admins
from admin_finance import api
from loyalty import _rpc, get_personal_discount, set_personal_discount

FIELDS="user_id,username,first_name,last_name,first_seen,last_seen,is_blocked,broadcast_subscribed"
FILTERS={"all","buyers","subscribed","blocked"}
LIMIT=20

def require(uid):
    if uid not in admins():raise PermissionError

def ident(raw):
    if not isinstance(raw,str) or not re.fullmatch(r"[1-9][0-9]{0,18}",raw) or int(raw)>=2**63:
        raise ValueError("invalid_id")
    return int(raw)

async def listing(uid,query):
    require(uid)
    q=query.get("q","").strip()
    category=query.get("category","all")
    offset=int(query.get("offset","0"))
    if len(q)>100 or category not in FILTERS or not 0<=offset<=100000:
        raise ValueError("invalid_filter")
    rows=await _rpc("admin_customer_list",{"p_search":q,"p_offset":offset,"p_filter":category},timeout=20)
    if not isinstance(rows,list):raise RuntimeError("invalid_customer_list")
    return {"items":rows[:LIMIT],"next_offset":offset+LIMIT if len(rows)>LIMIT else None}

async def detail(uid,query):
    require(uid)
    cid=ident(query.get("id"))
    offset=int(query.get("offset","0"))
    if not 0<=offset<=100000:raise ValueError("invalid_offset")
    params={"user_id":f"eq.{cid}"}
    users=await api("GET","bot_users",{**params,"select":FIELDS,"limit":"1"})
    if not users:return None
    contact,accounts,addresses,orders,notes,summary,discount=await asyncio.gather(
        api("GET","mini_app_contacts",{**params,"select":"customer_name,phone,updated_at","limit":"1"}),
        api("GET","loyalty_accounts",{**params,"select":"balance,reserved_balance,is_active","limit":"1"}),
        api("GET","mini_app_addresses",{**params,"select":"label,city,warehouse,is_default","order":"is_default.desc,id.desc","limit":"20"}),
        api("GET","orders",{**params,"select":"id,status,created_at,product_name,size,final_price,price,customer_name,phone,np_return_status","order":"id.desc","limit":"21","offset":str(offset)}),
        api("GET","admin_customer_notes",{**params,"select":"id,note,created_at","order":"id.desc","limit":"30"}),
        _rpc("admin_customer_summary",{"p_user_id":cid},timeout=20),
        get_personal_discount(cid))
    return {"user":{**users[0],"user_id":str(cid)},"contact":contact[0] if contact else None,"account":accounts[0] if accounts else None,"addresses":addresses,"orders":[{**o,"id":str(o["id"])} for o in orders[:LIMIT]],"notes":notes,"summary":summary,"discount":discount,"next_offset":offset+LIMIT if len(orders)>LIMIT else None}

async def change(uid,body,bot):
    require(uid)
    if not isinstance(body,dict):raise ValueError("invalid_body")
    cid=ident(body.get("id"))
    if not await api("GET","bot_users",{"user_id":f"eq.{cid}","select":"user_id","limit":"1"}):
        return {"ok":False}
    action=body.get("action")
    if action=="note":
        note=body.get("note")
        if not isinstance(note,str) or not 1<=len(note.strip())<=1000:raise ValueError("invalid_note")
        raw=body.get("request_key")
        if not isinstance(raw,str):raise ValueError("invalid_key")
        key=str(uuid.UUID(raw))
        rows=await api("POST","admin_customer_notes",{"on_conflict":"request_key"},{"user_id":cid,"admin_id":uid,"note":note.strip(),"request_key":key},"resolution=ignore-duplicates,return=representation")
        if not rows:
            existing=await api("GET","admin_customer_notes",{"request_key":"eq."+key,"user_id":f"eq.{cid}","admin_id":f"eq.{uid}","select":"note","limit":"1"})
            if not existing or existing[0]["note"]!=note.strip():return {"ok":False}
        return {"ok":True}
    if action=="discount":
        percent=body.get("percent");expected=body.get("expected")
        if type(percent) is not int or percent not in (0,5,7,10,12) or type(expected) is not int or expected not in (0,5,7,10,12):
            raise ValueError("invalid_discount")
        old=await get_personal_discount(cid)
        if old!=expected:return {"ok":False,"error":"changed"}
        if old==percent:return {"ok":True}
        await set_personal_discount(cid,percent,uid)
        warning=False
        try:
            text=(f"🏷 Твоя персональна знижка — {percent}%! Кешбек не нараховується, накопичені бонуси доступні. Загальна знижка до 500 грн." if percent else "🏷 Персональну знижку скасовано. Кешбек знову доступний за умовами бонусної програми.")
            await bot.send_message(cid,text,parse_mode=None)
        except Exception:
            warning=True
            logging.warning("Customer discount notification failed")
        return {"ok":True,"notification_warning":warning}
    raise ValueError("invalid_action")


CUSTOMERS_CSS = """
.customer-list{display:grid;gap:9px}.customer-card{text-align:left;width:100%;padding:14px;background:#19191e;border:1px solid var(--border);border-radius:14px}.customer-name{display:flex;gap:10px;align-items:center}.customer-avatar{display:grid;place-items:center;width:42px;height:42px;flex-shrink:0;border-radius:14px;background:#322128;color:#ff8190;font-weight:750;font-size:17px}.customer-name strong{display:block;overflow-wrap:anywhere}.customer-kpis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:12px}.customer-kpis span{display:block;font-size:10px;color:var(--muted)}.customer-kpis b{display:block;margin-top:5px;font-size:15px;overflow-wrap:anywhere}.customer-note{white-space:pre-wrap;overflow-wrap:anywhere;background:#23232b;border-radius:10px;padding:11px;margin:8px 0;font-size:13px}.customer-note small{display:block;margin-bottom:6px;color:var(--muted);font-size:10px}.customer-filters{display:flex;gap:6px;overflow-x:auto;margin:10px 0;padding-bottom:4px}.customer-filters button{font-size:12px;white-space:nowrap;flex-shrink:0}.customer-filters button.active{color:#ff8190;border-color:#7b3946}.customer-contact{display:inline-block;color:#ff8190;margin:10px 12px 0 0}.customer-history button{margin:7px 0;width:100%;text-align:left}.customer-form{display:grid;gap:8px}.customer-form textarea{width:100%;min-height:90px;resize:vertical;background:#25252c;color:inherit;border:1px solid var(--border);border-radius:10px;padding:10px;font:inherit}
"""
CUSTOMERS_JS = """
let customerCategory='all',customerSearch='',customerOffset=0,customerSelected=null,customerOrderOffset=0;
function customerName(u){return [u.first_name,u.last_name].filter(Boolean).join(' ')||u.customer_name||u.username||'Клієнт';}
function customerAvatar(u){const name=customerName(u);return node('div','customer-avatar',Array.from(name)[0]?.toUpperCase()||'К');}
function customerPages(offset,next,callback){const p=node('div','orders-pages');if(offset>0){const b=node('button','','← Назад');b.addEventListener('click',()=>callback(Math.max(0,offset-20)));p.append(b);}if(next!==null){const b=node('button','','Далі →');b.addEventListener('click',()=>callback(next));p.append(b);}return p;}
function showCustomers(d){const controls=node('div','orders-tools'),q=node('input'),go=node('button','primary','Знайти');q.type='search';q.maxLength=100;q.placeholder='Ім’я, @username, телефон або ID';q.setAttribute('aria-label','Пошук клієнта');q.value=customerSearch;function apply(){customerSearch=q.value.trim().replace(/^@/,'');customerOffset=0;load();}go.addEventListener('click',apply);q.addEventListener('keydown',e=>{if(e.key==='Enter')apply();});controls.append(q,go);panel.append(controls);const filters=node('div','customer-filters');for(const [key,title] of [['all','Усі'],['buyers','Покупці'],['subscribed','Підписані'],['blocked','Заблокували бота']]){const b=node('button',key===customerCategory?'active':'',title);b.addEventListener('click',()=>{customerCategory=key;customerOffset=0;load();});filters.append(b);}panel.append(filters);const list=node('div','customer-list');for(const u of d.items){const card=node('button','customer-card'),top=node('div','customer-name'),copy=node('div');copy.append(node('strong','',customerName(u)),node('div','muted',u.username?'@'+u.username:'ID '+u.user_id),node('div','muted',u.is_blocked?'Бот заблоковано':u.broadcast_subscribed?'Підписаний на розсилки':'Без підписки'));top.append(customerAvatar(u),copy);const kpis=node('div','customer-kpis');for(const [label,value] of [['Замовлення',u.orders],['Оборот',cash(u.turnover)],['Знижка',u.discount+'%']]){const x=node('div');x.append(node('span','',label),node('b','',String(value)));kpis.append(x);}card.append(top,kpis);card.addEventListener('click',()=>{customerSelected=u.user_id;customerOrderOffset=0;load();});list.append(card);}if(!d.items.length)list.append(node('p','empty-chart','Клієнтів за фільтром немає.'));panel.append(list,customerPages(customerOffset,d.next_offset,offset=>{customerOffset=offset;load();}));}
async function saveCustomer(body,b){b.disabled=true;try{const r=await(await request('customer-change',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();if(!r.ok)throw Error('Дію не підтверджено. Онови картку.');if(tab==='customers'&&customerSelected===body.id){await load();msg(r.notification_warning?'Збережено, але клієнт не отримав сповіщення.':'Зміни збережено.');}}catch(e){msg(e.message);}finally{b.disabled=false;}}
function showCustomer(d){const u=d.user,s=d.summary,id=u.user_id,back=node('button','order-back','← До клієнтів');back.addEventListener('click',()=>{customerSelected=null;load();});panel.append(back);const h=block(customerName(u)),top=node('div','customer-name'),copy=node('div');copy.append(node('strong','',u.username?'@'+u.username:'ID '+id),node('p','muted','Реєстрація: '+orderDate(u.first_seen)));top.append(customerAvatar(u),copy);h.append(top);grid([['Замовлення',s.orders],['Виконані',s.completed],['Оборот',cash(s.turnover)],['Середній чек',s.completed?cash(Number(s.turnover)/s.completed):'—'],['Скасовані',s.cancelled],['З ознаками повернення',s.returns]]);const c=orderLines('Контакти',[['Telegram ID',id],['Ім’я отримувача',d.contact?.customer_name],['Телефон',d.contact?.phone],['Остання активність',orderDate(u.last_seen)],['Розсилки',u.is_blocked?'Бот заблоковано':u.broadcast_subscribed?'Підписаний':'Не підписаний']]);if(u.username&&/^[A-Za-z0-9_]{5,32}$/.test(u.username)){const a=node('a','customer-contact','Написати в Telegram');a.href='https://t.me/'+u.username;a.target='_blank';a.rel='noopener noreferrer';c.append(a);}if(d.contact?.phone&&/^[+0-9 ()-]{7,25}$/.test(d.contact.phone)){const a=node('a','customer-contact','Зателефонувати');a.href='tel:'+d.contact.phone.replace(/[^+0-9]/g,'');c.append(a);}
const a=block('Збережені адреси');for(const x of d.addresses)a.append(node('p','order-info',(x.is_default?'★ ':'')+(x.label||'')+' · '+(x.city||'')+' · '+(x.warehouse||'')));if(!d.addresses.length)a.append(node('p','muted','Адреси не збережено.'));const l=orderLines('Лояльність',[['Баланс',d.account?cash(d.account.balance):'—'],['Зарезервовано',d.account?cash(d.account.reserved_balance):'—'],['Поточна знижка',d.discount+'%']]);const sel=catSelect([['0','Без знижки'],['5','5%'],['7','7%'],['10','10%'],['12','12%']],String(d.discount),'Персональна знижка'),save=node('button','full primary','Зберегти знижку');l.append(sel,save,node('p','muted','З персональною знижкою кешбек не нараховується. Загальна знижка — до 500 грн.'));save.addEventListener('click',()=>{if(Number(sel.value)===d.discount){msg('Знижка не змінилася.');return;}if(confirm('Змінити персональну знижку на '+sel.value+'% та повідомити клієнта?'))saveCustomer({action:'discount',id,percent:Number(sel.value),expected:d.discount},save);});
bonusSection(d);
const history=block('Історія замовлень');history.classList.add('customer-history');for(const o of d.orders){const b=node('button','','#'+o.id+' · '+(o.product_name||'Товар')+' · '+orderValue(o)+' · '+(orderLabels[o.status]||o.status));b.addEventListener('click',()=>{activateTab('orders');orderSelected=o.id;load();});history.append(b);}if(!d.orders.length)history.append(node('p','muted','Замовлень немає.'));history.append(customerPages(customerOrderOffset,d.next_offset,offset=>{customerOrderOffset=offset;load();}));
const n=block('Внутрішні нотатки'),form=node('div','customer-form'),input=node('textarea'),add=node('button','primary','Додати нотатку');input.maxLength=1000;input.placeholder='Наприклад, бажаний розмір або домовленість';input.setAttribute('aria-label','Внутрішня нотатка');form.append(input,add);n.append(form,node('p','muted','Нотатки бачать тільки адміністратори. Останні 30 записів.'));let requestKey=null,previous='';add.addEventListener('click',()=>{const value=input.value.trim();if(!value){msg('Введи нотатку.');return;}if(previous!==value||!requestKey){requestKey=crypto.randomUUID();previous=value;}saveCustomer({action:'note',id,note:value,request_key:requestKey},add);});for(const r of d.notes){const item=node('div','customer-note');item.append(node('small','',orderDate(r.created_at)),node('div','',r.note));n.append(item);}note('Оборот за виконаними замовленнями без ознак повернення, не прибуток.');}
async function renderCustomers(signal,current){let d;if(customerSelected){d=await(await request('customer-detail?'+new URLSearchParams({id:customerSelected,offset:String(customerOrderOffset)}),{signal})).json();if(current!==seq)return;showCustomer(d);}else{d=await(await request('customers?'+new URLSearchParams({q:customerSearch,category:customerCategory,offset:String(customerOffset)}),{signal})).json();if(current!==seq)return;showCustomers(d);}markUpdated();msg('');}
"""
