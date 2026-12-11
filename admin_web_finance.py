"""Web financial workspace: actual records, never changes payment or loyalty state."""
import asyncio
import uuid
from decimal import Decimal
from datetime import date, datetime
from admin_finance import api, amount, positive_id, closed_order, CATEGORIES
from admin_stats import KYIV
from admin_reports import admins

LIMIT=20

def require(uid):
    if uid not in admins(): raise PermissionError

def offset_value(query):
    offset=int(query.get("offset","0"))
    if not 0<=offset<=100000: raise ValueError("invalid_offset")
    return offset

def ident(raw):
    if not isinstance(raw,str):raise ValueError("invalid_id")
    return positive_id(raw)

def value(raw):
    if not isinstance(raw,str) or not raw.strip() or len(raw)>30:raise ValueError("invalid_amount")
    return amount(raw.strip())

def key_for(body,action):
    raw=body.get("key")
    if not isinstance(raw,str):raise ValueError("invalid_key")
    return "web:finance:"+action+":"+str(uuid.UUID(raw))

async def order_detail(uid,query):
    require(uid)
    oid=ident(query.get("id"))
    offset=offset_value(query)
    orders=await api("GET","orders",{"id":f"eq.{oid}","select":"id,status,np_return_status,product_key,article,price,final_price,paid_amount,payment_status,product_name","limit":"1"})
    if not orders:return None
    o=orders[0]
    history=await api("GET","analytics_order_finance",{"order_id":f"eq.{oid}","select":"id,purchase_cost,received,customer_refund,supplier_recovery,settled,recorded_at","order":"id.desc","offset":str(offset),"limit":str(LIMIT+1)})
    latest=history[0] if offset==0 and history else None
    costs=[]
    if o.get("product_key") and o.get("article") is not None:
        costs=await api("GET","admin_catalog_costs",{"product_key":"eq."+o["product_key"],"article":"eq."+o["article"],"select":"purchase_cost,updated_at","limit":"1"})
    return {"id":str(oid),"can_close":closed_order(o),"paid_amount":o.get("paid_amount"),"payment_status":o.get("payment_status"),"price":o.get("final_price") if o.get("final_price") is not None else o.get("price"),"catalog_cost":costs[0]["purchase_cost"] if costs else None,"latest":latest,"items":[{**r,"id":str(r["id"])} for r in history[:LIMIT]],"next_offset":offset+LIMIT if len(history)>LIMIT else None}

async def expenses(uid,query):
    require(uid)
    offset=offset_value(query)
    category=query.get("category","all")
    state=query.get("state","active")
    if category not in ("all",*CATEGORIES) or state not in ("all","active","voided"):raise ValueError("invalid_filter")
    params={"select":"id,expense_date,category,amount,note,voided_at,recorded_at","order":"expense_date.desc,id.desc","limit":str(LIMIT+1),"offset":str(offset)}
    if category!="all":params["category"]="eq."+category
    if state!="all":params["voided_at"]="is.null" if state=="active" else "not.is.null"
    rows=await api("GET","analytics_expenses",params)
    return {"items":[{**r,"id":str(r["id"])} for r in rows[:LIMIT]],"next_offset":offset+LIMIT if len(rows)>LIMIT else None,"categories":CATEGORIES,"today":datetime.now(KYIV).date().isoformat()}

async def insert_once(table,payload,fields):
    rows=await api("POST",table,{"on_conflict":"request_key"},payload,"resolution=ignore-duplicates,return=representation")
    if rows:return {"ok":True,"duplicate":False,"id":str(rows[0]["id"])}
    existing=await api("GET",table,{"request_key":"eq."+payload["request_key"],"select":"id,"+",".join(fields),"limit":"1"})
    if not existing:return {"ok":False}
    row=existing[0]
    numeric={"purchase_cost","received","customer_refund","supplier_recovery","amount"}
    for k in fields:
        if k in numeric:
            if Decimal(str(row[k]))!=Decimal(str(payload[k])):return {"ok":False}
        elif row[k]!=payload[k]:return {"ok":False}
    return {"ok":True,"duplicate":True,"id":str(row["id"])}

