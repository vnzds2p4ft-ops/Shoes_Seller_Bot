"""Smart Marketing 1.2.1 controls."""
import os
import logging
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery
from admin_smart_store import authorized, kb, integer, clean, date
from smart_marketing import db, all_rows, settings, admins, eligible_ids, now, iso, dt, SCENARIOS, TARGETS, SEGMENTS

router=Router()
LABELS={'abandoned_cart':'🛒 Покинуті кошики','inactive_14':'👥 Неактивні 14 днів','inactive_30':'👥 Неактивні 30 днів','inactive_60':'👥 Неактивні 60 днів','bonus_reminder':'💎 Нагадування про бонуси','personal_offer':'🎯 Персональні пропозиції','new_arrivals':'🔥 Автоматичні новинки'}
COMMANDS=('smsettings','smscenario','smcampaign','smschedule','smtest','smcampaignedit')
HELP='''📣 SMART MARKETING
Команди тільки в особистому чаті адміністратора. Розділювач |.
/smtest add — додати себе до тестових отримувачів
/smtest remove — прибрати себе
/smsettings інтервал_год | макс_за_7_днів | початок_тиші | кінець_тиші
/smscenario ключ | затримка_год | повтор_год | мін_бонус | текст | кнопка | ціль
/smcampaign назва | текст | кнопка | ціль | сегмент
/smcampaignedit ID | назва | текст | кнопка | ціль | сегмент
/smschedule ID | ДД.ММ.РРРР ГГ:ХХ | ДД.ММ.РРРР ГГ:ХХ (кінець)
Цілі: home, cart, club, catalog, new.
Сегменти: all, new (7 днів без покупок), buyers (1+), regular (2+), inactive (30 днів), vip (5+ завершених).
Ключі сценаріїв: abandoned_cart, inactive_14, inactive_30, inactive_60, bonus_reminder, personal_offer, new_arrivals.
Час Києва. Усі нові кампанії — чернетки. Режим аудиторії обирається в налаштуваннях. Згода на рекламу обов’язкова.'''

async def home(message):
    st=await settings()
    if not st:raise RuntimeError('missing settings')
    allowed=await eligible_ids()
    rows=await db('smart_marketing_scenarios',{'order':'scenario_key.asc'})
    text=('📣 SMART MARKETING\n\n'+('🟢 Автоматизація увімкнена' if st['enabled'] else '⚪ Автоматизація вимкнена')+
          '\nАудиторія: '+('підписані покупці' if st['delivery_mode']=='subscribed' else 'тестові адміністратори: '+str(len(allowed)))+'\nWorker Render: '+('увімкнено' if os.getenv('SMART_MARKETING_ENABLED','0')=='1' else 'вимкнено')+
          '\nАктивні сценарії: '+str(sum(bool(r['enabled']) for r in rows))+'/7')
    await message.answer(text,reply_markup=kb(('⚙️ Сценарії','sm:scenarios'),('📅 Кампанії','sm:campaigns'),('📊 Аналітика','sm:stats'),('⚙️ Налаштування','sm:settings'),('🧪 Тестові отримувачі','sm:test'),('📖 Усі команди','sm:help'),('⬅️ Адмін-панель','ap:home')))

def back():return kb(('⬅️ Smart Marketing','sm:home'))

async def scenario_card(message,key):
    rows=await db('smart_marketing_scenarios',{'scenario_key':'eq.'+key})
    if not rows:raise ValueError('Сценарій не знайдено.')
    r=rows[0]
    text=f"{LABELS[key]}\nСтан: {'увімкнено' if r['enabled'] else 'вимкнено'}\nЗатримка: {r['delay_hours']} год\nПовтор: {r['cooldown_hours']} год\nМін. бонуси: {r['min_bonus']} ₴\nЦіль: {r['target']}\n\n{r['message_text']}\nКнопка: {r['button_text']}"
    await message.answer(text,reply_markup=kb((('⚪ Вимкнути' if r['enabled'] else '🟢 Увімкнути'),'sm:scenario:'+key+':'+('off' if r['enabled'] else 'on')),('📖 Редагування','sm:help'),('⬅️ Сценарії','sm:scenarios')))

