"""Same-origin administrator Telegram Mini App, no customer-side secrets."""
import asyncio
import json
import logging
from decimal import Decimal
from datetime import date, datetime, timedelta, time
from html import unescape
from urllib.parse import urlsplit
from aiohttp import web
from mini_app_auth import validate_init_data
from admin_reports import admins, snapshot, workbook, preferences, set_preference, CADENCES
from admin_stats import PERIODS, get_period, KYIV
from admin_panel import customer_product_report, marketing_insights_report
import admin_web_auth as browser_auth
import admin_web_orders as web_orders
import admin_web_delivery as web_delivery
import admin_web_catalog as web_catalog
import admin_catalog_pro as catalog_pro
import admin_web_customers as web_customers
import admin_web_loyalty as web_loyalty
import admin_web_finance as web_finance
import admin_web_marketing as web_marketing
import admin_web_settings as web_settings
from types import SimpleNamespace

HTML = """<!doctype html><html lang="uk"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"><title>SHOESSELLER ADMIN</title><link rel="stylesheet" href="/admin-app.css"><script src="https://telegram.org/js/telegram-web-app.js"></script><script defer src="/admin-app.js"></script></head><body><main><header><div class="mark">S<span>.</span></div><div><small>SHOESSELLER</small><h1>Business <span>Analytics</span></h1></div><div class="header-actions"><button id="refresh" aria-label="Оновити" title="Оновити">↻</button><button id="sign-out" aria-label="Вийти з веб-сесії" title="Вийти з веб-сесії" hidden>↪</button></div></header><div id="notice" role="status">Перевіряємо доступ…</div><section id="login" class="block" hidden><h2>Вхід до SHOESSELLER Business</h2><p class="muted">У приватному чаті з ботом введи /admin login. Встав одноразовий код нижче. Термін дії — 5 хвилин.</p><label for="code">Одноразовий код</label><input id="code" type="password" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="43"><button id="sign-in" class="full primary">Увійти</button></section><section id="content" hidden><div class="page-head"><div><div class="eyebrow">РОБОЧИЙ ПРОСТІР</div><h2 id="section-title">Огляд магазину</h2><p class="muted">SHOESSELLER Business 2.9</p></div><span id="updated" class="muted"></span></div><div class="toolbar period-toolbar"><label for="period">Період</label><select id="period"><option value="today" selected>Сьогодні</option><option value="yesterday">Вчора</option><option value="week">7 днів</option><option value="month">30 днів</option><option value="year">365 днів</option><option value="all">За весь час</option><option value="custom">Свій період</option></select></div><div id="custom" class="block" hidden><div class="toolbar"><label for="from">Від</label><input id="from" type="date"></div><div class="toolbar"><label for="to">До</label><input id="to" type="date"></div><button id="apply" class="full primary">Застосувати</button><p class="muted">До 366 днів включно.</p></div><div id="panel"></div></section><footer>Внутрішня аналітика · UAH · Europe/Kyiv</footer></main><nav id="nav" hidden aria-label="Розділи"><div class="side-brand">SHOESSELLER <small>BUSINESS 2.9</small></div><button data-tab="home" class="active">⌂<span>Огляд</span></button><button data-tab="orders">▣<span>Замовлення</span></button><button data-tab="finance">₴<span>Фінанси</span></button><button data-tab="customers">◎<span>Клієнти</span></button><button id="more-nav" aria-expanded="false" aria-controls="more-panel">⋯<span>Ще</span></button><div id="more-panel" class="more-panel"><button data-tab="catalog">◇<span>Каталог</span></button><button data-tab="products">▥<span>Аналітика товарів</span></button><button data-tab="loyalty">◇<span>Лояльність</span></button><button data-tab="customer-insights">◎<span>Аналітика клієнтів</span></button><button data-tab="marketing">↗<span>Маркетинг</span></button><button data-tab="reports">▤<span>Звіти</span></button><button data-tab="settings">⚙<span>Налаштування</span></button></div></nav></body></html>"""

