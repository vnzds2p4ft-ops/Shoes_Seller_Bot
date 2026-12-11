"""Web delivery controls; reuse existing NP tracking and transactional RPCs."""
import asyncio
import re
import secrets
import time
import logging
from admin_reports import admins
from admin_finance import api
from orders import get_order, update_order_status
from order_admin import order_locks, sync_admin_messages
from loyalty import _rpc
from nova_poshta import tracking
from np_return_tracking import refresh_return

DRAFTS={}
ACTIVE={"accepted","shipped"}
MODES={"main","return","reship","cancel_return","refresh_main","refresh_return"}

def allowed(o):
    if o["status"] not in ACTIVE:
        return []
    state=o.get("np_return_status")
    modes=[]
    if state=="none" and not o.get("np_return_ttn"):
        modes.append("main")
        if o.get("np_ttn"):
            modes.append("refresh_main")
    if state not in (None,"none"):
        if not o.get("np_return_ttn") and state!="returned":
            modes.append("return")
        if o.get("np_return_ttn"):
            modes.append("refresh_return")
        if state=="returned" and o.get("np_return_ttn") and o.get("np_return_status_code")==9 and o.get("np_returned_at"):
            modes+=["reship","cancel_return"]
    return modes

def fingerprint(o):
    return tuple(o.get(k) for k in ("status","np_ttn","np_return_ttn","np_return_status","np_return_status_code","np_returned_at"))

def number(raw):
    if not isinstance(raw,str) or not re.fullmatch(r"[1-9][0-9]{0,17}",raw):
        raise ValueError("invalid_order")
    return int(raw)

async def history(uid,query):
    if uid not in admins(): raise PermissionError
    oid=number(query.get("id"))
    offset=int(query.get("offset","0"))
    if not 0<=offset<=100000: raise ValueError("invalid_offset")
    if not await get_order(oid): return None
    rows,archive=await asyncio.gather(
        _rpc("get_np_delivery_history",{"p_order_id":oid,"p_limit":11,"p_offset":offset},timeout=15),
        api("GET","np_return_archive",{"order_id":f"eq.{oid}","select":"id,archived_at,original_ttn,return_ttn,new_ttn","order":"id.desc","offset":str(offset),"limit":"11"}))
    if not isinstance(rows,list) or not isinstance(archive,list): raise RuntimeError("invalid_history")
    return {"events":[{k:r.get(k) for k in ("event_type","ttn","created_at","status_text")} for r in rows[:10]],"archive":archive[:10],"next_offset":offset+10 if len(rows)>10 or len(archive)>10 else None}