async def campaign_card(message,ident):
    rows=await db('smart_marketing_campaigns',{'id':f'eq.{ident}'})
    if not rows:raise ValueError('Кампанію не знайдено.')
    r=rows[0]
    buttons=[]
    if r['status']=='paused' and r['expires_at'] and dt(r['expires_at'])>now():buttons.append(('▶️ Відновити','sm:campaign:'+str(ident)+':resume'))
    if r['status']=='scheduled':buttons.append(('⏸ Призупинити','sm:campaign:'+str(ident)+':pause'))
    if r['status'] in ('scheduled','paused','draft'):buttons.append(('❌ Скасувати','sm:campaign:'+str(ident)+':cancel'))
    buttons.extend([('📖 Планування/редагування','sm:help'),('⬅️ Кампанії','sm:campaigns')])
    await message.answer(f"#{ident} {r['title']}\nСтан: {r['status']}\nСегмент: {r['segment']}\nПочаток: {r['scheduled_at'] or '—'}\nКінець: {r['expires_at'] or '—'}\n\n{r['message_text']}\nКнопка: {r['button_text']}",reply_markup=kb(*buttons))

async def analytics(message):
    cutoff=iso(now()-timedelta(days=30))
    deliveries=await all_rows('smart_marketing_deliveries',{'created_at':'gte.'+cutoff,'select':'id,status,scenario_key,campaign_id','order':'id.asc'},10000)
    opens=await all_rows('smart_marketing_opens',{'opened_at':'gte.'+cutoff,'select':'delivery_id','order':'delivery_id.asc'},10000)
    attributed=await all_rows('smart_marketing_order_attribution',{'attributed_at':'gte.'+cutoff,'select':'order_id,delivery_id','order':'order_id.asc'},10000)
    counts=Counter(r['status'] for r in deliveries); ids={r['id'] for r in deliveries}; opened={r['delivery_id'] for r in opens}&ids
    orders=[r for r in attributed if r['delivery_id'] in ids]
    # Orders are attributed, not proven incremental revenue. No customer identifiers in stats.
    text=f"📊 За 30 днів\nНадіслано: {counts['sent']}\nУ черзі: {counts['pending']}\nПомилки: {counts['failed']}\nНевідомий результат: {counts['unknown']}\nСкасовано: {counts['cancelled']}\nПідтверджені переходи: {len(opened)}\nПов’язані замовлення: {len(orders)}\nКонверсія переходів: {len(opened)/counts['sent']*100:.1f}%" if counts['sent'] else f"📊 За 30 днів\nНадіслано: 0\nУ черзі: {counts['pending']}\nПомилки: {counts['failed']}\nНевідомий результат: {counts['unknown']}\nСкасовано: {counts['cancelled']}\nПідтверджені переходи: {len(opened)}\nПов’язані замовлення: {len(orders)}"
    for key in SCENARIOS:
        subset=[r for r in deliveries if r['scenario_key']==key]; si={r['id'] for r in subset}
        text+=f"\n{LABELS[key]}: {sum(r['status']=='sent' for r in subset)} / {len(si&opened)} / {sum(o['delivery_id'] in si for o in orders)}"
    for cid in sorted({r['campaign_id'] for r in deliveries if r['campaign_id'] is not None},reverse=True)[:10]:
        subset=[r for r in deliveries if r['campaign_id']==cid]; si={r['id'] for r in subset}
        text+=f"\nКампанія #{cid}: {sum(r['status']=='sent' for r in subset)} / {len(si&opened)} / {sum(o['delivery_id'] in si for o in orders)}"
    text+='\nНадіслано / переходи / пов’язані замовлення. Не є доказом причинного впливу розсилки.'
    await message.answer(text,reply_markup=back())

