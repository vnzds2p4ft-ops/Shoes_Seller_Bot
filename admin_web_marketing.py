"""Admin web controls for the existing opt-in marketing worker."""
import asyncio
import os
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from collections import Counter
from admin_reports import admins
from admin_finance import api
from admin_web_customers import ident
from admin_smart_marketing import campaign_values, LABELS
from smart_marketing import settings,eligible_ids,SCENARIOS,TARGETS,SEGMENTS,now,iso,dt,all_rows

def require(uid):
    if uid not in admins():raise PermissionError

def integer(v,lo,hi):
    if type(v) is not int or not lo<=v<=hi:raise ValueError("invalid_integer")
    return v

def clean(v,limit):
    if not isinstance(v,str) or not 1<=len(v.strip())<=limit:raise ValueError("invalid_text")
    return v.strip()

async def overview(uid):
    require(uid)
    st,sc,users,pilot=await asyncio.gather(settings(),api("GET","smart_marketing_scenarios",{"order":"scenario_key.asc"}),all_rows("bot_users",{"select":"broadcast_subscribed,is_blocked","order":"user_id.asc"},10000),eligible_ids())
    return {"settings":st,"scenarios":sc,"worker_configured":os.getenv("SMART_MARKETING_ENABLED","0")=="1","subscribed":sum(bool(u["broadcast_subscribed"] and not u["is_blocked"]) for u in users),"total_users":len(users),"test_recipients":len(pilot)}

async def campaigns(uid,query):
    require(uid)
    offset=int(query.get("offset","0"))
    if not 0<=offset<=100000:raise ValueError("invalid_offset")
    rows=await api("GET","smart_marketing_campaigns",{"order":"id.desc","limit":"21","offset":str(offset)})
    return {"items":[{**r,"id":str(r["id"])} for r in rows[:20]],"next_offset":offset+20 if len(rows)>20 else None}

