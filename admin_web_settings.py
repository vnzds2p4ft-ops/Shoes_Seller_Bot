"""Private store settings and diagnostics; no credentials returned to clients."""
import asyncio
import os
import time
from datetime import datetime,timezone
from admin_finance import api
from admin_reports import admins,preferences,set_preference,CADENCES
import admin_web_auth as auth
from catalog import load_catalog
from nova_poshta import cities

async def checkout_status():
    rows=await api("GET","admin_store_settings",{"id":"eq.1","select":"checkout_paused,maintenance_message,updated_at","limit":"1"})
    if len(rows)!=1:raise RuntimeError("missing_store_settings")
    return rows[0]

async def checkout_allowed():
    try:return not (await checkout_status())["checkout_paused"]
    except Exception:return False

def require(uid):
    if uid not in admins():raise PermissionError

async def overview(uid,cookie,telegram):
    require(uid)
    st,prefs,sessions=await asyncio.gather(checkout_status(),preferences(uid),api("GET","admin_web_sessions",{"admin_id":f"eq.{uid}","revoked_at":"is.null","expires_at":"gt."+auth.now().isoformat(),"select":"session_hash,created_at,expires_at","order":"created_at.desc","limit":"100"}))
    current=auth.digest(cookie) if not telegram and auth.valid(cookie) else None
    return {"store":st,"reports":prefs,"admins":[{"id":str(x),"self":x==uid} for x in sorted(admins())],"sessions":[{"created_at":r["created_at"],"expires_at":r["expires_at"],"current":r["session_hash"]==current} for r in sessions],"auth_mode":"telegram" if telegram else "browser","manager":os.getenv("MANAGER_USERNAME","").strip().lstrip("@"),"flags":{k:os.getenv(k,"0")=="1" for k in ("MINI_APP_API_ENABLED","SMART_MARKETING_ENABLED","NP_TRACKING_ENABLED","NP_NOTIFICATIONS_ENABLED","NP_AUTO_COMPLETE_ENABLED","NP_RETURN_TRACKING_ENABLED","NP_RETURN_NOTIFICATIONS_ENABLED","LOYALTY_PUBLIC_ENABLED","REFERRAL_PUBLIC_ENABLED","PROMO_PUBLIC_ENABLED")}}

async def diagnostics(uid,bot):
    require(uid)
    async def check(label,fn):
        start=time.monotonic()
        try:
            detail=await asyncio.wait_for(fn(),timeout=15)
            return {"name":label,"ok":True,"detail":detail,"ms":round((time.monotonic()-start)*1000)}
        except Exception:return {"name":label,"ok":False,"detail":"Перевірка не пройшла","ms":round((time.monotonic()-start)*1000)}
    async def database():
        await checkout_status()
        return "Запит налаштувань успішний"
    async def telegram():
        await bot.get_me()
        return "Bot API відповідає"
    async def np():
        rows=await cities("Одеса")
        if not rows:raise RuntimeError("empty_response")
        return "Пошук населеного пункту успішний (можливий кеш)"
    async def feed():
        rows=await load_catalog()
        if not rows:raise RuntimeError("empty_catalog")
        return f"Моделей у доступному каталозі: {len(rows)} (можливий кеш)"
    result=await asyncio.gather(check("Supabase",database),check("Telegram Bot API",telegram),check("Нова пошта",np),check("Каталог",feed))
    return {"checks":[{"name":"Render · веб-сервер","ok":True,"detail":"Поточний HTTP-запит оброблено","ms":None},*result],"checked_at":datetime.now(timezone.utc).isoformat()}