@router.callback_query(F.data.startswith('sm:'))
async def callback(c:CallbackQuery):
    if not authorized(c):return await c.answer('⛔ Доступ заборонено.',show_alert=True)
    await c.answer(); m=c.message; parts=c.data.split(':'); action=parts[1]
    try:
        if action=='home':await home(m)
        elif action=='help':await m.answer(HELP,reply_markup=back())
        elif action=='scenarios':
            rows=await db('smart_marketing_scenarios',{'order':'scenario_key.asc'})
            await m.answer('Сценарії',reply_markup=kb(*[(('🟢 ' if r['enabled'] else '⚪ ')+LABELS[r['scenario_key']],'sm:scenario:'+r['scenario_key']) for r in rows],('⬅️ Smart Marketing','sm:home')))
        elif action=='scenario' and len(parts) in (3,4) and parts[2] in SCENARIOS:
            key=parts[2]
            if len(parts)==4:
                if parts[3] not in ('on','off'):raise ValueError('Невідома дія.')
                val=parts[3]=='on'
                await db('smart_marketing_scenarios',{'scenario_key':'eq.'+key,'enabled':'eq.'+str(not val).lower()},'PATCH',{'enabled':val,'enabled_at':iso(now()) if val else None,'updated_at':iso(now())})
                if not val:await db('smart_marketing_deliveries',{'scenario_key':'eq.'+key,'status':'eq.pending'},'PATCH',{'status':'cancelled','last_error':'scenario disabled'})
            await scenario_card(m,key)
        elif action=='settings':
            st=await settings()
            mode='Підписані покупці' if st['delivery_mode']=='subscribed' else 'Тестові адміністратори'
            await m.answer(f"Режим: {mode}\nІнтервал: {st['min_gap_hours']} год\nМакс. за 7 днів: {st['max_per_7_days']}\nТиша: {st['quiet_start_hour']:02d}:00–{st['quiet_end_hour']:02d}:00 (Київ)",reply_markup=kb((('⚪ Вимкнути' if st['enabled'] else '🟢 Увімкнути'),'sm:global:'+('off' if st['enabled'] else 'on')),('👥 Аудиторія: підписані','sm:mode:subscribed'),('🧪 Аудиторія: тест','sm:mode:admin_only'),('📖 Редагування','sm:help'),('⬅️ Smart Marketing','sm:home')))
        elif action=='mode' and len(parts)==3 and parts[2] in ('subscribed','admin_only'):
            st=await settings()
            if st['enabled']:raise ValueError('Спочатку вимкни автоматизацію.')
            await db('smart_marketing_settings',{'id':'eq.1','enabled':'eq.false'},'PATCH',{'delivery_mode':parts[2],'updated_at':iso(now())})
            await home(m)
        elif action=='global' and len(parts)==3 and parts[2] in ('on','off'):
            st=await settings()
            if parts[2]=='on' and st['delivery_mode']=='admin_only' and not await eligible_ids():raise ValueError('Спочатку додай тестового адміністратора.')
            await db('smart_marketing_settings',{'id':'eq.1','delivery_mode':'eq.'+st['delivery_mode']},'PATCH',{'enabled':parts[2]=='on','updated_at':iso(now())});await home(m)
        elif action=='test':await m.answer('Тестові адміністратори: '+str(len(await eligible_ids()))+'\nПотрібна активна підписка на рекламні повідомлення.',reply_markup=kb(('➕ Додати себе','sm:testadd'),('➖ Прибрати себе','sm:testremove'),('⬅️ Smart Marketing','sm:home')))
        elif action in ('testadd','testremove'):
            await test_user(c.from_user.id,action=='testadd');await m.answer('✅ Збережено.',reply_markup=back())
        elif action=='campaigns':
            rows=await db('smart_marketing_campaigns',{'order':'id.desc','limit':'20'});await m.answer('Останні 20 кампаній' if rows else 'Поки немає кампаній.',reply_markup=kb(*[(f"#{r['id']} {r['title'][:35]} · {r['status']}",'sm:campaign:'+str(r['id'])) for r in rows],('➕ Створити (команда)','sm:help'),('⬅️ Smart Marketing','sm:home')))
        elif action=='campaign' and len(parts) in (3,4):
            ident=integer(parts[2]);
            if len(parts)==4:
                mode=parts[3]
                if mode not in ('pause','cancel','resume'):raise ValueError('Невідома дія.')
                filt={'id':f'eq.{ident}','status':{'pause':'eq.scheduled','resume':'eq.paused','cancel':'in.(draft,paused,scheduled)'}[mode]}
                if mode=='resume':filt['expires_at']='gt.'+iso(now())
                await db('smart_marketing_campaigns',filt,'PATCH',{'status':{'pause':'paused','resume':'scheduled','cancel':'cancelled'}[mode],'updated_at':iso(now())})
                if mode=='cancel':await db('smart_marketing_deliveries',{'campaign_id':f'eq.{ident}','status':'eq.pending'},'PATCH',{'status':'cancelled','last_error':'campaign stopped'})
            await campaign_card(m,ident)
        elif action=='stats':await analytics(m)
        else:raise ValueError('Невідома дія.')
    except ValueError as e:await m.answer('⚠️ '+str(e)[:200],reply_markup=back())
    except Exception:logging.warning('Smart Marketing CRM callback failed');await m.answer('⚠️ Не вдалося виконати дію.',reply_markup=back())