async def action(uid,body,bot):
    if uid not in admins(): raise PermissionError
    if not isinstance(body,dict): raise ValueError("invalid_body")
    oid=number(body.get("id"))
    phase=body.get("phase")
    if phase not in ("preview","confirm"): raise ValueError("invalid_phase")
    async with order_locks.setdefault(oid,asyncio.Lock()):
        o=await get_order(oid)
        if not o: return {"ok":False,"error":"order_missing"}
        if phase=="preview":
            mode=body.get("mode")
            if mode not in MODES or mode not in allowed(o): return {"ok":False,"error":"action_unavailable"}
            ttn=body.get("ttn")
            info=None
            if mode in ("main","return","reship"):
                if not isinstance(ttn,str) or not re.fullmatch(r"[0-9]{14}",ttn): raise ValueError("invalid_ttn")
                info=await tracking(ttn)
                if not info or info["code"] in (2,3) or (mode=="reship" and info["code"]!=1):
                    return {"ok":False,"error":"tracking_invalid"}
            elif mode.startswith("refresh"):
                ttn=o.get("np_ttn" if mode=="refresh_main" else "np_return_ttn")
            else: ttn=None
            nonce=secrets.token_urlsafe(24)
            for k,v in list(DRAFTS.items()):
                if v["expires"]<time.monotonic(): DRAFTS.pop(k,None)
            DRAFTS[uid]={"nonce":nonce,"oid":oid,"mode":mode,"ttn":ttn,"fingerprint":fingerprint(o),"expires":time.monotonic()+300}
            return {"ok":True,"nonce":nonce,"tracking":info,"ttn":ttn,"city":o.get("city"),"warehouse":o.get("warehouse")}
        d=DRAFTS.get(uid)
        if not d or not isinstance(body.get("nonce"),str) or not secrets.compare_digest(d["nonce"],body["nonce"]) or d["oid"]!=oid or d["expires"]<time.monotonic():
            return {"ok":False,"error":"expired"}
        DRAFTS.pop(uid,None)
        mode=d["mode"];ttn=d["ttn"]
        if d["fingerprint"]!=fingerprint(o) or mode not in allowed(o):
            return {"ok":False,"error":"order_changed"}
        if mode=="cancel_return":
            updated=await update_order_status(oid,"cancelled")
            if not updated or updated.get("status")!="cancelled": return {"ok":False,"error":"cancel_failed"}
        else:
            info=await tracking(ttn)
            if not info or info["code"] in (2,3) or (mode=="reship" and info["code"]!=1):
                return {"ok":False,"error":"tracking_invalid"}
            if mode=="main":
                result=await _rpc("assign_np_ttn",{"p_order_id":oid,"p_ttn":ttn,"p_expected_ttn":o.get("np_ttn"),"p_admin_id":uid,"p_event_key":"web:assign:"+d["nonce"],"p_status_code":info["code"],"p_status_text":info["text"]},timeout=30,mutation=True)
            elif mode=="return":
                result=await _rpc("assign_np_return_ttn",{"p_order_id":oid,"p_return_ttn":ttn,"p_admin_id":uid},timeout=30,mutation=True)
            elif mode=="reship":
                result=await _rpc("reship_np_order",{"p_order_id":oid,"p_expected_ttn":o.get("np_ttn"),"p_expected_return_ttn":o.get("np_return_ttn"),"p_new_ttn":ttn,"p_admin_id":uid,"p_status_code":info["code"],"p_status_text":info["text"]},timeout=30,mutation=True)
            elif mode=="refresh_main":
                result=await _rpc("update_np_tracking",{"p_order_id":oid,"p_ttn":ttn,"p_expected_checked_at":o.get("np_checked_at"),"p_status_code":info["code"],"p_status_text":info["text"],"p_event_key":"web:refresh:"+d["nonce"],"p_admin_id":uid},timeout=30,mutation=True)
            elif mode=="refresh_return":
                result=await refresh_return(o,info)
            else: raise ValueError("invalid_mode")
            if not isinstance(result,dict) or result.get("success") is not True: return {"ok":False,"error":"not_saved"}
            updated=await get_order(oid)
        warning=False
        try:
            await sync_admin_messages(bot,updated,None)
        except Exception:
            warning=True
            logging.warning("Web delivery admin sync failed: %s",oid)
        return {"ok":True,"notification_warning":warning}


