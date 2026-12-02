
import os
import aiohttp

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


async def fetch_rows(table, fields, order):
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
            ) as response:

                response.raise_for_status()

                batch = await response.json()

                if not batch:
                    break

                rows.extend(batch)
                offset += len(batch)

    return rows


async def get_statistics(period="all"):
    start, end = get_period(period)

    users = await fetch_rows(
        "bot_users",
        "user_id,first_seen,last_seen",
        "user_id.asc"
    )

    orders = await fetch_rows(
        "orders",
        "id,user_id,price,status,created_at",
        "id.asc"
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
            turnover += Decimal(
                str(order["price"])
            )

            buyers.add(order["user_id"])

    completed = statuses["completed"]

    average_check = (
        turnover / completed
        if completed
        else Decimal("0")
    )

    return {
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
        "average_check": average_check
    }


def money(value):
    return (
        f"{value:,.2f}"
        .replace(",", " ")
        .replace(".", ",")
    )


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

        f"Оборот виконаних замовлень: "
        f"{money(stats['turnover'])} грн\n"

        f"Середній чек: "
        f"{money(stats['average_check'])} грн"
    )