CSS = """*{box-sizing:border-box} [hidden]{display:none!important} :root{color-scheme:dark;--red:#ff394e;--muted:#a4a4ad;--border:#303037;--panel:#19191e} body{margin:0;background:#101013;color:#f7f7f9;font:14px system-ui,-apple-system,sans-serif} main{max-width:850px;margin:auto;padding:calc(20px + env(safe-area-inset-top)) 16px calc(100px + env(safe-area-inset-bottom))} header{display:flex;align-items:center;gap:12px;margin:0 0 20px} .mark{display:grid;place-items:center;background:#24242b;border:1px solid #36363e;width:50px;height:50px;border-radius:15px;font-weight:900;font-size:25px;font-style:italic;position:relative}.mark span{position:absolute;right:8px;bottom:5px;color:var(--red)} small{letter-spacing:2px;font-size:10px;color:var(--muted);font-weight:700} h1{font-size:19px;margin:3px 0 0} h1 span{color:var(--red)} button,select,input[type=date],input[type=password]{font:inherit;color:inherit;background:#25252c;border:1px solid var(--border);border-radius:12px;padding:10px;cursor:pointer} button:disabled{opacity:.45;cursor:default} button:focus-visible,select:focus-visible{outline:2px solid var(--red)} #refresh{margin-left:auto;font-size:22px;width:43px} #notice{padding:12px;border:1px solid var(--border);border-radius:12px;margin:12px 0;color:var(--muted)} #code{display:block;width:100%;margin:10px 0} .toolbar{display:flex;align-items:center;justify-content:space-between;margin-bottom:15px;color:var(--muted)} .grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.card,.block{border:1px solid var(--border);background:var(--panel);border-radius:16px;padding:14px;min-width:0}.card small{letter-spacing:0;font-size:12px;font-weight:500}.value{font-size:clamp(17px,5vw,29px);font-weight:750;margin-top:8px;overflow-wrap:anywhere}.block{margin-top:12px}.block h2{font-size:15px;margin:0 0 12px}.muted,footer{color:var(--muted);font-size:12px;line-height:1.5} footer{margin-top:20px} .report{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.65;font-size:13px}.barrow{display:grid;grid-template-columns:70px 1fr 90px;align-items:center;gap:8px;margin:10px 0;font-size:11px}.track{background:#303037;border-radius:5px;height:9px;overflow:hidden}.fill{height:100%;background:var(--red);border-radius:5px}.amount{text-align:right;font-variant-numeric:tabular-nums}.full{width:100%;margin:6px 0}.primary{background:var(--red);border:0;color:#fff;font-weight:700}.switch{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:9px 0}.switch input{accent-color:var(--red);width:22px;height:22px} nav{position:fixed;bottom:0;left:0;right:0;display:grid;grid-template-columns:repeat(6,1fr);background:#19191f;border-top:1px solid var(--border);padding:6px 3px calc(8px + env(safe-area-inset-bottom));z-index:10} nav button{background:none;border:none;border-radius:10px;font-size:21px;padding:5px 0;color:var(--muted)}nav button span{font-size:10px;display:block;margin-top:3px}nav button.active{color:var(--red);background:#2a2026} @media(min-width:700px){.grid{grid-template-columns:repeat(4,minmax(0,1fr))}nav{max-width:850px;margin:auto;border-radius:14px 14px 0 0}}
/* Business 2.1 */
header{margin-bottom:16px;gap:9px}header .mark{width:42px;height:42px;flex-shrink:0}header h1{font-size:17px;letter-spacing:-.4px}.header-actions{margin-left:auto;display:flex;gap:6px}.header-actions button,#refresh{width:40px;height:40px;padding:0;margin:0;font-size:22px}.page-head{display:flex;justify-content:space-between;align-items:flex-start;gap:8px;margin:12px 0 16px}.page-head h2{font-size:25px;letter-spacing:-.7px;margin:4px 0}.page-head p{margin:3px 0}.eyebrow{font-size:9px;color:var(--red);letter-spacing:1.6px;font-weight:700}#updated{font-size:10px;white-space:nowrap}.period-toolbar{padding:8px 10px;background:#19191e;border:1px solid var(--border);border-radius:13px}.period-toolbar select{max-width:70%;padding:7px;font-size:13px}.side-brand{display:none}nav{grid-template-columns:repeat(5,minmax(0,1fr));max-width:none;margin:0;border-radius:0;gap:3px}nav button{min-height:49px;min-width:0}.more-panel{display:none;position:absolute;right:9px;bottom:calc(73px + env(safe-area-inset-bottom));background:#25252c;border:1px solid #404048;border-radius:14px;padding:7px;width:190px;box-shadow:0 10px 30px #0008}.more-panel.open{display:block}.more-panel button{display:flex;align-items:center;gap:12px;padding:10px;text-align:left;width:100%}.more-panel button span{font-size:13px;margin:0}
@media(min-width:900px){main{max-width:1400px;margin-left:230px;padding:28px 30px 40px}body:has(#nav[hidden]) main{margin:auto;max-width:760px}nav{top:0;bottom:0;left:0;right:auto;width:230px;display:flex;flex-direction:column;padding:24px 13px;border-top:0;border-right:1px solid var(--border)}.side-brand{display:block;padding:12px 9px 25px;font-weight:800;letter-spacing:1px}.side-brand small{display:block;margin-top:6px}nav button{display:flex;align-items:center;text-align:left;padding:10px 13px;gap:12px;width:100%;font-size:23px}nav button span{font-size:13px;margin:0}#more-nav{display:none}.more-panel,.more-panel.open{display:block;position:static;width:auto;border:0;background:none;box-shadow:none;padding:0}.grid{grid-template-columns:repeat(3,minmax(0,1fr))}.card{padding:19px}}

/* Business 2.1 dashboard */
.grid{gap:9px}.card{padding:13px}.card small{display:block;font-size:11px;line-height:1.35}.value{font-size:clamp(18px,4.9vw,27px);letter-spacing:-.6px;font-variant-numeric:tabular-nums}.card.feature{background:linear-gradient(145deg,#332129,#19191e 80%);border-color:#56333d}.card.feature .value{color:#ff6777}.card .detail{display:block;margin-top:6px;color:var(--muted);font-size:10px;line-height:1.35}.queue{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}.queue-item{background:#23232b;border:1px solid var(--border);padding:10px;border-radius:11px;min-width:0}.queue-item span{font-size:11px;color:var(--muted);overflow-wrap:anywhere}.queue-item b{display:block;font-size:22px;margin:7px 0 1px}.quick-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.quick-grid button{display:flex;align-items:center;justify-content:space-between;gap:6px;text-align:left;min-height:44px;font-size:12px}.quick-grid button span:last-child{color:var(--red);font-size:18px}.empty-chart{padding:25px 10px;text-align:center;border:1px dashed #3b3b45;border-radius:12px;color:var(--muted);font-size:12px}.empty-chart strong{display:block;color:#e5e5eb;margin-bottom:6px;font-size:14px}.graph{display:flex;align-items:flex-end;gap:4px;min-height:120px;border-bottom:1px solid #34343c;padding-bottom:5px}.graph-item{flex:1;min-width:0;text-align:center}.graph-value{font-size:10px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;margin-bottom:5px}.graph-bar{background:linear-gradient(180deg,#ff5467,#b72c40);border-radius:5px 5px 2px 2px;width:min(26px,75%);margin:auto}.graph-date{font-size:10px;color:var(--muted);margin-top:5px;white-space:nowrap}.barrow{grid-template-columns:48px 1fr 85px}
@media(min-width:900px){.card{padding:19px}.value{font-size:29px}.quick-grid{grid-template-columns:repeat(4,minmax(0,1fr))}.graph{min-height:150px}}
"""