async def change(uid,body):
    require(uid)
    if not isinstance(body,dict):raise ValueError("invalid_body")
    action=body.get("action")
    if action=="cost":
        oid=ident(body.get("id"))
        cost,received,refund,recovery=[value(body.get(k)) for k in ("purchase_cost","received","customer_refund","supplier_recovery")]
        settled=body.get("settled")
        if type(settled) is not bool or refund>received or recovery>cost:raise ValueError("invalid_finance")
        key=key_for(body,action)
        payload={"order_id":oid,"purchase_cost":str(cost),"received":str(received),"customer_refund":str(refund),"supplier_recovery":str(recovery),"settled":settled,"admin_id":uid,"request_key":key}
        fields=["order_id","purchase_cost","received","customer_refund","supplier_recovery","settled","admin_id"]
        # Retries of the same immutable record are accepted even if order state changed.
        existing=await api("GET","analytics_order_finance",{"request_key":"eq."+key,"select":"id","limit":"1"})
        if not existing:
            orders=await api("GET","orders",{"id":f"eq.{oid}","select":"id,status,np_return_status","limit":"1"})
            if not orders or (settled and not closed_order(orders[0])):return {"ok":False,"error":"order_not_closed"}
        return await insert_once("analytics_order_finance",payload,fields)
    if action=="expense":
        category=body.get("category");note=body.get("note");raw=body.get("date")
        if category not in CATEGORIES or not isinstance(note,str) or not 1<=len(note.strip())<=200 or not isinstance(raw,str):raise ValueError("invalid_expense")
        day=date.fromisoformat(raw);v=value(body.get("amount"))
        if day>datetime.now(KYIV).date() or v<=0:raise ValueError("invalid_expense")
        payload={"expense_date":day.isoformat(),"category":category,"amount":str(v),"note":note.strip(),"admin_id":uid,"request_key":key_for(body,action)}
        return await insert_once("analytics_expenses",payload,["expense_date","category","amount","note","admin_id"])
    if action=="void":
        eid=ident(body.get("id"))
        rows=await api("PATCH","analytics_expenses",{"id":f"eq.{eid}","voided_at":"is.null"},{"voided_at":datetime.now(KYIV).isoformat(),"voided_by":uid},"return=representation")
        if rows:return {"ok":True}
        existing=await api("GET","analytics_expenses",{"id":f"eq.{eid}","select":"id,voided_at","limit":"1"})
        return {"ok":bool(existing and existing[0]["voided_at"])}
    raise ValueError("invalid_action")