async def change(uid,body,cookie,telegram):
    require(uid)
    if not isinstance(body,dict):raise ValueError("invalid_body")
    action=body.get("action")
    if action=="maintenance":
        paused=body.get("paused");expected=body.get("expected");message=body.get("message");version=body.get("version")
        if type(paused) is not bool or type(expected) is not bool or not isinstance(message,str) or not 1<=len(message.strip())<=300 or not isinstance(version,str) or len(version)>64:raise ValueError("invalid_settings")
        rows=await api("PATCH","admin_store_settings",{"id":"eq.1","checkout_paused":"eq."+str(expected).lower(),"updated_at":"eq."+version},{"checkout_paused":paused,"maintenance_message":message.strip(),"updated_at":auth.now().isoformat(),"updated_by":uid},"return=representation")
        return {"ok":len(rows)==1}
    if action=="report":
        cadence=body.get("cadence");enabled=body.get("enabled")
        if cadence not in CADENCES or type(enabled) is not bool:raise ValueError("invalid_report")
        await set_preference(uid,cadence,enabled)
        return {"ok":True}
    if action=="revoke_others":
        if telegram:
            await auth.revoke_all(uid)
        else:
            if not auth.valid(cookie):raise PermissionError
            stamp=auth.now().isoformat()
            await api("PATCH","admin_web_sessions",{"admin_id":f"eq.{uid}","session_hash":"neq."+auth.digest(cookie),"revoked_at":"is.null"},{"revoked_at":stamp},"return=minimal")
            await api("PATCH","admin_web_login_tokens",{"admin_id":f"eq.{uid}","consumed_at":"is.null"},{"consumed_at":stamp},"return=minimal")
        return {"ok":True}
    raise ValueError("invalid_action")