JS = """'use strict';
const tg=window.Telegram?.WebApp;
const init=tg?.initData||'';
const el=id=>document.getElementById(id);
const panel=el('panel'),notice=el('notice'),period=el('period');
const tabs=['home','orders','finance','customers','catalog','products','customer-insights','loyalty','marketing','reports','settings'];
let tab='home',seq=0,controller=null;
const nf=new Intl.NumberFormat('uk-UA',{maximumFractionDigits:2});
let adminIdentity='';
const cash=v=>v===null||v===undefined||!Number.isFinite(Number(v))?'—':nf.format(Number(v))+' ₴';
function privateStorageKey(key){if(!adminIdentity)throw Error('Потрібна авторизація.');return 'ss_admin_'+adminIdentity+'_'+key;}
function node(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;}
function msg(text){notice.hidden=!text;notice.textContent=text||'';}
async function request(path,opts={}){
  const headers={...(init?{'Authorization':'tma '+init}:{}),...opts.headers};
  const response=await fetch('/admin-api/'+path,{...opts,headers,cache:'no-store',credentials:init?'omit':'same-origin'});
  if(!response.ok){const error=new Error(response.status===401?(init?'Відкрий застосунок заново через Telegram.':'Увійди за одноразовим кодом.'):response.status===403?'Доступ лише адміністраторам.':'Дані тимчасово недоступні.');error.status=response.status;throw error;}
  return response;
}
function grid(items){const g=node('div','grid');for(const [name,value,detail,featured] of items){const c=node('div','card'+(featured?' feature':''));c.append(node('small','',name),node('div','value',String(value)));if(detail)c.append(node('span','detail',detail));g.append(c);}panel.append(g);}
function block(title){const b=node('section','block');b.append(node('h2','',title));panel.append(b);return b;}
function note(text){panel.append(node('p','muted',text));}
function queryPeriod(){const q=new URLSearchParams({period:period.value});if(period.value==='custom'){const from=el('from').value,to=el('to').value;if(!from||!to||from>to)throw new Error('Вибери коректний період.');q.set('from',from);q.set('to',to);}return q.toString();}
function syncPeriod(){document.querySelector('.period-toolbar').hidden=['orders','catalog','customers','loyalty','settings'].includes(tab)||(tab==='finance'&&finMode==='expenses')||(tab==='marketing'&&marketingMode!=='analytics');const allowed=['home','finance','reports'].includes(tab);period.querySelector('[value=custom]').disabled=!allowed;if(!allowed&&period.value==='custom')period.value='month';el('custom').hidden=period.value!=='custom'||(tab==='finance'&&finMode==='expenses');}
function resultChart(rows){const b=block('Внесений фінансовий результат · останні 14 дат');if(!rows.length){b.append(node('p','muted','Немає даних'));return;}const recent=rows.slice(-14),max=Math.max(1,...recent.map(r=>Math.abs(Number(r[5]))));for(const r of recent){const row=node('div','barrow'),track=node('div','track'),fill=node('div','fill'),v=Number(r[5]);fill.style.width=(Math.abs(v)/max*100)+'%';fill.style.background=v<0?'#ff394e':'#39b881';track.append(fill);row.append(node('span','',shortDay(r[0])),track,node('span','amount',cash(v)));b.append(row);b.append(node('div','muted','Закрито фінансово: '+r[6]+'/'+r[7]));}b.append(node('p','muted','Показує лише внесені фінансові записи та витрати; неповні дані не є чистим прибутком.'));}
function shortDay(s){return s.slice(8,10)+'.'+s.slice(5,7);}
function chart(rows){const b=block('Динаміка обороту');const recent=rows.slice(-7);if(!recent.length){const empty=node('div','empty-chart');empty.append(node('strong','','Поки немає продажів'),node('span','','Графік з’явиться після перших замовлень.'));b.append(empty);return;}const max=Math.max(1,...recent.map(r=>Math.max(0,Number(r[3]))));const g=node('div','graph');for(const r of recent){const col=node('div','graph-item'),v=Math.max(0,Number(r[3])),bar=node('div','graph-bar');bar.style.height=Math.max(2,v/max*105)+'px';col.title=shortDay(r[0])+': '+cash(v);col.append(node('div','graph-value',nf.format(v)),bar,node('div','graph-date',shortDay(r[0])));g.append(col);}b.append(g);b.append(node('p','muted','Останні 7 дат з даними · за датою створення замовлення'));}
function dashboard(d){const incomplete=d.closed>d.settled;grid([['Оборот',cash(d.turnover),'Виконані без повернення',true],['Замовлення',d.orders,'За вибраний період'],['Виконані',d.completed,'Без ознак повернення'],['Середній чек',d.completed?cash(d.average):'—','На виконане замовлення'],['Витрати',cash(d.expenses),'Внесені витрати'],['Фінансовий результат',incomplete&&d.settled===0?'—':cash(d.result),incomplete?'Неповні фінансові дані':'За внесеними даними']]);const q=block('Стан замовлень за період'),row=node('div','queue');for(const [label,value] of [['Активні',d.active],['Скасовані',d.cancelled],['Ознаки повернення',d.returned]]){const item=node('div','queue-item');item.append(node('span','',label),node('b','',String(value)));row.append(item);}q.append(row);const quick=block('Швидкі дії'),buttons=node('div','quick-grid');for(const [key,label] of [['orders','Замовлення'],['finance','Фінанси'],['customers','Клієнти'],['reports','Експорт Excel']]){const b=node('button','',undefined);b.type='button';b.append(node('span','',label),node('span','','→'));b.addEventListener('click',()=>activateTab(key));buttons.append(b);}quick.append(buttons);chart(d.days);if(d.days.length)resultChart(d.days);note('Фінансово закриті: '+d.settled+'/'+d.closed+'. Фінансовий результат враховує лише внесені записи.');}
function report(text,title){block(title).append(node('div','report',text));}
async function load(){
  const current=++seq;controller?.abort();controller=new AbortController();
  const signal=controller.signal;panel.replaceChildren();msg('Завантажуємо дані…');
  syncPeriod();el('section-title').textContent=({home:'Огляд магазину',orders:'Замовлення',finance:'Фінансовий центр',customers:'Клієнти',loyalty:'Лояльність','customer-insights':'Аналітика клієнтів',catalog:'Каталог та вітрина',products:'Аналітика товарів',marketing:'Маркетинг',reports:'Звіти',settings:'Налаштування'})[tab];el('updated').textContent='';
  try{
    if(tab==='orders'){await renderOrders(signal,current);return;}
    if(tab==='catalog'){await renderCatalog(signal,current);return;}
    if(tab==='customers'){await renderCustomers(signal,current);return;}
    if(tab==='loyalty'){await renderLoyalty(signal,current);return;}
    if(tab==='finance'){await renderFinance(signal,current);return;}
    if(tab==='marketing'){await renderMarketing(signal,current);return;}
    if(tab==='settings'){await renderSettings(signal,current);return;}
    if(tab==='reports'){
      const d=await(await request('preferences',{signal})).json();if(current!==seq)return;
      const b=block('Автоматичні звіти');
      for(const [key,title] of Object.entries({daily:'Щодня · 09:00',weekly:'Понеділок · 09:00',monthly:'1 число · 09:00'})){
        const row=node('label','switch'),input=node('input');input.type='checkbox';input.checked=!!d[key];row.append(node('span','',title),input);b.append(row);
        input.addEventListener('change',async()=>{const wanted=input.checked;input.disabled=true;try{await request('preferences',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({cadence:key,enabled:wanted})});msg('Налаштування збережено');}catch(e){input.checked=!wanted;msg(e.message);}finally{input.disabled=false;}});
      }
      const exp=block('Експорт Excel'),button=node('button','full primary','Завантажити звіт XLSX');
      exp.append(button);button.addEventListener('click',async()=>{button.disabled=true;try{const res=await request('export?'+queryPeriod());const blob=await res.blob();const url=URL.createObjectURL(blob),link=node('a');link.href=url;link.download='SHOESSELLER_'+period.value+'.xlsx';document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);msg('Файл підготовлено. Якщо Telegram не підтримує завантаження, скористайся CRM → Звіти та Excel.');}catch(e){msg(e.message);}finally{button.disabled=false;}});
      note('Автозвіти можуть затримуватися, якщо сервер спить.');markUpdated();msg('');return;
    }
    const d=await(await request('data?section='+tab+'&'+queryPeriod(),{signal})).json();if(current!==seq)return;
    if(tab==='home'){
      dashboard(d);
    }else{report(d.text,{'customer-insights':'Покупці',products:'Моделі та розміри',marketing:'Ефективність маркетингу'}[tab]);}
    note('Періоди замовлень — за датою створення.');markUpdated();msg('');
  }catch(e){if(e.name==='AbortError'||current!==seq)return;msg(e.message);if(e.status===401||e.status===403){el('content').hidden=true;el('nav').hidden=true;el('login').hidden=!!init;el('sign-out').hidden=true;}}
}
function resetPrivateView(){tab='home';orderSelected=null;orderSearch='';orderCategory='all';orderOffset=0;customerSelected=null;customerSearch='';customerCategory='all';customerOffset=0;customerOrderOffset=0;catSelected=null;catQuery='';catOffset=0;catBrand='';catSize='';catSort='name';catMode='catalog';finMode='overview';expenseOffset=0;expenseCategory='all';expenseState='active';loyaltyMode='overview';promoOffset=0;promoCategory='all';marketingMode='controls';campaignOffset=0;for(const x of el('nav').querySelectorAll('button[data-tab]')){const active=x.dataset.tab==='home';x.classList.toggle('active',active);if(active)x.setAttribute('aria-current','page');else x.removeAttribute('aria-current');}el('more-nav').classList.remove('active');closeMore();}
async function start(){
  try{if(init){tg.ready();tg.expand();}const access=await(await request('access')).json();if(typeof access.admin_id!=='string'||!/^[0-9]+$/.test(access.admin_id))throw Error('Не вдалося підтвердити адміністратора.');if(adminIdentity!==access.admin_id){resetPrivateView();adminIdentity=access.admin_id;}el('login').hidden=true;el('sign-out').hidden=!!init;el('content').hidden=false;el('nav').hidden=false;await load();}catch(e){msg(e.message);el('login').hidden=!!init;}
}
el('sign-in').addEventListener('click',async()=>{const b=el('sign-in'),input=el('code'),code=input.value.trim();if(!/^[A-Za-z0-9_-]{43}$/.test(code)){msg('Встав повний одноразовий код.');return;}b.disabled=true;try{await request('login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code})});input.value='';await start();}catch(e){msg(e.status===401?'Код недійсний, використаний або прострочений. Отримай новий через /admin login.':e.message);}finally{b.disabled=false;}});
el('sign-out').addEventListener('click',async()=>{try{await request('logout',{method:'POST'});++seq;controller?.abort();panel.replaceChildren();resetPrivateView();adminIdentity='';el('content').hidden=true;el('nav').hidden=true;el('login').hidden=false;el('sign-out').hidden=true;msg('Сесію завершено.');}catch(e){msg(e.message);}});
el('refresh').addEventListener('click',()=>{if(el('content').hidden)start();else load();});
period.addEventListener('change',()=>{syncPeriod();if(period.value!=='custom')load();else msg('Вибери дати та натисни «Застосувати».');});
el('apply').addEventListener('click',load);
function markUpdated(){el('updated').textContent='Оновлено '+new Intl.DateTimeFormat('uk-UA',{timeZone:'Europe/Kyiv',hour:'2-digit',minute:'2-digit'}).format(new Date());}
function closeMore(){el('more-panel').classList.remove('open');el('more-nav').setAttribute('aria-expanded','false');}
function activateTab(key){if(!tabs.includes(key))return;if(key==='orders'&&tab!=='orders')orderSelected=null;tab=key;for(const x of el('nav').querySelectorAll('button[data-tab]')){const active=x.dataset.tab===key;x.classList.toggle('active',active);if(active)x.setAttribute('aria-current','page');else x.removeAttribute('aria-current');}el('more-nav').classList.toggle('active',['catalog','products','customer-insights','loyalty','marketing','reports','settings'].includes(key));closeMore();window.scrollTo(0,0);load();}
el('nav').addEventListener('click',e=>{const b=e.target.closest('button[data-tab]');if(b)activateTab(b.dataset.tab);});
el('more-nav').addEventListener('click',()=>{const open=el('more-panel').classList.toggle('open');el('more-nav').setAttribute('aria-expanded',String(open));});
document.addEventListener('click',e=>{if(!el('nav').contains(e.target))closeMore();});
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeMore();});
"""
CSS += """\n.more-panel{max-height:calc(100dvh - 100px);overflow-y:auto}nav button span{white-space:normal;overflow-wrap:anywhere} @media(min-width:900px){nav{overflow-y:auto}.more-panel{max-height:none;overflow:visible;flex-shrink:0}}\n"""
CSS += web_orders.ORDERS_CSS + web_catalog.CATALOG_CSS + catalog_pro.PRO_CSS + web_customers.CUSTOMERS_CSS + web_loyalty.LOYALTY_CSS + web_finance.FINANCE_CSS + web_marketing.MARKETING_CSS + web_settings.SETTINGS_CSS
JS += web_orders.ORDERS_JS + web_delivery.DELIVERY_JS + web_catalog.CATALOG_JS + catalog_pro.PRO_JS + web_customers.CUSTOMERS_JS + web_loyalty.LOYALTY_JS + web_finance.FINANCE_JS + web_marketing.MARKETING_JS + web_settings.SETTINGS_JS + "\nstart();\n"


