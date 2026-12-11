"""Smart Reports: admin-only aggregates, XLSX and opt-in scheduled Telegram reports."""
import asyncio
import logging
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, date, time, timedelta
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZipFile, ZIP_DEFLATED

from aiogram.types import BufferedInputFile
from admin_stats import KYIV, PERIODS, fetch_rows, get_period, in_period, parse_date, order_amount, money
from admin_finance import api

CADENCES = {"daily":"Щодня","weekly":"Щотижня","monthly":"Щомісяця"}
ZERO = Decimal("0")


def admins():
    return {int(x.strip()) for x in os.getenv("ADMIN_IDS","").split(",") if x.strip().isdigit() and int(x.strip())>0}


def dec(value):
    return Decimal(str(value if value is not None else 0))


def clean(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", str(value or ""))[:32767]


def midnight(day):
    return datetime.combine(day,time.min,tzinfo=KYIV)


def due_periods(now):
    if now.hour<9:
        return []
    today = now.date()
    periods = [("daily",today-timedelta(days=1),today)]
    if today.weekday()==0:
        periods.append(("weekly",today-timedelta(days=7),today))
    if today.day==1:
        periods.append(("monthly",(today-timedelta(days=1)).replace(day=1),today))
    return periods


async def snapshot(start,end):
    orders, finance, expenses, deliveries, opens, attribution = await asyncio.gather(
        fetch_rows("orders","id,status,price,final_price,created_at,product_key,product_name,article,size,np_return_status,payment_status,paid_amount,promo_discount_amount","id.asc",precise=True),
        fetch_rows("analytics_order_finance","id,order_id,purchase_cost,received,customer_refund,supplier_recovery,settled","id.asc",precise=True),
        fetch_rows("analytics_expenses","id,expense_date,category,amount,voided_at","id.asc",precise=True),
        fetch_rows("smart_marketing_deliveries","id,status,scenario_key,campaign_id,sent_at","id.asc"),
        fetch_rows("smart_marketing_opens","delivery_id,opened_at","delivery_id.asc"),
        fetch_rows("smart_marketing_order_attribution","order_id,delivery_id","order_id.asc"))
    selected = [o for o in orders if o.get("created_at") and in_period(o["created_at"],start,end)]
    closed = [o for o in selected if o["status"] in ("completed","cancelled") or o.get("np_return_status")=="returned"]
    completed = [o for o in selected if o["status"]=="completed" and o.get("np_return_status")=="none"]
    latest = {r["order_id"]:r for r in finance}
    settled = [latest[o["id"]] for o in closed if o["id"] in latest and latest[o["id"]]["settled"]]
    def sum_field(rows,key):
        return sum((dec(r.get(key)) for r in rows),ZERO)
    def within_day(value):
        d=date.fromisoformat(value)
        return start is None or start.date()<=d<=end.date() and (d!=end.date() or end.time()!=time.min)
    costs = [r for r in expenses if not r.get("voided_at") and within_day(r["expense_date"])]
    received = sum_field(settled,"received")
    refunds = sum_field(settled,"customer_refund")
    purchase = sum_field(settled,"purchase_cost")
    recoveries = sum_field(settled,"supplier_recovery")
    spent = sum_field(costs,"amount")
    turnover = sum((order_amount(o) for o in completed),ZERO)
    gross = received-refunds-purchase+recoveries
    sent = {d["id"]:d for d in deliveries if d["status"]=="sent" and d.get("sent_at") and in_period(d["sent_at"],start,end)}
    opened = {r["delivery_id"] for r in opens if r["delivery_id"] in sent and r.get("opened_at") and parse_date(r["opened_at"])>=parse_date(sent[r["delivery_id"]]["sent_at"])}
    linked = {r["order_id"] for r in attribution if r["delivery_id"] in sent}
    linked_completed = [o for o in orders if o["id"] in linked and o["status"]=="completed" and o.get("np_return_status")=="none"]
    statuses=Counter(o["status"] for o in selected)
    models=defaultdict(lambda:[0,ZERO])
    days=defaultdict(lambda:[0,0,ZERO,ZERO,ZERO,0,0])
    expense_groups=defaultdict(lambda:ZERO)
    for o in selected:
        day=parse_date(o["created_at"]).astimezone(KYIV).date().isoformat()
        days[day][0]+=1
    for o in completed:
        key=(o.get("product_key") or o.get("article") or o.get("product_name") or "—")
        models[key][0]+=1
        models[key][1]+=order_amount(o)
        day=parse_date(o["created_at"]).astimezone(KYIV).date().isoformat()
        days[day][1]+=1
        days[day][2]+=order_amount(o)
    names={o.get("product_key") or o.get("article") or o.get("product_name") or "—":o.get("product_name") or o.get("article") or "—" for o in completed}
    for r in costs:
        expense_groups[r["category"]]+=dec(r["amount"])
        days[r["expense_date"]][3]+=dec(r["amount"])
        days[r["expense_date"]][4]-=dec(r["amount"])
    for o in closed:
        day=parse_date(o["created_at"]).astimezone(KYIV).date().isoformat()
        days[day][6]+=1
        row=latest.get(o["id"])
        if row and row["settled"]:
            days[day][5]+=1
            days[day][4]+=dec(row["received"])-dec(row["customer_refund"])-dec(row["purchase_cost"])+dec(row["supplier_recovery"])
    return {
        "orders":len(selected),"completed":len(completed),"cancelled":statuses["cancelled"],
        "active":sum(statuses[k] for k in ("new","accepted","shipped")),
        "returned":sum(o.get("np_return_status") not in (None,"none") for o in selected),
        "turnover":turnover,"average":turnover/len(completed) if completed else ZERO,
        "closed":len(closed),"settled":len(settled),"received":received,"refunds":refunds,
        "purchase":purchase,"recoveries":recoveries,"gross":gross,"expenses":spent,"result":gross-spent,
        "sent":len(sent),"opened":len(opened),"linked":len(linked),"linked_completed":len(linked_completed),
        "linked_revenue":sum((order_amount(o) for o in linked_completed),ZERO),
        "days":[[d,*values] for d,values in sorted(days.items())],
        "models":[[names[k],*v] for k,v in sorted(models.items(),key=lambda x:(-x[1][0],str(x[0])))],
        "expense_groups":[[k,v] for k,v in sorted(expense_groups.items())]
    }


def report_text(title,s):
    return "\n".join([
        "📊 SHOESSELLER — "+title,
        "",
        f"Замовлення: {s['orders']}",
        f"Виконані без ознак повернення: {s['completed']}",
        f"Активні: {s['active']} · Скасовані: {s['cancelled']}",
        f"З ознакою повернення: {s['returned']}",
        f"Оборот: {money(s['turnover'])} грн",
        f"Середній чек: {money(s['average'])} грн",
        "",
        f"Фінансово закриті: {s['settled']}/{s['closed']}",
        f"Результат за внесеними даними: {money(s['result'])} грн",
        f"Внесені витрати: {money(s['expenses'])} грн",
        "",
        f"Smart Marketing: {s['sent']} надсилань / {s['opened']} переходів / {s['linked_completed']} пов’язаних виконаних",
        "",
        "Замовлення — за датою створення, витрати — за датою витрати. Результат частковий, не гарантує чистого прибутку. Маркетинг — когорта відправок, не доказ додаткових продажів. Тестові записи можуть враховуватися."
    ])


def column(index):
    result=""
    while index:
        index,r=divmod(index-1,26)
        result=chr(65+r)+result
    return result


def workbook(s,title):
    summary=[
        ["Показник","Значення"],["Період",title],
        ["Замовлення",s["orders"]],["Виконані без ознак повернення",s["completed"]],
        ["Активні",s["active"]],["Скасовані",s["cancelled"]],["З ознакою повернення",s["returned"]],
        ["Оборот, грн",s["turnover"]],["Середній чек, грн",s["average"].quantize(Decimal(".01"))],
        ["Фінансово закриті",s["settled"]],["Усього закритих",s["closed"]],
        ["Отримано, грн",s["received"]],["Повернено клієнтам, грн",s["refunds"]],
        ["Закупівля, грн",s["purchase"]],["Відшкодування, грн",s["recoveries"]],
        ["Валовий результат, грн",s["gross"]],["Внесені витрати, грн",s["expenses"]],
        ["Результат за внесеними даними, грн",s["result"]],
        ["Примітка","Частковий управлінський результат; невнесені витрати та зобов'язання не враховано."],
        ["Примітка","Тестові записи можуть враховуватись. Дати створення замовлень, витрати за датою витрати."]
    ]
    sheets=[
        ("Зведення",summary),
        ("За днями",[["Дата","Замовлення","Виконані без повернення","Оборот, грн","Витрати, грн","Внесений результат, грн","Фінансово закриті","Усього закритих"],*s["days"]]),
        ("Моделі",[["Модель","Виконані без повернення","Оборот, грн"],*s["models"]]),
        ("Витрати",[["Категорія","Сума, грн"],*s["expense_groups"]]),
        ("Маркетинг",[["Показник","Значення"],["Надіслано",s["sent"]],["Переходи",s["opened"]],["Пов'язані замовлення",s["linked"]],["Виконані без повернення",s["linked_completed"]],["Пов'язаний оборот, грн",s["linked_revenue"]],["Примітка","Когорта відправок; атрибуція не доводить приріст продажів."]])
    ]
    main="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg="http://schemas.openxmlformats.org/package/2006/relationships"
    ct="http://schemas.openxmlformats.org/package/2006/content-types"
    head='<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    buf=BytesIO()
    with ZipFile(buf,"w",ZIP_DEFLATED) as z:
        types=[f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1,len(sheets)+1)]
        z.writestr("[Content_Types].xml",head+f'<Types xmlns="{ct}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>{"".join(types)}</Types>')
        z.writestr("_rels/.rels",head+f'<Relationships xmlns="{pkg}"><Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml",head+f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'+''.join(f'<sheet name={quoteattr(name)} sheetId="{i}" r:id="rId{i}"/>' for i,(name,_) in enumerate(sheets,1))+'</sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",head+f'<Relationships xmlns="{pkg}">'+''.join(f'<Relationship Id="rId{i}" Type="{rel}/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1,len(sheets)+1))+'</Relationships>')
        for idx,(name,rows) in enumerate(sheets,1):
            data=[]
            for ri,row in enumerate(rows,1):
                cells=[]
                for ci,val in enumerate(row,1):
                    address=f"{column(ci)}{ri}"
                    if isinstance(val,(int,Decimal)) and not isinstance(val,bool):
                        cells.append(f'<c r="{address}"><v>{val}</v></c>')
                    else:
                        cells.append(f'<c r="{address}" t="inlineStr"><is><t xml:space="preserve">{escape(clean(val))}</t></is></c>')
                data.append(f'<row r="{ri}">{"".join(cells)}</row>')
            z.writestr(f"xl/worksheets/sheet{idx}.xml",head+f'<worksheet xmlns="{main}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols><col min="1" max="1" width="45" customWidth="1"/><col min="2" max="8" width="25" customWidth="1"/></cols><sheetData>{"".join(data)}</sheetData></worksheet>')
    return buf.getvalue()


async def export(message,uid,period):
    if uid not in admins() or message.chat.type!="private" or message.chat.id!=uid or period not in PERIODS:
        return
    start,end=get_period(period)
    data=await snapshot(start,end)
    file=await asyncio.to_thread(workbook,data,PERIODS[period])
    await message.answer_document(BufferedInputFile(file,filename=f"SHOESSELLER_{period}_{datetime.now(KYIV).date()}.xlsx"),caption="📊 Звіт SHOESSELLER")


async def preferences(uid):
    if uid not in admins():
        raise PermissionError
    rows=await api("GET","analytics_report_preferences",{"select":"cadence,enabled","admin_id":f"eq.{uid}"})
    return {r["cadence"]:r["enabled"] for r in rows}


async def set_preference(uid,cadence,enabled):
    if uid not in admins() or cadence not in CADENCES:
        raise PermissionError
    await api("POST","analytics_report_preferences",{"on_conflict":"admin_id,cadence"},{"admin_id":uid,"cadence":cadence,"enabled":enabled,"updated_at":datetime.now(KYIV).isoformat()},"resolution=merge-duplicates,return=representation")


async def cycle(bot):
    now=datetime.now(KYIV)
    due=due_periods(now)
    if not due:
        return
    prefs=await api("GET","analytics_report_preferences",{"select":"admin_id,cadence","enabled":"eq.true"})
    allowed=admins()
    for cadence,first,last in due:
        users={r["admin_id"] for r in prefs if r["cadence"]==cadence and r["admin_id"] in allowed}
        if not users:
            continue
        existing=await api("GET","analytics_report_runs",{"select":"admin_id","cadence":f"eq.{cadence}","period_end":f"eq.{last.isoformat()}"})
        users-={r["admin_id"] for r in existing}
        if not users:
            continue
        data=await snapshot(midnight(first),midnight(last))
        title=f"{CADENCES[cadence]} · {first.isoformat()} — {(last-timedelta(days=1)).isoformat()}"
        for uid in users:
            if uid not in admins() or not (await preferences(uid)).get(cadence):
                continue
            key={"admin_id":uid,"cadence":cadence,"period_end":last.isoformat()}
            rows=await api("POST","analytics_report_runs",{"on_conflict":"admin_id,cadence,period_end"},key,"resolution=ignore-duplicates,return=representation")
            if not rows:
                continue
            status="unknown"
            try:
                await bot.send_message(uid,report_text(title,data),parse_mode=None,request_timeout=20)
                status="sent"
            except Exception:
                logging.warning("Smart Reports delivery uncertain",exc_info=True)
            await api("PATCH","analytics_report_runs",{k:f"eq.{v}" for k,v in key.items()},{"status":status,"finished_at":datetime.now(KYIV).isoformat()},"return=representation")


async def worker(bot):
    logging.info("Smart Reports worker started")
    while True:
        try:
            await cycle(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.exception("Smart Reports cycle failed")
        await asyncio.sleep(300)