SETTINGS_CSS = """
.settings-form{display:grid;gap:10px}.settings-form label{display:grid;gap:6px;color:var(--muted);font-size:12px}.settings-form textarea{width:100%;background:#25252c;border:1px solid var(--border);color:inherit;padding:10px;border-radius:10px;min-height:80px;font:inherit}.settings-line{display:flex;justify-content:space-between;gap:8px;align-items:center;padding:10px 0;border-bottom:1px solid var(--border);font-size:13px}.settings-line span{overflow-wrap:anywhere}.settings-line b{font-size:12px;text-align:right}.settings-ok{color:#78dba0}.settings-warn{color:#ff8190}.settings-form input[type=checkbox]{width:auto}.settings-diagnostic{margin-top:10px}
"""
SETTINGS_JS = """
async function settingsSave(body,button,question){if(question&&!confirm(question))return;button.disabled=true;try{const r=await(await request('settings-change',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();if(!r.ok)throw Error('Налаштування змінилися. Онови сторінку.');if(tab==='settings')await load();msg('Налаштування збережено.');}catch(e){msg(e.message);}finally{button.disabled=false;}}
function settingsLine(b,label,value,cls=''){const r=node('div','settings-line');r.append(node('span','',label),node('b',cls,String(value)));b.append(r);}
const flagNames={MINI_APP_API_ENABLED:'Mini App API',SMART_MARKETING_ENABLED:'Smart Marketing',NP_TRACKING_ENABLED:'Відстеження НП',NP_NOTIFICATIONS_ENABLED:'Сповіщення НП',NP_AUTO_COMPLETE_ENABLED:'Автозавершення НП',NP_RETURN_TRACKING_ENABLED:'Відстеження повернень',NP_RETURN_NOTIFICATIONS_ENABLED:'Сповіщення про повернення',LOYALTY_PUBLIC_ENABLED:'Бонуси',REFERRAL_PUBLIC_ENABLED:'Реферальна програма',PROMO_PUBLIC_ENABLED:'Промокоди'};
function showSettings(d){const st=d.store,b=block('Магазин');settingsLine(b,'Назва','SHOESSELLER');settingsLine(b,'Валюта','UAH');settingsLine(b,'Часовий пояс','Europe/Kyiv');settingsLine(b,'Менеджер',d.manager?'@'+d.manager:'Не налаштовано');settingsLine(b,'Оформлення замовлень',st.checkout_paused?'Призупинено':'Доступно',st.checkout_paused?'settings-warn':'settings-ok');const maintenance=block('Технічний режим'),f=node('div','settings-form'),text=finField(f,'Повідомлення для клієнтів',st.maintenance_message,'textarea'),save=node('button','full primary',st.checkout_paused?'Відновити оформлення':'Призупинити оформлення'),edit=node('button','full','Зберегти текст');text.maxLength=300;f.append(save,edit);maintenance.append(f,node('p','muted','Забороняє створення нових замовлень у боті й Mini App. Каталог, наявні замовлення, відстеження та адмін-панель залишаються доступними. Повідомлення показується у Telegram-боті; Mini App повертає помилку оформлення.'));function change(paused,button,question){settingsSave({action:'maintenance',paused,expected:st.checkout_paused,message:text.value.trim(),version:st.updated_at},button,question);}save.addEventListener('click',()=>change(!st.checkout_paused,save,st.checkout_paused?'Відновити прийом нових замовлень?':'Призупинити створення нових замовлень?'));edit.addEventListener('click',()=>change(st.checkout_paused,edit,'Зберегти повідомлення?'));
const team=block('Адміністратори');for(const a of d.admins)settingsLine(team,'Telegram ID '+a.id,a.self?'Ти':'Адміністратор');team.append(node('p','muted','Права доступу задаються на сервері (ADMIN_IDS). Змінювати їх з браузера не можна.'));
const security=block('Безпека та веб-сесії');settingsLine(security,'Спосіб входу',d.auth_mode==='telegram'?'Telegram':'Одноразовий код');settingsLine(security,'Термін коду','5 хв');settingsLine(security,'Термін веб-сесії','8 год');for(const s of d.sessions){settingsLine(security,orderDate(s.created_at)+(s.current?' · поточна':''),'До '+orderDate(s.expires_at));}if(!d.sessions.length)security.append(node('p','muted','Активних веб-сесій немає.'));const revoke=node('button','full',d.auth_mode==='telegram'?'Завершити всі веб-сесії':'Завершити інші веб-сесії');revoke.addEventListener('click',()=>settingsSave({action:'revoke_others'},revoke,'Завершити веб-сесії та анулювати невикористані коди входу?'));security.append(revoke,node('p','muted','Не завершує авторизацію через Telegram Mini App.'));
const reports=block('Сповіщення адміністратора');for(const [key,title] of [['daily','Щоденний звіт · 09:00'],['weekly','Щотижневий · понеділок'],['monthly','Щомісячний · 1 число']]){const row=node('label','switch'),input=node('input');input.type='checkbox';input.checked=!!d.reports[key];row.append(node('span','',title),input);reports.append(row);input.addEventListener('change',async()=>{const wanted=input.checked;input.disabled=true;try{const x=await(await request('settings-change',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'report',cadence:key,enabled:wanted})})).json();if(!x.ok)throw Error('Не збережено');msg('Збережено.');}catch(e){input.checked=!wanted;msg(e.message);}finally{input.disabled=false;}});}reports.append(node('p','muted','Індивідуальні налаштування звітів. Час Києва.'));
const integrations=block('Конфігурація інтеграцій');for(const [k,v] of Object.entries(d.flags))settingsLine(integrations,flagNames[k]||k,v?'Увімкнено':'Вимкнено',v?'settings-ok':'');integrations.append(node('p','muted','Це параметри конфігурації, не перевірка доступності.'));const diag=block('Системна діагностика'),go=node('button','full primary','Перевірити інтеграції'),out=node('div','settings-diagnostic');diag.append(go,out);go.addEventListener('click',async()=>{go.disabled=true;try{const d=await(await request('settings-diagnostics')).json();out.replaceChildren();for(const r of d.checks){settingsLine(out,r.name,r.ok?'OK':'Недоступно',r.ok?'settings-ok':'settings-warn');out.append(node('p','muted',r.detail+(r.ms==null?'':' · '+r.ms+' мс')));}out.append(node('p','muted','Перевірено '+orderDate(d.checked_at)));}catch(e){out.replaceChildren(node('p','muted',e.message));}finally{go.disabled=false;}});}
async function renderSettings(signal,current){const d=await(await request('settings-overview',{signal})).json();if(current!==seq)return;showSettings(d);markUpdated();msg('');}
"""
