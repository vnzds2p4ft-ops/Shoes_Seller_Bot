
import os
import aiohttp
import json
import logging
from collections import Counter
from html import escape

from decimal import Decimal
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


SUPABASE_URL = os.getenv(
    "SUPABASE_URL", ""
).rstrip("/")

SUPABASE_KEY = os.getenv(
    "SUPABASE_KEY", ""
)

if SUPABASE_URL.endswith("/rest/v1"):
    SUPABASE_URL = SUPABASE_URL[:-8]


KYIV = ZoneInfo("Europe/Kyiv")


PERIODS = {
    "today": "Сьогодні",
    "yesterday": "Вчора",
    "week": "Останні 7 днів",
    "month": "Останні 30 днів",
    "year": "Останні 365 днів",
    "all": "За весь час"
}


def get_period(period):
    now = datetime.now(KYIV)

    today = now.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0
    )

    if period == "today":
        return today, now

    if period == "yesterday":
        return today - timedelta(days=1), today

    if period == "week":
        return today - timedelta(days=6), now

    if period == "month":
        return today - timedelta(days=29), now

    if period == "year":
        return today - timedelta(days=364), now

    return None, None


def parse_date(value):
    if not value:
        return None

    return datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )


def in_period(value, start, end):
    if not start:
        return True

    date = parse_date(value)

    if not date:
        return False

    return start <= date < end


async def fetch_rows(table, fields, order, *, precise=False):
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError(
            "Supabase is not configured"
        )

    url = (
        f"{SUPABASE_URL}/rest/v1/{table}"
    )

    headers = {
        "apikey": SUPABASE_KEY
    }

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    rows = []
    offset = 0
    limit = 500

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        while True:
            async with session.get(
                url,
                params={
                    "select": fields,
                    "order": order,
                    "limit": str(limit),
                    "offset": str(offset)
                }
            , allow_redirects=False) as response:

                if 300 <= response.status < 400:
                    raise RuntimeError("Unexpected Supabase redirect")
                response.raise_for_status()

                batch = await response.json(loads=lambda raw: json.loads(raw, parse_float=Decimal) if precise else json.loads(raw))
                if not isinstance(batch, list):
                    raise ValueError("Invalid Supabase rows")

                if not batch:
                    break

                rows.extend(batch)
                offset += len(batch)

    return rows


def order_amount(order):
    """Use the saved payable amount; only legacy rows fall back to price."""
    value = order.get("final_price")
    return Decimal(str(order["price"] if value is None else value))


def sales_details(orders, selected_orders, start, end):
    zero = Decimal("0")
    completed = [o for o in selected_orders if o["status"] == "completed"]
    buyer_orders = Counter(o["user_id"] for o in completed)
    models = Counter()
    names = {}
    sizes = Counter()
    for o in completed:
        key = o.get("product_key") or o.get("article") or o.get("product_name")
        if key:
            models[key] += 1
            names[key] = o.get("product_name") or o.get("article") or str(key)
        if o.get("size"):
            sizes[str(o["size"])] += 1
    previous = None
    if start is not None and end is not None:
        previous_start = start - (end - start)
        previous = sum((order_amount(o) for o in orders
                        if o["status"] == "completed"
                        and in_period(o["created_at"], previous_start, start)), zero)
    return {
        "legacy": sum(o.get("final_price") is None for o in completed),
        "paid_recorded": sum((Decimal(str(o.get("paid_amount") or 0))
                              for o in selected_orders
                              if o.get("payment_status") in ("paid", "partially_paid")), zero),
        "completed_unconfirmed": sum(o.get("payment_status") != "paid" for o in completed),
        "active_value": sum((order_amount(o) for o in selected_orders
                             if o["status"] in ("new", "accepted", "shipped")
                             and o.get("np_return_status") == "none"), zero),
        "return_count": sum(o.get("np_return_status") not in (None, "none") for o in selected_orders),
        "repeat_buyers": sum(n >= 2 for n in buyer_orders.values()),
        "models": [(names[key], count) for key, count in models.most_common(3)],
        "sizes": sizes.most_common(3),
        "previous_turnover": previous,
    }