FINANCE_CSS = """
.fin-tabs{display:flex;gap:8px;margin:0 0 12px}.fin-tabs button{flex:1;font-size:12px}.fin-tabs .active{color:#ff8190;border-color:#7b3946}.fin-form{display:grid;gap:9px}.fin-form label{display:grid;gap:5px;color:var(--muted);font-size:12px}.fin-form input,.fin-form textarea,.fin-form select{background:#25252c;color:inherit;border:1px solid var(--border);padding:10px;border-radius:10px;min-width:0;width:100%;font:inherit}.fin-form input[type=checkbox]{width:auto}.fin-form textarea{min-height:65px}.fin-record{padding:12px 0;border-bottom:1px solid var(--border);overflow-wrap:anywhere}.fin-record p{margin:5px 0}.fin-preview{font-size:16px;font-weight:700;color:#ff8190}.fin-form .fin-actions{display:flex;gap:8px;flex-wrap:wrap}
"""
FINANCE_JS = """
const finCategories={advertising:'Реклама',delivery:'Доставка',returns:'Витрати на повернення',fees:'Комісії',tax:'Податки',other:'Інше'};
let finMode='overview',expenseOffset=0,expenseCategory='all',expenseState='active';
function finField(form,title,value='',type='text'){const l=node('label','',title),x=node(type==='textarea'?'textarea':'input');if(type!=='textarea')x.type=type;x.value=value??'';l.append(x);form.append(l);return x;}
function financeTabs(){const row=node('div','fin-tabs');for(const [key,title] of [['overview','Огляд'],['expenses','Витрати']]){const b=node('button',finMode===key?'active':'',title);b.addEventListener('click',()=>{finMode=key;expenseOffset=0;load();});row.append(b);}panel.append(row);}
async function financeChange(body){return await(await request('finance-change',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();}
function validMoney(s){return /^[0-9]{1,9}(?:[.,][0-9]{1,2})?$/.test(s.trim())&&Number(s.replace(',','.'))<=999999999;}
function financePending(form,button,status,storage,makeBody,onSuccess){let pending=null;try{pending=JSON.parse(sessionStorage.getItem(storage)||'null');}catch(e){}const fields=Array.from(form.querySelectorAll('input,select,textarea'));function sync(){for(const x of fields)x.disabled=!!pending;button.textContent=pending?'Повторити той самий запит':'Зберегти';status.textContent=pending?'Є непідтверджений запис. Перевір історію або повтори цей самий запит.':'';}sync();button.addEventListener('click',async()=>{if(!pending){try{pending={...makeBody(),key:crypto.randomUUID()};}catch(e){msg(e.message);return;}if(!confirm('Зберегти фактичний фінансовий запис?')){pending=null;return;}try{sessionStorage.setItem(storage,JSON.stringify(pending));}catch(e){pending=null;msg('Не вдалося зберегти ключ операції.');return;}sync();}button.disabled=true;try{const r=await financeChange(pending);if(!r.ok){if(r.error==='order_not_closed'){sessionStorage.removeItem(storage);pending=null;sync();msg('Замовлення ще не можна закрити фінансово.');return;}throw Error('Не підтверджено');}sessionStorage.removeItem(storage);pending=null;sync();await onSuccess();msg('Запис №'+r.id+' збережено'+(r.duplicate?' (повтору немає).':'.'));}catch(e){sync();msg('Результат не підтверджено. Перевір історію, не створюй новий запис.');}finally{button.disabled=false;}});}
function financeOverview(d){financeTabs();grid([['Отримано',cash(d.received)],['Закупівля',cash(d.purchase)],['Повернено клієнтам',cash(d.refunds)],['Відшкодування',cash(d.recoveries)],['Валовий результат',cash(d.gross)],['Витрати',cash(d.expenses)],['Внесений результат',cash(d.result),d.settled<d.closed?'Неповні фінансові дані':'За внесеними даними',true],['Закриті фінансово',d.settled+'/'+d.closed]]);resultChart(d.days);const b=block('Категорії витрат');for(const r of d.expense_groups)b.append(node('p','',(finCategories[r[0]]||r[0])+' · '+cash(r[1])));if(!d.expense_groups.length)b.append(node('p','muted','Витрати не внесені'));const q=block('Швидкі дії'),go=node('button','full primary','Фінанси замовлень'),ex=node('button','full','Додати витрату');go.addEventListener('click',()=>activateTab('orders'));ex.addEventListener('click',()=>{finMode='expenses';load();});q.append(go,ex);note('Результат враховує фінансово закриті замовлення та внесені витрати. Це не касовий звіт і не гарантований чистий прибуток.');}
function showExpenses(d){financeTabs();const b=block('Нова витрата'),form=node('div','fin-form'),day=finField(form,'Дата',d.today,'date'),cat=catSelect(Object.entries(d.categories),'advertising','Категорія'),sum=finField(form,'Сума, грн'),reason=finField(form,'Примітка','','textarea'),save=node('button','primary','Зберегти'),status=node('p','muted');day.max=d.today;sum.inputMode='decimal';reason.maxLength=200;form.insertBefore(cat,sum.parentElement);form.append(save,status);b.append(form,node('p','muted','Не дублюй закупівлю або повернення, уже внесені у фінанси замовлення.'));financePending(form,save,status,privateStorageKey('finance_expense_pending'),()=>{if(!day.value||day.value>d.today||!validMoney(sum.value)||Number(sum.value.replace(',','.'))<=0||!reason.value.trim())throw Error('Перевір дату, суму та примітку.');return {action:'expense',date:day.value,category:cat.value,amount:sum.value.trim(),note:reason.value.trim()};},async()=>{if(tab==='finance'&&finMode==='expenses')await load();});
const h=block('Журнал витрат · усі дати'),f=node('div','fin-form'),category=catSelect([['all','Усі категорії'],...Object.entries(d.categories)],expenseCategory,'Категорія'),state=catSelect([['active','Чинні'],['voided','Анульовані'],['all','Усі']],expenseState,'Стан');f.append(category,state);h.append(f);category.addEventListener('change',()=>{expenseCategory=category.value;expenseOffset=0;load();});state.addEventListener('change',()=>{expenseState=state.value;expenseOffset=0;load();});for(const r of d.items){const row=node('div','fin-record'),top=node('div','order-top');top.append(node('strong','',d.categories[r.category]||r.category),node('strong','',cash(r.amount)));row.append(top,node('p','muted','#'+r.id+' · '+r.expense_date+(r.voided_at?' · Анульовано':'')),node('p','',r.note));if(!r.voided_at){const x=node('button','full','Анульовати запис');x.addEventListener('click',async()=>{if(!confirm('Анульовати витрату №'+r.id+'? Запис залишиться в історії.'))return;x.disabled=true;try{const v=await financeChange({action:'void',id:r.id});if(!v.ok)throw Error('Не підтверджено');await load();msg('Витрату анульовано.');}catch(e){msg(e.message+' Перевір журнал.');}finally{x.disabled=false;}});row.append(x);}h.append(row);}if(!d.items.length)h.append(node('p','muted','Витрат немає.'));h.append(customerPages(expenseOffset,d.next_offset,o=>{expenseOffset=o;load();}));}
async function renderFinance(signal,current){const path=finMode==='overview'?'data?section=finance&'+queryPeriod():'finance-expenses?'+new URLSearchParams({offset:String(expenseOffset),category:expenseCategory,state:expenseState});const d=await(await request(path,{signal})).json();if(current!==seq)return;if(finMode==='overview')financeOverview(d);else showExpenses(d);markUpdated();msg('');}
function financeOrder(o){const b=block('Фінанси замовлення'),open=node('button','full','Відкрити фінансовий облік'),out=node('div');b.append(open,out);let offset=0;async function read(){open.disabled=true;try{const d=await(await request('finance-order?'+new URLSearchParams({id:o.id,offset:String(offset)}))).json();out.replaceChildren();if(offset===0){const latest=d.latest,form=node('div','fin-form'),cost=finField(form,'Фактична закупівля, грн',latest?.purchase_cost),received=finField(form,'Фактично отримано, грн',latest?.received),refund=finField(form,'Повернено клієнту, грн',latest?.customer_refund),recovery=finField(form,'Відшкодування постачальника, грн',latest?.supplier_recovery);for(const x of [cost,received,refund,recovery])x.inputMode='decimal';const info=node('p','muted','Підтверджена оплата: '+cash(d.paid_amount||0)+' · ціна замовлення '+cash(d.price)),actions=node('div','fin-actions');if(d.catalog_cost!=null){const x=node('button','','Підставити закупівлю з каталогу');x.addEventListener('click',()=>{if(confirm('Підтверди, що планова закупівля відповідає фактичній.'))cost.value=String(d.catalog_cost);preview();});actions.append(x);}const usePaid=node('button','','Підставити підтверджену оплату');usePaid.addEventListener('click',()=>{if(confirm('Підтверди фактично отриману суму.'))received.value=String(d.paid_amount||0);preview();});actions.append(usePaid);form.append(info,actions);const checkbox=node('input');checkbox.type='checkbox';checkbox.checked=!!latest?.settled&&d.can_close;checkbox.disabled=!d.can_close;const label=node('label','','Фінансово закрито');label.append(checkbox);form.append(label);const result=node('p','fin-preview'),save=node('button','primary','Зберегти'),status=node('p','muted');form.append(result,save,status);out.append(form,node('p','muted','Вкажи усі фактичні суми, включно з нулем, якщо витрати або повернення не було. Кожне уточнення зберігає нову версію. Оплата та статус замовлення не змінюються.'));function preview(){const all=[cost,received,refund,recovery].map(x=>x.value.trim());result.textContent=all.every(validMoney)?'Валовий результат: '+cash(Number(all[1].replace(',','.'))-Number(all[2].replace(',','.'))-Number(all[0].replace(',','.'))+Number(all[3].replace(',','.'))):'Заповни усі чотири суми.';}for(const x of [cost,received,refund,recovery])x.addEventListener('input',preview);preview();financePending(form,save,status,privateStorageKey('finance_order_'+o.id),()=>{const a=[cost,received,refund,recovery].map(x=>x.value.trim());if(!a.every(validMoney)||Number(a[2].replace(',','.'))>Number(a[1].replace(',','.'))||Number(a[3].replace(',','.'))>Number(a[0].replace(',','.')))throw Error('Перевір усі суми та повернення.');return {action:'cost',id:o.id,purchase_cost:a[0],received:a[1],customer_refund:a[2],supplier_recovery:a[3],settled:checkbox.checked&&d.can_close};},async()=>{offset=0;await read();});if(!d.can_close)checkbox.disabled=true;}
const history=node('div');history.append(node('h3','','Історія фінансових записів'));for(const r of d.items){const row=node('div','fin-record');row.append(node('strong','','#'+r.id+' · '+(r.settled?'Закрито':'Відкрито')),node('p','muted',orderDate(r.recorded_at)),node('p','','Закупівля '+cash(r.purchase_cost)+' · отримано '+cash(r.received)),node('p','','Повернення '+cash(r.customer_refund)+' · відшкодування '+cash(r.supplier_recovery)));history.append(row);}if(!d.items.length)history.append(node('p','muted','Записів немає.'));history.append(customerPages(offset,d.next_offset,x=>{offset=x;read();}));out.append(history);}catch(e){msg(e.message);}finally{open.disabled=false;}}open.addEventListener('click',()=>{offset=0;read();});}
"""