async def change(uid,b):
    require(uid)
    if not isinstance(b,dict):raise ValueError("invalid_body")
    action=b.get("action");stamp=iso(now())
    if action=="global":
        if type(b.get("enabled")) is not bool or type(b.get("expected")) is not bool:raise ValueError("invalid_state")
        st=await settings()
        if not st or st["enabled"]!=b["expected"]:return {"ok":False}
        if b["enabled"] and st["delivery_mode"]=="admin_only" and not await eligible_ids():return {"ok":False}
        rows=await api("PATCH","smart_marketing_settings",{"id":"eq.1","enabled":"eq."+str(b["expected"]).lower(),"delivery_mode":"eq."+st["delivery_mode"]},{"enabled":b["enabled"],"updated_at":stamp},"return=representation")
    elif action=="settings":
        gap=integer(b.get("gap"),24,720);cap=integer(b.get("cap"),1,7);a=integer(b.get("start"),0,23);z=integer(b.get("end"),0,23)
        if a==z:raise ValueError("quiet_hours")
        rows=await api("PATCH","smart_marketing_settings",{"id":"eq.1"},{"min_gap_hours":gap,"max_per_7_days":cap,"quiet_start_hour":a,"quiet_end_hour":z,"updated_at":stamp},"return=representation")
    elif action=="scenario":
        key=b.get("scenario")
        if key not in SCENARIOS or type(b.get("enabled")) is not bool:raise ValueError("invalid_scenario")
        enabled=b["enabled"]
        rows=await api("PATCH","smart_marketing_scenarios",{"scenario_key":"eq."+key,"enabled":"eq."+str(not enabled).lower()},{"enabled":enabled,"enabled_at":stamp if enabled else None,"updated_at":stamp},"return=representation")
        if rows and not enabled:
            await api("PATCH","smart_marketing_deliveries",{"scenario_key":"eq."+key,"status":"eq.pending"},{"status":"cancelled","last_error":"scenario disabled"},"return=minimal")
    elif action=="scenario_edit":
        key=b.get("scenario");target=b.get("target")
        if key not in SCENARIOS or target not in TARGETS:raise ValueError("invalid_scenario")
        raw=b.get("bonus")
        if not isinstance(raw,str) or len(raw)>20:raise ValueError("invalid_bonus")
        try:n=Decimal(raw.replace(",","."))
        except ArithmeticError:raise ValueError("invalid_bonus")
        if not n.is_finite() or not 0<=n<=9999999999.99 or n!=n.quantize(Decimal(".01")):raise ValueError("invalid_bonus")
        data={"delay_hours":integer(b.get("delay"),1,8760),"cooldown_hours":integer(b.get("cooldown"),24,8760),"min_bonus":str(n),"message_text":clean(b.get("text"),3000),"button_text":clean(b.get("button"),64),"target":target,"updated_at":stamp}
        rows=await api("PATCH","smart_marketing_scenarios",{"scenario_key":"eq."+key,"enabled":"eq.false"},data,"return=representation")
    elif action=="campaign_save":
        data=campaign_values([clean(b.get("title"),120),clean(b.get("text"),3000),clean(b.get("button"),64),b.get("target"),b.get("segment")])
        if b.get("id") is None:
            rows=await api("POST","smart_marketing_campaigns",data={**data,"created_by":uid,"status":"draft"},prefer="return=representation")
        else:
            cid=ident(b["id"])
            rows=await api("PATCH","smart_marketing_campaigns",{"id":f"eq.{cid}","status":"eq.draft"},data,"return=representation")
    elif action=="schedule":
        cid=ident(b.get("id"))
        def parse(v):
            if not isinstance(v,str) or len(v)!=16:raise ValueError("invalid_date")
            return datetime.strptime(v,"%Y-%m-%dT%H:%M").replace(tzinfo=ZoneInfo("Europe/Kyiv"))
        a,z=parse(b.get("start")),parse(b.get("end"))
        if a<now() or not a<z<=a+timedelta(days=30):raise ValueError("invalid_schedule")
        rows=await api("PATCH","smart_marketing_campaigns",{"id":f"eq.{cid}","status":"eq.draft"},{"status":"scheduled","scheduled_at":iso(a),"expires_at":iso(z),"updated_at":stamp},"return=representation")
    elif action in ("pause","resume","cancel"):
        cid=ident(b.get("id"))
        filt={"id":f"eq.{cid}","status":{"pause":"eq.scheduled","resume":"eq.paused","cancel":"in.(draft,paused,scheduled)"}[action]}
        if action=="resume":filt["expires_at"]="gt."+stamp
        rows=await api("PATCH","smart_marketing_campaigns",filt,{"status":{"pause":"paused","resume":"scheduled","cancel":"cancelled"}[action],"updated_at":stamp},"return=representation")
        if rows and action=="cancel":
            await api("PATCH","smart_marketing_deliveries",{"campaign_id":f"eq.{cid}","status":"eq.pending"},{"status":"cancelled","last_error":"campaign stopped"},"return=minimal")
    else:raise ValueError("invalid_action")
    return {"ok":len(rows)==1}


