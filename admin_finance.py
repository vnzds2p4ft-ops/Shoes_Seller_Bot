"""Private CRM financial ledger. No payment, order or loyalty mutations."""
import aiohttp
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from collections import defaultdict
from admin_stats import SUPABASE_URL, SUPABASE_KEY, KYIV, PERIODS, get_period, in_period, fetch_rows, order_amount, money

CATEGORIES = {"advertising":"Реклама","delivery":"Доставка","returns":"Витрати на повернення","fees":"Комісії","tax":"Податки","other":"Інше"}
HELP = (
    "💰 ФІНАНСИ — Smart Analytics\n\n"
    "Облік фактичних сум, не зміна оплати чи статусу замовлення.\n"
    "Запис або уточнення замовлення:\n"
    "/admin cost ID | закупівля | отримано | повернено клієнту | відшкодовано постачальником | open/closed\n"
    "closed — усі суми остаточні, лише для завершених/скасованих/повернених замовлень. Нова команда створює нову версію.\n\n"
    "Витрата:\n"
    "/admin expense РРРР-ММ-ДД | категорія | сума | примітка\n"
    "Категорії: advertising, delivery, returns, fees, tax, other.\n"
    "Не дублюй тут закупівлю або повернення грошей, вже внесені в замовлення.\n"
    "/admin expenses — останні 10 записів\n"
    "/admin voidexpense ID — анулювати помилкову витрату.\n"
    "Усі суми в грн. Невідомі суми не замінюй нулями."
)
ZERO = Decimal("0")


def amount(raw):
    try:
        value = Decimal(raw.replace(",", "."))
        if not value.is_finite() or value < 0 or value > Decimal("999999999") or value != value.quantize(Decimal("0.01")):
            raise ValueError
        return value
    except (InvalidOperation, ValueError):
        raise ValueError("Сума має бути невід’ємною, до 2 знаків після коми.")


def positive_id(raw):
    if not raw.isascii() or not raw.isdecimal() or not 0 < int(raw) <= 9223372036854775807:
        raise ValueError("Некоректний ID.")
    return int(raw)


async def api(method, table, params=None, data=None, prefer=None):
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError("Database configuration missing")
    headers = {"apikey": SUPABASE_KEY}
    if SUPABASE_KEY.count(".") == 2:
        headers["Authorization"] = "Bearer " + SUPABASE_KEY
    if prefer:
        headers["Prefer"] = prefer
    async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as session:
        async with session.request(method, f"{SUPABASE_URL}/rest/v1/{table}", params=params, json=data, allow_redirects=False) as response:
            if 300 <= response.status < 400:
                raise RuntimeError("Unexpected redirect")
            response.raise_for_status()
            if response.status == 204:
                return []
            result = await response.json()
            if not isinstance(result, list):
                raise ValueError("Unexpected database response")
            return result


def closed_order(o):
    return o["status"] in ("completed", "cancelled") or o.get("np_return_status") == "returned"


async def command(message, action, raw):
    # Caller checks private admin access; repeat check at the write boundary.
    import os
    admins = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
    if not message.from_user or message.chat.type != "private" or message.from_user.id not in admins:
        return "⛔ Доступ заборонено."
    uid = message.from_user.id
    key = f"{message.chat.id}:{message.message_id}:{action}"
    parts = [x.strip() for x in raw.split("|")]
    if action == "finance":
        return HELP
    if action == "cost":
        if len(parts) != 6 or parts[5] not in ("open", "closed"):
            raise ValueError("Формат: /admin cost ID | закупівля | отримано | повернено | відшкодовано | open/closed")
        oid = positive_id(parts[0])
        cost, received, refund, recovery = [amount(x) for x in parts[1:5]]
        if refund > received or recovery > cost:
            raise ValueError("Повернення не може перевищувати отриману суму, відшкодування — закупівлю.")
        orders = await api("GET", "orders", {"select":"id,status,np_return_status","id":f"eq.{oid}","limit":"1"})
        if not orders:
            raise ValueError("Замовлення не знайдено.")
        settled = parts[5] == "closed"
        if settled and not closed_order(orders[0]):
            raise ValueError("Активне замовлення не можна фінансово закрити.")
        rows = await api("POST", "analytics_order_finance", {"on_conflict":"request_key"}, {
            "order_id":oid,"purchase_cost":str(cost),"received":str(received),"customer_refund":str(refund),
            "supplier_recovery":str(recovery),"settled":settled,"admin_id":uid,"request_key":key
        }, "resolution=ignore-duplicates,return=representation")
        return f"✅ Фінансовий запис замовлення #{oid} збережено." if rows else "ℹ️ Цю команду вже оброблено."
    if action == "expense":
        if len(parts) != 4 or parts[1] not in CATEGORIES or not 1 <= len(parts[3]) <= 200:
            raise ValueError("Формат: /admin expense РРРР-ММ-ДД | категорія | сума | примітка")
        day = date.fromisoformat(parts[0])
        value = amount(parts[2])
        if day > datetime.now(KYIV).date() or value <= 0:
            raise ValueError("Вкажи фактичну дату та додатну суму.")
        rows = await api("POST","analytics_expenses",{"on_conflict":"request_key"},{
            "expense_date":day.isoformat(),"category":parts[1],"amount":str(value),"note":parts[3],"admin_id":uid,"request_key":key
        },"resolution=ignore-duplicates,return=representation")
        return f"✅ Витрата #{rows[0]['id']} збережена." if rows else "ℹ️ Цю команду вже оброблено."
    if action == "expenses":
        rows = await api("GET","analytics_expenses",{"select":"id,expense_date,category,amount,note,voided_at","order":"id.desc","limit":"10"})
        if not rows:
            return "Витрат ще не внесено."
        return "Останні витрати:\n" + "\n".join(f"#{r['id']} · {r['expense_date']} · {CATEGORIES.get(r['category'],r['category'])} · {money(Decimal(str(r['amount'])))} грн{' (анульовано)' if r['voided_at'] else ''} · {r['note']}" for r in rows)
    if action == "voidexpense":
        eid = positive_id(raw.strip())
        rows = await api("PATCH","analytics_expenses",{"id":f"eq.{eid}","voided_at":"is.null"},{"voided_at":datetime.now(KYIV).isoformat(),"voided_by":uid},"return=representation")
        return f"✅ Витрата #{eid} анульована." if rows else "Запис не знайдено або вже анульовано."
    raise ValueError("Невідома команда.")


