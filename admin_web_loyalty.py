"""Admin loyalty UI. Shared ledger and promo rules; all mutations server-authorized."""
import asyncio
import re
import secrets
import logging
import uuid
from decimal import Decimal
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from admin_reports import admins
from admin_finance import api
from admin_stats import fetch_rows
from loyalty import get_loyalty_account, get_bonus_history, credit_bonus, reconcile_loyalty, _rpc
from promocodes import admin_request, normalize_code
from admin_web_customers import ident

def require(uid):
    if uid not in admins():raise PermissionError

async def overview(uid):
    require(uid)
    audit,refs,redemptions=await asyncio.gather(
        reconcile_loyalty(uid),
        fetch_rows("referrals","id,status,referrer_reward,referred_reward","id.asc",precise=True),
        fetch_rows("promo_redemptions","id,status,amount","id.asc",precise=True))
    statuses={}
    for r in refs:statuses[r["status"]]=statuses.get(r["status"],0)+1
    used=[r for r in redemptions if r["status"]=="consumed"]
    return {"audit":audit,"referrals":len(refs),"referral_statuses":statuses,"referral_rewards":sum((Decimal(str(r["referrer_reward"] or 0))+Decimal(str(r["referred_reward"] or 0)) for r in refs if r["status"]=="rewarded"),Decimal(0)),"promo_used":len(used),"promo_reserved":sum(r["status"]=="reserved" for r in redemptions),"promo_released":sum(r["status"]=="released" for r in redemptions),"promo_amount":sum((Decimal(str(r["amount"])) for r in used),Decimal(0))}

async def history(uid,query):
    require(uid)
    cid=ident(query.get("id"))
    offset=int(query.get("offset","0"))
    category=query.get("category","all")
    if not 0<=offset<=100000:raise ValueError("invalid_offset")
    account,rows=await asyncio.gather(get_loyalty_account(cid),get_bonus_history(cid,limit=10,offset=offset,category=category))
    return {"account":account,**rows}

async def promos(uid,query):
    require(uid)
    offset=int(query.get("offset","0"));category=query.get("category","all")
    if not 0<=offset<=100000 or category not in ("all","active","inactive"):raise ValueError("invalid_filter")
    now=datetime.now(timezone.utc).isoformat()
    params={"select":"id,code,discount_amount,expires_at,is_active,audience,target_user_id","order":"id.desc","limit":"21","offset":str(offset)}
    if category=="active":params.update(is_active="eq.true",expires_at="gt."+now)
    elif category=="inactive":params["or"]="(is_active.eq.false,expires_at.lte."+now+")"
    rows=await admin_request(uid,"promo_codes",params=params)
    return {"items":[{**r,"id":str(r["id"]),"target_user_id":str(r["target_user_id"]) if r["target_user_id"] is not None else None,"currently_active":bool(r["is_active"] and datetime.fromisoformat(r["expires_at"].replace("Z","+00:00"))>datetime.now(timezone.utc))} for r in rows[:20]],"next_offset":offset+20 if len(rows)>20 else None}