MARKETING_CSS = """
.marketing-tabs{display:flex;gap:6px;margin:0 0 12px}.marketing-tabs button{flex:1;font-size:12px}.marketing-tabs .active{color:#ff8190;border-color:#7b3946}.marketing-form{display:grid;gap:8px;margin-top:12px}.marketing-form label{display:grid;gap:5px;font-size:12px;color:var(--muted)}.marketing-form input,.marketing-form textarea,.marketing-form select{width:100%;min-width:0;background:#25252c;color:inherit;border:1px solid var(--border);border-radius:10px;padding:10px;font:inherit}.marketing-form textarea{min-height:110px}.marketing-preview{white-space:pre-wrap;overflow-wrap:anywhere;padding:12px;border:1px solid var(--border);border-radius:10px;background:#24242b}.marketing-form details{margin:8px 0}.marketing-form summary{padding:8px 0}
"""
MARKETING_JS = """
let marketingMode='controls',campaignOffset=0;
const scenarioNames={abandoned_cart:'Покинуті кошики',inactive_14:'Неактивні 14 днів',inactive_30:'Неактивні 30 днів',inactive_60:'Неактивні 60 днів',bonus_reminder:'Нагадування про бонуси',personal_offer:'Персональні пропозиції',new_arrivals:'Новинки'};
const marketingTargets=[['home','Головна'],['cart','Кошик'],['club','Бонусний клуб'],['catalog','Каталог'],['new','Новинки']];
const marketingSegments=[['all','Усі підписані'],['new','Нові без покупок (7 днів)'],['buyers','Покупці (1+)'],['regular','Постійні (2+)'],['inactive','Неактивні (30 днів)'],['vip','VIP (5+)']];
function marketingTabs(){const r=node('div','marketing-tabs');for(const [key,title] of [['controls','Сценарії'],['campaigns','Кампанії'],['analytics','Аналітика']]){const b=node('button',marketingMode===key?'active':'',title);b.addEventListener('click',()=>{marketingMode=key;campaignOffset=0;load();});r.append(b);}panel.append(r);}
function mkForm(b){const f=node('div','marketing-form');b.append(f);return f;}
async function marketingSave(body,b,question){if(question&&!confirm(question))return;b.disabled=true;try{const r=await(await request('marketing-change',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();if(!r.ok)throw Error('Запис змінився або дія недоступна.');if(tab==='marketing')await load();msg('Зміни збережено.');}catch(e){msg(e.message+' Перевір актуальний стан перед повтором.');}finally{b.disabled=false;}}
function mkFields(f,item,isCampaign){const title=isCampaign?finField(f,'Назва',item?.title||''):null,text=finField(f,'Текст повідомлення',item?.message_text||'','textarea'),button=finField(f,'Текст кнопки',item?.button_text||'Відкрити'),target=catSelect(marketingTargets,item?.target||'catalog','Ціль'),segment=isCampaign?catSelect(marketingSegments,item?.segment||'all','Аудиторія'):null;f.append(target);if(segment)f.append(segment);text.maxLength=3000;button.maxLength=64;const preview=node('div','marketing-preview');f.append(preview);function render(){preview.textContent=(text.value||'Текст повідомлення')+'\\n\\n['+button.value+']\\n[Відписатися]';}text.addEventListener('input',render);button.addEventListener('input',render);render();return ()=>({...(title?{title:title.value,segment:segment.value}:{}),text:text.value,button:button.value,target:target.value});}
function showMarketing(d){const st=d.settings;grid([['Користувачі',d.total_users],['Підписані та доступні',d.subscribed],['Сценарії',d.scenarios.filter(x=>x.enabled).length+'/7'],['Автоматизація',st.enabled?'Увімкнено':'Вимкнено']]);const settings=block('Загальні налаштування'),f=mkForm(settings);settings.append(node('p','muted','Аудиторія: '+(st.delivery_mode==='subscribed'?'Підписані покупці':'Тестові адміністратори')+' · worker: '+(d.worker_configured?'налаштовано':'вимкнено')));const global=node('button','primary',st.enabled?'Вимкнути автоматизацію':'Увімкнути автоматизацію');global.addEventListener('click',()=>marketingSave({action:'global',enabled:!st.enabled,expected:st.enabled},global,st.enabled?'Зупинити автоматичний маркетинг?':'Увімкнути надсилання за чинними правилами та згодою клієнтів?'));f.append(global);const gap=finField(f,'Мінімальний інтервал, год (24–720)',st.min_gap_hours,'number'),cap=finField(f,'Максимум за 7 днів (1–7)',st.max_per_7_days,'number'),a=finField(f,'Початок тиші, год',st.quiet_start_hour,'number'),z=finField(f,'Кінець тиші, год',st.quiet_end_hour,'number'),save=node('button','','Зберегти обмеження');f.append(save);save.addEventListener('click',()=>marketingSave({action:'settings',gap:Number(gap.value),cap:Number(cap.value),start:Number(a.value),end:Number(z.value)},save,'Змінити обмеження розсилок? Час Києва.'));
for(const x of d.scenarios){const b=block(scenarioNames[x.scenario_key]||x.scenario_key);b.append(node('p','muted',(x.enabled?'Увімкнено':'Вимкнено')+' · затримка '+x.delay_hours+' год · повтор '+x.cooldown_hours+' год'),node('div','marketing-preview',x.message_text));const toggle=node('button','full',x.enabled?'Вимкнути':'Увімкнути');toggle.addEventListener('click',()=>marketingSave({action:'scenario',scenario:x.scenario_key,enabled:!x.enabled},toggle,x.enabled?'Вимкнути сценарій і скасувати очікувані повідомлення?':'Увімкнути сценарій?'));b.append(toggle);if(!x.enabled){const det=node('details');det.append(node('summary','','Редагувати сценарій'));b.append(det);const f=mkForm(det),delay=finField(f,'Затримка, год',x.delay_hours,'number'),cooldown=finField(f,'Повтор, год',x.cooldown_hours,'number'),bonus=finField(f,'Мінімум бонусів',x.min_bonus),fields=mkFields(f,x,false),save=node('button','primary','Зберегти сценарій');f.append(save);save.addEventListener('click',()=>marketingSave({action:'scenario_edit',scenario:x.scenario_key,delay:Number(delay.value),cooldown:Number(cooldown.value),bonus:bonus.value,...fields()},save,'Зберегти сценарій?'));}}note('Згода клієнта, спільний ліміт і тихі години перевіряються перед надсиланням. Режим тестової аудиторії змінюється у Telegram CRM.');}
function showCampaigns(d){const create=block('Нова кампанія'),det=node('details');det.append(node('summary','','Створити чернетку'));create.append(det);const f=mkForm(det),fields=mkFields(f,null,true),save=node('button','primary','Зберегти чернетку');f.append(save);save.addEventListener('click',()=>marketingSave({action:'campaign_save',id:null,...fields()},save,'Створити лише чернетку без надсилання?'));for(const x of d.items){const b=block(x.title);b.append(node('p','muted','#'+x.id+' · '+x.status+' · '+(marketingSegments.find(v=>v[0]===x.segment)?.[1]||x.segment)),node('div','marketing-preview',x.message_text),node('p','muted','Початок: '+orderDate(x.scheduled_at)+' · кінець: '+orderDate(x.expires_at)));if(x.status==='draft'){const edit=node('details');edit.append(node('summary','','Редагувати'));b.append(edit);const ef=mkForm(edit),get=mkFields(ef,x,true),sb=node('button','primary','Зберегти');ef.append(sb);sb.addEventListener('click',()=>marketingSave({action:'campaign_save',id:x.id,...get()},sb,'Зберегти чернетку?'));const sf=mkForm(b),a=finField(sf,'Початок за Києвом','','datetime-local'),z=finField(sf,'Кінець за Києвом','','datetime-local'),plan=node('button','primary','Запланувати надсилання');sf.append(plan);plan.addEventListener('click',()=>marketingSave({action:'schedule',id:x.id,start:a.value,end:z.value},plan,'Запланувати реальну рекламну кампанію «'+x.title+'» для сегмента '+x.segment+'? Надсилання відбудеться за згодою, лімітами та часом тиші.'));}for(const [allowed,action,title] of [[x.status==='scheduled','pause','Призупинити'],[x.status==='paused','resume','Відновити'],[['draft','scheduled','paused'].includes(x.status),'cancel','Скасувати']]){if(!allowed)continue;const btn=node('button','full',title);btn.addEventListener('click',()=>marketingSave({action,id:x.id},btn,title+' кампанію?'));b.append(btn);}}if(!d.items.length)panel.append(node('p','empty-chart','Кампаній немає.'));panel.append(customerPages(campaignOffset,d.next_offset,o=>{campaignOffset=o;load();}));note('Кампанії використовують чинний Smart Marketing worker. Звичайні розсилки з фото залишаються у Telegram CRM.');}
async function renderMarketing(signal,current){marketingTabs();const path=marketingMode==='controls'?'marketing-controls':marketingMode==='campaigns'?'marketing-campaigns?offset='+campaignOffset:'data?section=marketing&'+queryPeriod();const d=await(await request(path,{signal})).json();if(current!==seq)return;if(marketingMode==='controls')showMarketing(d);else if(marketingMode==='campaigns')showCampaigns(d);else report(d.text,'Ефективність маркетингу');markUpdated();msg('');}
"""