async def report(period):
    start, end = get_period(period)
    orders = await fetch_rows("orders","id,status,price,final_price,created_at,np_return_status","id.asc",precise=True)
    entries = await fetch_rows("analytics_order_finance","id,order_id,purchase_cost,received,customer_refund,supplier_recovery,settled","id.asc",precise=True)
    expenses = await fetch_rows("analytics_expenses","id,expense_date,category,amount,voided_at","id.asc",precise=True)
    latest = {r["order_id"]:r for r in entries}
    selected = [o for o in orders if in_period(o["created_at"],start,end)]
    closed = [o for o in selected if closed_order(o)]
    settled = [latest[o["id"]] for o in closed if o["id"] in latest and latest[o["id"]]["settled"]]
    def total(key):
        return sum((Decimal(str(r[key])) for r in settled),ZERO)
    received, refund, cost, recovery = (total(k) for k in ("received","customer_refund","purchase_cost","supplier_recovery"))
    net_receipts = received-refund
    gross = net_receipts-cost+recovery
    by_category = defaultdict(lambda:ZERO)
    for r in expenses:
        day = date.fromisoformat(r["expense_date"])
        if r["voided_at"] or (start is not None and not (start.date() <= day <= end.date() and (day != end.date() or end.time() != datetime.min.time()))):
            continue
        by_category[r["category"]] += Decimal(str(r["amount"]))
    spent = sum(by_category.values(),ZERO)
    active = [o for o in selected if not closed_order(o) and o["status"] in ("new","accepted","shipped") and o.get("np_return_status")=="none"]
    known = [o for o in active if o["id"] in latest and not latest[o["id"]]["settled"]]
    forecast = sum((order_amount(o)-Decimal(str(latest[o["id"]]["purchase_cost"])) for o in known),ZERO)
    lines = [
        "💰 SMART ANALYTICS — ФІНАНСИ",
        PERIODS.get(period,PERIODS["all"]),
        "",
        f"Фінансово закриті: {len(settled)} з {len(closed)}",
        f"Отримано: {money(received)} грн",
        f"Повернено клієнтам: {money(refund)} грн",
        f"Закупівля: {money(cost)} грн",
        f"Відшкодування постачальників: {money(recovery)} грн",
        f"Валовий результат: {money(gross)} грн",
        f"Внесені операційні витрати: {money(spent)} грн",
    ]
    lines.extend(f"• {CATEGORIES[k]}: {money(v)} грн" for k,v in sorted(by_category.items()))
    if len(settled) == len(closed):
        lines.append(f"Результат за внесеними даними: {money(gross-spent)} грн")
    else:
        lines.append(f"Частковий результат: {money(gross-spent)} грн; бракує {len(closed)-len(settled)} фінансових записів.")
    if settled and net_receipts > 0:
        lines.append(f"Валова рентабельність від чистих надходжень: {gross/net_receipts*100:.1f}%")
    if known:
        lines.append(f"Очікувана маржа до витрат: {money(forecast)} грн ({len(known)} з {len(active)} активних).")
    else:
        lines.append(f"Очікувана маржа: немає даних ({len(active)} активних).")
    lines.extend(["", "Замовлення — за датою створення, витрати — за датою витрати. Це управлінський результат, не касовий звіт і не гарантований чистий прибуток: невнесені витрати та зобов’язання не враховані. Бонуси, використані в ціні, не віднімаються вдруге.", "Команди: /admin finance"])
    return "\n".join(lines)