async def get_statistics(period="all"):
    start, end = get_period(period)

    users = await fetch_rows(
        "bot_users",
        "user_id,first_seen,last_seen",
        "user_id.asc"
    )

    orders = await fetch_rows(
        "orders",
        "id,user_id,price,final_price,status,created_at,promo_discount_amount,payment_status,paid_amount,np_return_status,product_key,product_name,article,size",
        "id.asc", precise=True
    )

    selected_orders = [
        order for order in orders
        if in_period(
            order["created_at"],
            start,
            end
        )
    ]

    new_users = [
        user for user in users
        if in_period(
            user["first_seen"],
            start,
            end
        )
    ]

    active_users = [
        user for user in users
        if in_period(
            user["last_seen"],
            start,
            end
        )
    ]

    statuses = {
        "new": 0,
        "accepted": 0,
        "shipped": 0,
        "completed": 0,
        "cancelled": 0
    }

    turnover = Decimal("0")
    buyers = set()

    for order in selected_orders:
        status = order["status"]

        if status in statuses:
            statuses[status] += 1

        if status == "completed":
            turnover += order_amount(order)

            buyers.add(order["user_id"])

    completed = statuses["completed"]

    average_check = (
        turnover / completed
        if completed
        else Decimal("0")
    )

    try:
        loyalty = await get_loyalty_report(start, end)
    except Exception:
        logging.warning("Loyalty statistics unavailable")
        loyalty = None

    return {
        "promo_count": sum(1 for o in selected_orders if o["status"] == "completed" and Decimal(str(o.get("promo_discount_amount", 0))) > 0),
        "promo_total": sum((Decimal(str(o.get("promo_discount_amount", 0))) for o in selected_orders if o["status"] == "completed"), Decimal(0)),
        "loyalty": loyalty,
        "period": PERIODS.get(
            period,
            PERIODS["all"]
        ),
        "total_users": len(users),
        "new_users": len(new_users),
        "active_users": len(active_users),
        "buyers": len(buyers),
        "total_orders": len(selected_orders),
        "statuses": statuses,
        "turnover": turnover,
        "average_check": average_check,
        "sales_details": sales_details(orders, selected_orders, start, end)
    }


def money(value):
    return (
        f"{value:,.2f}"
        .replace(",", " ")
        .replace(".", ",")
    )


def sales_details_text(stats):
    d = stats["sales_details"]
    def safe_label(value):
        return escape(" ".join(str(value).split())[:65])
    lines = [
        "",
        "",
        "📈 SMART ANALYTICS",
        f"Підтверджені суми оплат: {money(d['paid_recorded'])} грн",
        f"Виконано без повної підтвердженої оплати: {d['completed_unconfirmed']}",
        f"Вартість активних замовлень без повернення: {money(d['active_value'])} грн",
        f"Замовлень з ознакою повернення: {d['return_count']}",
        f"Покупців з 2+ виконаними замовленнями за період: {d['repeat_buyers']}",
    ]
    if d["legacy"]:
        lines.append(f"Старі замовлення без final_price: {d['legacy']} (використано price).")
    if d["previous_turnover"] is not None:
        previous = d["previous_turnover"]
        delta = stats["turnover"] - previous
        lines.append(f"Попередній рівний період: {money(previous)} грн")
        lines.append(f"Зміна обороту: {'+' if delta > 0 else ''}{money(delta)} грн")
    if d["models"]:
        lines.append("🏆 Топ моделей (виконані):")
        lines.extend(f"• {safe_label(name)} — {count}" for name, count in d["models"])
    if d["sizes"]:
        lines.append("📏 Топ розмірів: " + ", ".join(f"{safe_label(size)} — {count}" for size, count in d["sizes"]))
    lines.extend([
        "",
        "Показники за датою створення замовлень; оплати — накопичені підтверджені суми, без вирахування повернень.",
        "Чистий прибуток: не розраховано (немає обліку фактичної собівартості та витрат).",
    ])
    return "\n".join(lines)