async def change(uid,body,bot):
    require(uid)
    if not isinstance(body,dict):raise ValueError("invalid_body")
    action=body.get("action")
    if action in ("credit","debit"):
        cid=ident(body.get("id"))
        raw=body.get("amount");reason=body.get("reason");key=body.get("key")
        if not isinstance(raw,str) or not re.fullmatch(r"[0-9]{1,16}(?:[.,][0-9]{1,2})?",raw) or not isinstance(reason,str) or not 1<=len(reason.strip())<=500 or not isinstance(key,str):
            raise ValueError("invalid_operation")
        amount=Decimal(raw.replace(",","."));reason=reason.strip()
        if amount<=0:raise ValueError("invalid_amount")
        key="web:"+action+":"+str(uuid.UUID(key))
        if not await api("GET","bot_users",{"user_id":f"eq.{cid}","select":"user_id","limit":"1"}):
            return {"ok":False,"error":"customer_missing"}
        if action=="credit":
            result=await credit_bonus(cid,amount,uid,key,reason)
        else:
            result=await _rpc("admin_debit_bonus",{"p_user_id":cid,"p_amount":str(amount),"p_admin_id":uid,"p_idempotency_key":key,"p_description":reason},timeout=15,mutation=True)
            if isinstance(result,dict) and result.get("success") is False and result.get("error")=="insufficient_available":
                return {"ok":False,"error":"insufficient_available"}
        if not isinstance(result,dict) or result.get("success") is not True or type(result.get("duplicate")) is not bool:
            raise RuntimeError("unconfirmed_operation")
        warning=False
        if not result["duplicate"]:
            try:
                verb="нараховано" if action=="credit" else "списано"
                await bot.send_message(cid,f"💎 {verb.capitalize()} {amount:.2f} бонусів.\nБаланс: {Decimal(str(result['balance'])):.2f} грн",parse_mode=None)
            except Exception:
                warning=True
                logging.warning("Loyalty notification failed")
        return {"ok":True,"duplicate":result["duplicate"],"transaction_id":str(result["transaction_id"]),"notification_warning":warning}
    if action=="promo_create":
        raw=body.get("code");amount=body.get("amount");expiry=body.get("date");audience=body.get("audience")
        if not isinstance(raw,str) or not isinstance(amount,str) or not re.fullmatch(r"[0-9]{1,3}(?:[.,][0-9]{1,2})?",amount) or not isinstance(expiry,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",expiry) or audience not in ("all","new","specific"):
            raise ValueError("invalid_promo")
        code=normalize_code(raw)
        value=Decimal(amount.replace(",","."))
        end=datetime.strptime(expiry,"%Y-%m-%d").replace(tzinfo=ZoneInfo("Europe/Kyiv"))+timedelta(days=1)
        if not 0<value<=500 or end<=datetime.now(timezone.utc):raise ValueError("invalid_promo")
        target=ident(body.get("target")) if audience=="specific" else None
        if target is not None and not await api("GET","bot_users",{"user_id":f"eq.{target}","select":"user_id","limit":"1"}):return {"ok":False,"error":"customer_missing"}
        existing=await admin_request(uid,"promo_codes",params={"code":"eq."+code,"select":"id","limit":"1"})
        if existing:return {"ok":False,"error":"code_exists"}
        rows=await admin_request(uid,"promo_codes","POST",payload={"code":code,"discount_amount":str(value),"expires_at":end.isoformat(),"audience":audience,"target_user_id":target,"admin_id":uid})
        return {"ok":len(rows)==1}
    if action=="promo_disable":
        pid=ident(body.get("id"))
        rows=await admin_request(uid,"promo_codes","PATCH",params={"id":f"eq.{pid}","is_active":"eq.true"},payload={"is_active":False})
        return {"ok":len(rows)==1}
    raise ValueError("invalid_action")


LOYALTY_CSS = """
.loyalty-ops{display:grid;gap:8px}.loyalty-ops label{display:grid;gap:5px;color:var(--muted);font-size:12px}.loyalty-ops input,.loyalty-ops textarea,.loyalty-ops select{width:100%;min-width:0;background:#25252c;border:1px solid var(--border);color:inherit;border-radius:10px;padding:10px;font:inherit}.loyalty-ops textarea{min-height:65px}.ledger-row{padding:10px 0;border-bottom:1px solid var(--border)}.ledger-row .order-top{align-items:flex-start}.ledger-row p{margin:6px 0;overflow-wrap:anywhere;white-space:pre-wrap}.ledger-plus{color:#78dba0}.ledger-minus{color:#ff8190}.loyalty-promo{margin:8px 0}.loyalty-promo strong{overflow-wrap:anywhere}.loyalty-promo .order-top{flex-wrap:wrap}
"""
LOYALTY_JS = """
const bonusNames={cashback:'Кешбек',admin_credit:'Ручне нарахування',admin_debit:'Ручне списання',redemption:'Списання за замовлення',refund:'Повернення',referral_inviter:'Запрошення друга',referral_invited:'Реферальний бонус',cashback_reversal:'Скасування кешбеку',referral_reversal:'Скасування винагороди'};
let loyaltyMode='overview',promoCategory='all',promoOffset=0;
function loyaltyField(f,title,value='',type='text'){const l=node('label','',title),x=node(type==='textarea'?'textarea':'input');if(type!=='textarea')x.type=type;x.value=value;l.append(x);f.append(l);return x;}
function loyaltyTabs(){const f=node('div','cat-tabs');for(const [k,t] of [['overview','Огляд'],['promos','Промокоди']]){const b=node('button',loyaltyMode===k?'active':'',t);b.addEventListener('click',()=>{loyaltyMode=k;promoOffset=0;load();});f.append(b);}panel.append(f);}
function showLoyalty(d){const a=d.audit;grid([['Рахунки',a.total_accounts],['Активні',a.active_accounts],['Баланс',cash(a.total_balance)],['Доступно',cash(a.total_available)],['Резерв',cash(a.total_reserved)],['Операції',a.journal_operations]]);const check=block('Перевірка журналу');check.append(node('p',a.is_consistent?'ledger-plus':'ledger-minus',a.is_consistent?'Баланс та журнал узгоджені':'Є розбіжності — потрібна перевірка'));const r=block('Реферальна програма');r.append(node('p','','Запрошення: '+d.referrals));for(const [k,v] of Object.entries(d.referral_statuses))r.append(node('p','muted',k+' · '+v));r.append(node('p','muted','Винагороди нараховуються за чинними правилами після завершення першого замовлення.'));const p=block('Промокоди');p.append(node('p','','Використано: '+d.promo_used+' · резерв: '+d.promo_reserved+' · звільнено: '+d.promo_released),node('p','muted','Реалізовані знижки: '+cash(d.promo_amount)));const quick=block('Керування бонусами'),b=node('button','full primary','Обрати клієнта');b.addEventListener('click',()=>{customerSelected=null;activateTab('customers');});quick.append(b);note('1 бонус = 1 грн. Кешбек до 2%; персональна знижка виключає кешбек. Сумарна знижка до 500 грн за замовлення.');}
async function loyaltyChange(body){return await(await request('loyalty-change',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();}
function bonusSection(d){const id=d.user.user_id,b=block('Бонусні операції'),f=node('div','loyalty-ops'),mode=catSelect([['credit','Нарахувати'],['debit','Списати']],'credit','Операція');f.append(mode);const amount=loyaltyField(f,'Сума, грн'),reason=loyaltyField(f,'Причина','','textarea'),submit=node('button','primary','Підтвердити операцію'),status=node('p','muted');amount.inputMode='decimal';reason.maxLength=500;f.append(submit,status);b.append(f);let pending=null;const storage=privateStorageKey('bonus_pending_'+id);try{pending=JSON.parse(sessionStorage.getItem(storage)||'null');if(pending&&pending.id!==id)pending=null;}catch(e){pending=null;}
function sync(){for(const x of [mode,amount,reason])x.disabled=!!pending;if(pending){mode.value=pending.action;amount.value=pending.amount;reason.value=pending.reason;submit.textContent='Повторити той самий запит';status.textContent='Є непідтверджений запит. Не створюй нову операцію до перевірки журналу.';}else{submit.textContent='Підтвердити операцію';status.textContent='Списання лише з доступного балансу, без резерву.';}submit.disabled=!d.account?.is_active&&!pending;}sync();
submit.addEventListener('click',async()=>{if(!pending){const a=amount.value.trim(),r=reason.value.trim();if(!/^[0-9]{1,16}(?:[.,][0-9]{1,2})?$/.test(a)||Number(a.replace(',','.'))<=0||!r){msg('Введи додатну суму та причину.');return;}if(!confirm((mode.value==='credit'?'Нарахувати ':'Списати ')+a+' грн клієнту '+customerName(d.user)+'?'))return;pending={action:mode.value,id,amount:a,reason:r,key:crypto.randomUUID()};try{sessionStorage.setItem(storage,JSON.stringify(pending));}catch(e){pending=null;msg('Не вдалося зберегти ключ операції. Спробуй інший браузер.');return;}sync();}submit.disabled=true;try{const result=await loyaltyChange(pending);if(!result.ok&&result.error!=='insufficient_available'&&result.error!=='customer_missing')throw Error('Результат не підтверджено.');sessionStorage.removeItem(storage);pending=null;if(!result.ok){sync();msg('Недостатньо доступних бонусів або рахунок недоступний.');return;}if(tab==='customers'&&customerSelected===id){await load();msg('Операція №'+result.transaction_id+' підтверджена.'+(result.duplicate?' Повторного списання/нарахування немає.':result.notification_warning?' Сповіщення не доставлено.':''));}}catch(e){sync();msg('Результат невідомий. Перевір журнал або повтори той самий запит.');}finally{submit.disabled=false;}});
const history=block('Журнал бонусів'),filters=catSelect([['all','Усі'],['plus','Нарахування'],['minus','Списання']],'all','Операції'),show=node('button','full','Показати журнал'),out=node('div');history.append(filters,show,out);let offset=0;async function read(){show.disabled=true;try{const x=await(await request('loyalty-history?'+new URLSearchParams({id,offset:String(offset),category:filters.value}))).json();out.replaceChildren();if(x.account)out.append(node('p','muted','Доступно: '+cash(x.account.available_balance)));for(const r of x.items){const row=node('div','ledger-row'),top=node('div','order-top');top.append(node('strong','',bonusNames[r.operation_type]||r.operation_type),node('strong',Number(r.amount)>0?'ledger-plus':'ledger-minus',(Number(r.amount)>0?'+':'')+cash(r.amount)));row.append(top,node('p','muted','#'+r.id+' · '+orderDate(r.created_at)+' · баланс '+cash(r.balance_after)));if(r.description)row.append(node('p','',r.description));out.append(row);}if(!x.items.length)out.append(node('p','muted','Операцій немає.'));const pages=node('div','orders-pages');if(x.has_previous){const b=node('button','','← Назад');b.addEventListener('click',()=>{offset=Math.max(0,offset-10);read();});pages.append(b);}if(x.has_next){const b=node('button','','Далі →');b.addEventListener('click',()=>{offset+=10;read();});pages.append(b);}out.append(pages);}catch(e){out.replaceChildren(node('p','muted','Журнал недоступний.'));}finally{show.disabled=false;}}show.addEventListener('click',()=>{offset=0;read();});filters.addEventListener('change',()=>{offset=0;read();});}
function showPromos(d){const create=block('Новий промокод'),f=node('div','loyalty-ops'),code=loyaltyField(f,'Код'),generate=node('button','','Згенерувати код'),amount=loyaltyField(f,'Знижка, грн (до 500)'),date=loyaltyField(f,'Дійсний до (включно)','','date'),audience=catSelect([['all','Усі'],['new','Нові покупці'],['specific','Конкретний клієнт']],'all','Аудиторія');code.maxLength=32;amount.inputMode='decimal';f.append(generate,audience);generate.addEventListener('click',()=>{code.value='SS'+crypto.randomUUID().replace(/-/g,'').slice(0,10).toUpperCase();});const target=loyaltyField(f,'Telegram ID клієнта'),save=node('button','primary','Створити промокод');target.parentElement.hidden=true;audience.addEventListener('change',()=>target.parentElement.hidden=audience.value!=='specific');f.append(save);create.append(f);save.addEventListener('click',async()=>{const body={action:'promo_create',code:code.value.trim().toUpperCase(),amount:amount.value.trim(),date:date.value,audience:audience.value,target:target.value.trim()};if(!confirm('Створити промокод '+body.code+' на '+body.amount+' грн?'))return;save.disabled=true;try{const r=await loyaltyChange(body);if(!r.ok)throw Error(r.error==='code_exists'?'Код уже існує. Перевір список.':'Промокод не створено.');await load();msg('Промокод створено.');}catch(e){msg(e.message+' Перевір список перед повтором.');}finally{save.disabled=false;}});
const filters=node('div','cat-tabs');for(const [k,t] of [['all','Усі'],['active','Активні'],['inactive','Неактивні']]){const b=node('button',promoCategory===k?'active':'',t);b.addEventListener('click',()=>{promoCategory=k;promoOffset=0;load();});filters.append(b);}panel.append(filters);for(const r of d.items){const b=block(r.code),top=node('div','order-top');top.append(node('strong','',cash(r.discount_amount)),node('span','muted',r.currently_active?'Активний':'Неактивний'));b.append(top,node('p','muted','До '+orderDate(r.expires_at)+' · '+({all:'Усі',new:'Нові покупці',specific:'Клієнт '+r.target_user_id}[r.audience]||r.audience)));if(r.is_active){const x=node('button','full','Деактивувати');x.addEventListener('click',async()=>{if(!confirm('Деактивувати '+r.code+'? Оформлені замовлення зберігають знижку.'))return;x.disabled=true;try{const a=await loyaltyChange({action:'promo_disable',id:r.id});if(!a.ok)throw Error('Онови список.');await load();msg('Деактивовано.');}catch(e){msg(e.message);}finally{x.disabled=false;}});b.append(x);}}if(!d.items.length)panel.append(node('p','empty-chart','Промокодів немає.'));panel.append(customerPages(promoOffset,d.next_offset,o=>{promoOffset=o;load();}));}
async function renderLoyalty(signal,current){loyaltyTabs();const path=loyaltyMode==='overview'?'loyalty-overview':'loyalty-promos?'+new URLSearchParams({category:promoCategory,offset:String(promoOffset)});const d=await(await request(path,{signal})).json();if(current!==seq)return;if(loyaltyMode==='overview')showLoyalty(d);else showPromos(d);markUpdated();msg('');}
"""