async def test_user(uid,add):
    if uid not in admins():raise PermissionError()
    if add:await db('smart_marketing_test_users',{'on_conflict':'user_id'},'POST',{'user_id':uid,'added_by':uid},True)
    else:
        await db('smart_marketing_test_users',{'user_id':f'eq.{uid}'},'DELETE')
        await db('smart_marketing_activity',{'user_id':f'eq.{uid}'},'DELETE')
        await db('smart_marketing_deliveries',{'user_id':f'eq.{uid}','status':'eq.pending'},'PATCH',{'status':'cancelled','last_error':'removed from pilot'})

def campaign_values(parts):
    title,text,button,target,segment=parts
    if target not in TARGETS or segment not in SEGMENTS:raise ValueError('Некоректна ціль або сегмент.')
    return {'title':clean(title,120),'message_text':clean(text,3000),'button_text':clean(button,64),'target':target,'segment':segment,'updated_at':iso(now())}

async def command(m:Message):
    if not authorized(m):return await m.answer('⛔ Доступ заборонено.')
    raw=(m.text or '').split(maxsplit=1); cmd=raw[0].split('@',1)[0].lstrip('/'); p=[x.strip() for x in raw[1].split('|')] if len(raw)>1 else []
    try:
        if cmd=='smtest' and len(p)==1 and p[0] in ('add','remove'):
            await test_user(m.from_user.id,p[0]=='add')
        elif cmd=='smsettings' and len(p)==4:
            gap,cap,a,b=[integer(v,lo,hi) for v,(lo,hi) in zip(p,[(24,720),(1,7),(0,23),(0,23)])]
            if a==b:raise ValueError('Початок і кінець тиші не можуть збігатися.')
            await db('smart_marketing_settings',{'id':'eq.1'},'PATCH',{'min_gap_hours':gap,'max_per_7_days':cap,'quiet_start_hour':a,'quiet_end_hour':b,'updated_at':iso(now())})
        elif cmd=='smscenario' and len(p)==7:
            key,delay,cooldown,bonus,text,button,target=p
            if key not in SCENARIOS or target not in TARGETS:raise ValueError('Некоректний сценарій або ціль.')
            n=Decimal(bonus.replace(',','.'))
            if not n.is_finite() or not 0<=n<=9999999999.99 or n!=n.quantize(Decimal('.01')):raise ValueError('Некоректна сума.')
            # Edit only disabled scenario, avoid old payloads being delivered under new settings.
            r=await db('smart_marketing_scenarios',{'scenario_key':'eq.'+key,'enabled':'eq.false'},'PATCH',{'delay_hours':integer(delay,1,8760),'cooldown_hours':integer(cooldown,24,8760),'min_bonus':str(n),'message_text':clean(text,3000),'button_text':clean(button,64),'target':target,'updated_at':iso(now())})
            if not r:raise ValueError('Спочатку вимкни сценарій.')
            await scenario_card(m,key);return
        elif cmd=='smcampaign' and len(p)==5:
            r=await db('smart_marketing_campaigns',method='POST',body={**campaign_values(p),'created_by':m.from_user.id});await campaign_card(m,r[0]['id']);return
        elif cmd=='smcampaignedit' and len(p)==6:
            ident=integer(p[0]);r=await db('smart_marketing_campaigns',{'id':f'eq.{ident}','status':'eq.draft'},'PATCH',campaign_values(p[1:]));
            if not r:raise ValueError('Редагувати можна лише чернетку.')
            await campaign_card(m,ident);return
        elif cmd=='smschedule' and len(p)==3:
            ident=integer(p[0]);a,b=date(p[1]),date(p[2])
            if not a or not b or dt(a)<now()-timedelta(minutes=1) or not dt(a)<dt(b)<=dt(a)+timedelta(days=30):raise ValueError('Потрібен майбутній початок і кінець у межах 30 днів.')
            # Resume a paused campaign through its card, without changing recipient keys.
            r=await db('smart_marketing_campaigns',{'id':f'eq.{ident}','status':'eq.draft'},'PATCH',{'status':'scheduled','scheduled_at':a,'expires_at':b,'updated_at':iso(now())})
            if not r:raise ValueError('Планувати можна лише чернетку.')
            await campaign_card(m,ident);return
        else:await m.answer(HELP,reply_markup=back());return
        await m.answer('✅ Збережено.',reply_markup=back())
    except (ValueError,ArithmeticError) as e:await m.answer('⚠️ Перевір параметри. '+str(e)[:160],reply_markup=back())
    except Exception:logging.warning('Smart Marketing CRM command failed');await m.answer('⚠️ Не вдалося виконати дію.',reply_markup=back())