def statistics_text(stats):
    statuses = stats["statuses"]

    return (
        "📊 СТАТИСТИКА SHOESSELLER\n\n"

        f"📅 {stats['period']}\n\n"

        "👥 АУДИТОРІЯ\n\n"

        f"Користувачів всього: "
        f"{stats['total_users']}\n"

        f"Нових користувачів: "
        f"{stats['new_users']}\n"

        f"Остання активність за період: "
        f"{stats['active_users']}\n"

        f"Покупців: "
        f"{stats['buyers']}\n\n"

        "📦 ЗАМОВЛЕННЯ\n\n"

        f"Всього: {stats['total_orders']}\n"

        f"🆕 Нові: {statuses['new']}\n"

        f"🟡 Прийняті: "
        f"{statuses['accepted']}\n"

        f"📦 Відправлені: "
        f"{statuses['shipped']}\n"

        f"✅ Виконані: "
        f"{statuses['completed']}\n"

        f"❌ Скасовані: "
        f"{statuses['cancelled']}\n\n"

        "💰 ФІНАНСИ\n\n"

        f"Оборот виконаних замовлень (до повернень): "
        f"{money(stats['turnover'])} грн\n"

        f"Середній чек: "
        f"{money(stats['average_check'])} грн"
    ) + sales_details_text(stats) + loyalty_text(stats.get("loyalty")) + f"\n\n🎟 ПРОМОКОДИ\nВиконаних замовлень: {stats['promo_count']}\nЗнижки: {money(stats['promo_total'])} грн"


async def get_loyalty_report(start, end):
    accounts = await fetch_rows(
        "loyalty_accounts", "user_id,balance,reserved_balance", "user_id.asc", precise=True
    )
    transactions = await fetch_rows(
        "loyalty_visible_transactions", "id,operation_type,amount,created_at", "id.asc", precise=True
    )
    orders = await fetch_rows(
        "orders", "id,status,created_at,personal_discount_amount", "id.asc", precise=True
    )
    zero = Decimal("0")
    def amount(raw):
        value = Decimal(str(raw))
        if not value.is_finite():
            raise ValueError("Nonfinite loyalty amount")
        return value
    balance = reserved = zero
    for row in accounts:
        b, r = amount(row["balance"]), amount(row["reserved_balance"])
        if not zero <= r <= b:
            raise ValueError("Invalid account balance")
        balance += b
        reserved += r
    totals = {key: zero for key in (
        "cashback", "cashback_reversal", "redemption", "refund", "admin_credit",
        "admin_debit", "referral_inviter", "referral_invited", "referral_reversal"
    )}
    for row in transactions:
        if in_period(row["created_at"], start, end):
            totals[row["operation_type"]] += amount(row["amount"])
    discounts = sum((amount(row["personal_discount_amount"]) for row in orders
                     if row["status"] == "completed" and in_period(row["created_at"], start, end)), zero)
    spent = -totals["redemption"] - totals["refund"]
    return {"balance": balance, "reserved": reserved, "available": balance-reserved,
            "cashback": totals["cashback"], "spent": spent,
            "manual": totals["admin_credit"], "referrals": totals["referral_inviter"]+totals["referral_invited"],
            "discounts": discounts, "benefit": discounts+spent,
            "issued": totals["cashback"]+totals["admin_credit"]+totals["referral_inviter"]+totals["referral_invited"]}


def loyalty_text(report):
    if report is None:
        return "\n\n💎 БОНУСНА СИСТЕМА\n\n⚠️ Дані тимчасово недоступні."
    return (
        "\n\n💎 БОНУСНА СИСТЕМА\n\n"
        "Поточні залишки (незалежно від періоду):\n"
        f"Загальний баланс: {money(report['balance'])} грн\n"
        f"Доступно: {money(report['available'])} грн\n"
        f"Зарезервовано: {money(report['reserved'])} грн\n\n"
        "Операції за період (за датою запису):\n"
        f"Нараховано кешбеку: {money(report['cashback'])} грн\n"
        f"Використано бонусів (з урахуванням повернень): {money(report['spent'])} грн\n"
        f"Ручні нарахування: {money(report['manual'])} грн\n"
        f"Реферальні нарахування: {money(report['referrals'])} грн\n"
        f"Усього нараховано бонусів: {money(report['issued'])} грн\n\n"
        f"Персональні знижки: {money(report['discounts'])} грн\n"
        f"Орієнтовна реалізована вигода: {money(report['benefit'])} грн\n\n"
        "Знижки — за датою створення виконаних замовлень. "
        "Бонуси — за датою операції. Нарахування не є фактичними витратами. "
        "Відомі тестові записи журналу виключено; тестові замовлення можуть враховуватися."
    )