def setup_admin_app(app, token, base_url, bot, get_brand):
    parsed = urlsplit(base_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("Admin Mini App requires HTTPS")
    origin = parsed.scheme+"://"+parsed.netloc
    headers = {
        "Cache-Control":"no-store",
        "X-Content-Type-Options":"nosniff",
        "Referrer-Policy":"no-referrer",
        "Content-Security-Policy":"default-src 'none'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data: blob: https:; base-uri 'none'; form-action 'none'; frame-ancestors https://web.telegram.org https://*.telegram.org",
    }
    def response(data,status=200):
        return web.json_response(data,status=status,headers=headers,dumps=lambda obj:json.dumps(obj,default=lambda v:str(v) if isinstance(v,Decimal) else None,ensure_ascii=False))
    async def page(request):
        return web.Response(text=HTML,content_type="text/html",headers=headers)
    async def css(request):
        return web.Response(text=CSS,content_type="text/css",headers=headers)
    async def js(request):
        return web.Response(text=JS,content_type="application/javascript",headers=headers)
    async def api_handler(request):
        if request.headers.get("Origin") not in (None,origin):
            return response({"error":"origin_denied"},403)
        action=request.match_info["action"]
        if request.method=="POST" and request.headers.get("Origin")!=origin:
            return response({"error":"origin_denied"},403)
        raw=request.headers.get("Authorization","")
        cookie=request.cookies.get(browser_auth.COOKIE,"")
        try:
            if action=="login" and request.method=="POST":
                if request.content_type!="application/json" or request.content_length is None or request.content_length>1024:
                    return response({"error":"invalid_request"},400)
                body=await request.json()
                if not isinstance(body,dict):
                    return response({"error":"invalid_request"},400)
                session=await browser_auth.exchange(body.get("code"))
                if not session:
                    return response({"error":"invalid_code"},401)
                await browser_auth.revoke(cookie)
                result=response({"ok":True})
                result.set_cookie(browser_auth.COOKIE,session,max_age=browser_auth.SESSION_SECONDS,secure=True,httponly=True,samesite="Strict",path="/admin-api/")
                return result
            if action=="logout" and request.method=="POST":
                await browser_auth.revoke(cookie)
                result=response({"ok":True})
                result.del_cookie(browser_auth.COOKIE,path="/admin-api/")
                return result
            if raw:
                if not raw.startswith("tma "):
                    return response({"error":"invalid_telegram_data"},401)
                try:
                    user=validate_init_data(raw[4:],token)
                except (ValueError,TypeError,UnicodeError,OverflowError):
                    return response({"error":"invalid_telegram_data"},401)
            else:
                uid=await browser_auth.identity(cookie)
                if uid is None:
                    return response({"error":"login_required"},401)
                user=SimpleNamespace(id=uid)
            if user.id not in admins():
                return response({"error":"admin_required"},403)
        except Exception:
            logging.warning("Admin web authentication failed")
            return response({"error":"temporarily_unavailable"},503)
        if action in ("settings-overview","settings-diagnostics","settings-change"):
            try:
                if action=="settings-overview" and request.method=="GET":
                    return response(await web_settings.overview(user.id,cookie,bool(raw)))
                if action=="settings-diagnostics" and request.method=="GET":
                    return response(await web_settings.diagnostics(user.id,bot))
                if action=="settings-change" and request.method=="POST":
                    if request.content_type!="application/json" or request.content_length is None or request.content_length>8192:
                        return response({"error":"invalid_request"},400)
                    return response(await web_settings.change(user.id,await request.json(),cookie,bool(raw)))
                return response({"error":"method_not_allowed"},405)
            except ValueError:
                return response({"error":"invalid_settings_request"},400)
            except Exception:
                logging.warning("Admin settings request failed: %s",action)
                return response({"error":"temporarily_unavailable"},503)
        if action in ("marketing-controls","marketing-campaigns","marketing-change"):
            try:
                if action=="marketing-controls" and request.method=="GET":
                    return response(await web_marketing.overview(user.id))
                if action=="marketing-campaigns" and request.method=="GET":
                    return response(await web_marketing.campaigns(user.id,request.query))
                if action=="marketing-change" and request.method=="POST":
                    if request.content_type!="application/json" or request.content_length is None or request.content_length>32768:
                        return response({"error":"invalid_request"},400)
                    return response(await web_marketing.change(user.id,await request.json()))
                return response({"error":"method_not_allowed"},405)
            except (ValueError,ArithmeticError):
                return response({"error":"invalid_marketing_request"},400)
            except Exception:
                logging.warning("Admin marketing request failed: %s",action)
                return response({"error":"temporarily_unavailable"},503)
        if action in ("finance-order","finance-expenses","finance-change"):
            try:
                if action=="finance-order" and request.method=="GET":
                    data=await web_finance.order_detail(user.id,request.query)
                    return response(data) if data is not None else response({"error":"not_found"},404)
                if action=="finance-expenses" and request.method=="GET":
                    return response(await web_finance.expenses(user.id,request.query))
                if action=="finance-change" and request.method=="POST":
                    if request.content_type!="application/json" or request.content_length is None or request.content_length>8192:
                        return response({"error":"invalid_request"},400)
                    return response(await web_finance.change(user.id,await request.json()))
                return response({"error":"method_not_allowed"},405)
            except ValueError:
                return response({"error":"invalid_finance_request"},400)
            except Exception:
                logging.warning("Admin finance request failed: %s",action)
                return response({"error":"temporarily_unavailable"},503)
        if action in ("loyalty-overview","loyalty-history","loyalty-promos","loyalty-change"):
            try:
                if action=="loyalty-overview" and request.method=="GET":
                    return response(await web_loyalty.overview(user.id))
                if action=="loyalty-history" and request.method=="GET":
                    return response(await web_loyalty.history(user.id,request.query))
                if action=="loyalty-promos" and request.method=="GET":
                    return response(await web_loyalty.promos(user.id,request.query))
                if action=="loyalty-change" and request.method=="POST":
                    if request.content_type!="application/json" or request.content_length is None or request.content_length>8192:
                        return response({"error":"invalid_request"},400)
                    return response(await web_loyalty.change(user.id,await request.json(),bot))
                return response({"error":"method_not_allowed"},405)
            except ValueError:
                return response({"error":"invalid_loyalty_request"},400)
            except Exception:
                logging.warning("Admin loyalty request failed: %s",action)
                return response({"error":"temporarily_unavailable"},503)
        if action in ("customers","customer-detail","customer-change"):
            try:
                if action=="customers" and request.method=="GET":
                    return response(await web_customers.listing(user.id,request.query))
                if action=="customer-detail" and request.method=="GET":
                    data=await web_customers.detail(user.id,request.query)
                    return response(data) if data is not None else response({"error":"not_found"},404)
                if action=="customer-change" and request.method=="POST":
                    if request.content_type!="application/json" or request.content_length is None or request.content_length>8192:
                        return response({"error":"invalid_request"},400)
                    return response(await web_customers.change(user.id,await request.json(),bot))
                return response({"error":"method_not_allowed"},405)
            except ValueError:
                return response({"error":"invalid_customer_request"},400)
            except Exception:
                logging.warning("Admin customer request failed: %s",action)
                return response({"error":"temporarily_unavailable"},503)
        if action=="catalog-pro":
            try:
                if request.method!="POST":
                    return response({"error":"method_not_allowed"},405)
                if request.content_type!="application/json" or request.content_length is None or request.content_length>800000:
                    return response({"error":"invalid_request"},400)
                return response(await catalog_pro.change(user.id,await request.json()))
            except ValueError:
                return response({"error":"invalid_catalog_request"},400)
            except Exception:
                logging.warning("Admin catalog pro request failed")
                return response({"error":"temporarily_unavailable"},503)
        if action in ("catalog","catalog-product","merchandising","merch-change"):
            try:
                if action=="catalog" and request.method=="GET":
                    return response(await web_catalog.catalog(user.id,request.query,get_brand))
                if action=="catalog-product" and request.method=="GET":
                    data=await web_catalog.product(user.id,request.query,get_brand)
                    return response(data) if data is not None else response({"error":"not_found"},404)
                if action=="merchandising" and request.method=="GET":
                    return response(await web_catalog.merchandising(user.id,request.query))
                if action=="merch-change" and request.method=="POST":
                    if request.content_type!="application/json" or request.content_length is None or request.content_length>4096:
                        return response({"error":"invalid_request"},400)
                    return response(await web_catalog.change(user.id,await request.json()))
                return response({"error":"method_not_allowed"},405)
            except ValueError:
                return response({"error":"invalid_catalog_request"},400)
            except Exception:
                logging.warning("Admin catalog request failed: %s",action)
                return response({"error":"temporarily_unavailable"},503)
        if action in ("delivery-history","delivery-action"):
            try:
                if action=="delivery-history" and request.method=="GET":
                    data=await web_delivery.history(user.id,request.query)
                    return response(data) if data is not None else response({"error":"not_found"},404)
                if action=="delivery-action" and request.method=="POST":
                    if request.content_type!="application/json" or request.content_length is None or request.content_length>2048:
                        return response({"error":"invalid_request"},400)
                    return response(await web_delivery.action(user.id,await request.json(),bot))
                return response({"error":"method_not_allowed"},405)
            except ValueError:
                return response({"error":"invalid_delivery_request"},400)
            except Exception:
                logging.warning("Admin delivery request failed: %s",action)
                return response({"error":"temporarily_unavailable"},503)
        if action in ("orders","order-detail","order-change"):
            try:
                if action=="orders" and request.method=="GET":
                    return response(await web_orders.listing(user.id,request.query))
                if action=="order-detail" and request.method=="GET":
                    data=await web_orders.detail(user.id,request.query.get("id"))
                    return response(data) if data is not None else response({"error":"not_found"},404)
                if action=="order-change" and request.method=="POST":
                    if request.content_type!="application/json" or request.content_length is None or request.content_length>2048:
                        return response({"error":"invalid_request"},400)
                    return response(await web_orders.change(user.id,await request.json(),bot))
                return response({"error":"method_not_allowed"},405)
            except ValueError:
                return response({"error":"invalid_order_request"},400)
            except Exception:
                logging.warning("Admin order request failed: %s",action)
                return response({"error":"temporarily_unavailable"},503)
        period=request.query.get("period","all")
        if period not in PERIODS and period != "custom":
            return response({"error":"invalid_period"},400)
        try:
            if period == "custom":
                if action not in ("data","export"):
                    return response({"error":"invalid_period"},400)
                try:
                    first=date.fromisoformat(request.query.get("from",""))
                    last=date.fromisoformat(request.query.get("to",""))
                    today=datetime.now(KYIV).date()
                    if not first<=last<=today or (last-first).days>365:
                        raise ValueError
                    start=datetime.combine(first,time.min,tzinfo=KYIV)
                    end=min(datetime.combine(last+timedelta(days=1),time.min,tzinfo=KYIV),datetime.now(KYIV))
                    title=f"{first.isoformat()} — {last.isoformat()}"
                except (ValueError,OverflowError):
                    return response({"error":"invalid_period"},400)
            else:
                start,end=get_period(period)
                title=PERIODS[period]
            if action=="access" and request.method=="GET":
                return response({"ok":True,"admin_id":str(user.id)})
            if action=="preferences" and request.method=="GET":
                return response(await preferences(user.id))
            if action=="preferences" and request.method=="POST":
                if request.headers.get("Origin")!=origin or request.content_type!="application/json" or request.content_length is None or request.content_length>1024:
                    return response({"error":"invalid_request"},400)
                body=await request.json()
                if not isinstance(body,dict) or body.get("cadence") not in CADENCES or type(body.get("enabled")) is not bool:
                    return response({"error":"invalid_preferences"},400)
                await set_preference(user.id,body["cadence"],body["enabled"])
                return response({"ok":True})
            if action=="data" and request.method=="GET":
                section=request.query.get("section","home")
                if section in ("home","finance"):
                    data=await snapshot(start,end)
                    return response(data)
                if period == "custom":
                    return response({"error":"invalid_period"},400)
                if section in ("customers","customer-insights","products"):
                    return response({"text":unescape(await customer_product_report("customers" if section=="customer-insights" else section,period))})
                if section=="marketing":
                    return response({"text":unescape(await marketing_insights_report(period))})
                return response({"error":"invalid_section"},400)
            if action=="export" and request.method=="GET":
                data=await snapshot(start,end)
                binary=await asyncio.to_thread(workbook,data,title)
                return web.Response(body=binary,content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={**headers,"Content-Disposition":f'attachment; filename="SHOESSELLER_{period}.xlsx"'})
            return response({"error":"not_found"},404)
        except Exception:
            logging.warning("Admin Mini App request failed: %s",action,exc_info=True)
            return response({"error":"temporarily_unavailable"},503)
    app.router.add_get("/admin-app",page)
    app.router.add_get("/admin-app.css",css)
    app.router.add_get("/admin-app.js",js)
    app.router.add_route("GET","/admin-api/{action}",api_handler)
    app.router.add_route("POST","/admin-api/{action}",api_handler)