DELIVERY_JS = """
const deliveryLabels={main:'Додати / змінити ТТН',return:'Додати ТТН повернення',reship:'Повторне відправлення',cancel_return:'Скасувати після повернення',refresh_main:'Оновити доставку',refresh_return:'Оновити повернення'};
const deliveryEvents={assigned:'Додано ТТН',replaced:'Замінено ТТН',status_changed:'Статус змінено',shipped:'Відправлено',arrived:'Прибуло',delivered:'Отримано',return_detected:'Повернення'};
function deliveryBody(o,phase,extra){return request('delivery-action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:o.id,phase,...extra})}).then(r=>r.json());}
function deliverySection(o){const b=orderLines('Доставка та повернення',[['ТТН',o.np_ttn],['Статус доставки',o.np_status_text],['ТТН повернення',o.np_return_ttn],['Статус повернення',o.np_return_status_text||o.np_return_status]]);
for(const [label,ttn] of [['Відстежити доставку',o.np_ttn],['Відстежити повернення',o.np_return_ttn]]){if(ttn&&/^[0-9]{14}$/.test(ttn)){const a=node('a','order-contact',label);a.href='https://novaposhta.ua/tracking/?cargo_number='+ttn;a.target='_blank';a.rel='noopener noreferrer';a.style.display='block';a.style.marginTop='10px';b.append(a);}}
const input=node('input');input.inputMode='numeric';input.maxLength=14;input.placeholder='14 цифр ТТН';input.setAttribute('aria-label','Номер ТТН');const controls=node('div','order-pay');if((o.delivery_actions||[]).some(m=>['main','return','reship'].includes(m)))controls.append(input);
const buttons=node('div','order-action-row');for(const mode of o.delivery_actions||[]){const btn=node('button','',deliveryLabels[mode]||mode);btn.addEventListener('click',async()=>{const needs=['main','return','reship'].includes(mode),ttn=input.value.trim();if(needs&&!/^[0-9]{14}$/.test(ttn)){msg('Введи 14 цифр ТТН.');return;}for(const x of buttons.querySelectorAll('button'))x.disabled=true;try{const d=await deliveryBody(o,'preview',{mode,ttn:needs?ttn:null});if(!d.ok)throw new Error('Дію або ТТН не підтверджено.');let summary=deliveryLabels[mode]+'?';if(d.tracking){summary+='\\nТТН: '+d.ttn+'\\nСтатус: '+d.tracking.text+'\\nМісто / пункт за ТТН: '+(d.tracking.city||'—')+' / '+(d.tracking.warehouse||'—')+'\\nМісто / пункт замовлення: '+(d.city||'—')+' / '+(d.warehouse||'—')+'\\nПеревір належність накладної цьому замовленню.';}if(['reship','cancel_return'].includes(mode))summary+='\\nПідтверджуєш фізичне отримання повернення. Кошти автоматично не повертаються.';if(tab!=='orders'||orderSelected!==o.id||!confirm(summary))return;const result=await deliveryBody(o,'confirm',{nonce:d.nonce});if(!result.ok)throw new Error('Дію не збережено.');if(tab==='orders'&&orderSelected===o.id){await load();msg(result.notification_warning?'Збережено, синхронізація повідомлень неповна.':'Дані доставки збережено.');}}catch(e){if(tab==='orders'&&orderSelected===o.id)msg(e.message+' Перевір актуальний стан.');}finally{for(const x of buttons.querySelectorAll('button'))x.disabled=false;}});buttons.append(btn);}controls.append(buttons);b.append(controls);
const historyBtn=node('button','full','Історія доставки та архів повернень'),historyBox=node('div');b.append(historyBtn,historyBox);let offset=0;async function fetchHistory(){historyBtn.disabled=true;try{const d=await(await request('delivery-history?'+new URLSearchParams({id:o.id,offset:String(offset)}))).json();historyBox.replaceChildren();for(const e of d.events){const p=node('p','order-info');p.textContent=(deliveryEvents[e.event_type]||e.event_type)+' · '+orderDate(e.created_at)+' · '+(e.ttn||'—')+' · '+(e.status_text||'');historyBox.append(p);}for(const e of d.archive)historyBox.append(node('p','order-info','Архів '+orderDate(e.archived_at)+' · '+(e.original_ttn||'—')+' → '+(e.return_ttn||'—')+' → '+(e.new_ttn||'—')));if(!d.events.length&&!d.archive.length)historyBox.append(node('p','muted','Подій немає.'));const pages=node('div','orders-pages');if(offset){const prev=node('button','','← Назад');prev.addEventListener('click',()=>{offset=Math.max(0,offset-10);fetchHistory();});pages.append(prev);}if(d.next_offset!==null){const next=node('button','','Далі →');next.addEventListener('click',()=>{offset=d.next_offset;fetchHistory();});pages.append(next);}historyBox.append(pages);}catch(e){historyBox.replaceChildren(node('p','muted','Історія тимчасово недоступна.'));}finally{historyBtn.disabled=false;}}historyBtn.addEventListener('click',()=>{offset=0;fetchHistory();});}
"""
