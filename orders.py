
import os
import aiohttp

SUPABASE_URL = os.getenv(
    "SUPABASE_URL", ""
).rstrip("/")

SUPABASE_KEY = os.getenv(
    "SUPABASE_KEY", ""
)

if SUPABASE_URL.endswith("/rest/v1"):
    SUPABASE_URL = SUPABASE_URL[:-8]


ORDER_STATUSES = {
    "new": "🆕 Нове",
    "accepted": "🟡 Прийнято",
    "shipped": "📦 Відправлено",
    "completed": "✅ Виконано",
    "cancelled": "❌ Скасовано"
}

STATUS_TRANSITIONS = {
    "new": {"accepted", "cancelled"},
    "accepted": {"shipped", "cancelled"},
    "shipped": {"completed"},
    "completed": set(),
    "cancelled": set()
}


def get_config():
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError(
            "Supabase is not configured"
        )

    url = f"{SUPABASE_URL}/rest/v1/orders"

    headers = {
        "apikey": SUPABASE_KEY,
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }

    return url, headers


async def create_order(order):
    url, headers = get_config()

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        async with session.post(
            url,
            json=order,
            params={"select": "id"}
        ) as response:

            response.raise_for_status()

            result = await response.json()

            if not result:
                raise RuntimeError(
                    "Order was not returned"
                )

            return result[0]["id"]


async def get_order(order_id):
    url, headers = get_config()

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        async with session.get(
            url,
            params={
                "id": f"eq.{int(order_id)}",
                "select": "*",
                "limit": "1"
            }
        ) as response:

            response.raise_for_status()

            result = await response.json()

            return result[0] if result else None


async def update_order_status(
    order_id,
    status
):
    if status not in ORDER_STATUSES:
        raise ValueError(
            "Invalid order status"
        )

    order = await get_order(order_id)

    if not order:
        return None

    current_status = order["status"]

    allowed = STATUS_TRANSITIONS.get(
        current_status,
        set()
    )

    if status not in allowed:
        return None

    url, headers = get_config()

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        async with session.patch(
            url,
            params={
                "id": f"eq.{int(order_id)}",
                "status": f"eq.{current_status}"
            },
            json={
                "status": status
            }
        ) as response:

            response.raise_for_status()

            result = await response.json()

            return result[0] if result else None


async def save_admin_messages(
    order_id,
    messages
):
    url, headers = get_config()

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        async with session.patch(
            url,
            params={
                "id": f"eq.{int(order_id)}"
            },
            json={
                "admin_messages": messages
            }
        ) as response:

            response.raise_for_status()

            result = await response.json()

            return result[0] if result else None


async def get_user_orders(
    user_id,
    category="all",
    limit=10,
    offset=0
):
    url, headers = get_config()

    params = {
        "user_id": f"eq.{int(user_id)}",
        "select": (
            "id,product_name,article,"
            "photo_url,price,size,status,"
            "created_at,payment_method"
        ),
        "order": "created_at.desc,id.desc",
        "limit": str(max(1, min(int(limit), 50))),
        "offset": str(max(0, int(offset)))
    }

    if category == "active":
        params["status"] = (
            "in.(new,accepted,shipped)"
        )

    elif category == "finished":
        params["status"] = (
            "in.(completed,cancelled)"
        )

    elif category != "all":
        raise ValueError(
            "Invalid order category"
        )

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    async with aiohttp.ClientSession(
        timeout=timeout,
        headers=headers
    ) as session:

        async with session.get(
            url,
            params=params
        ) as response:

            response.raise_for_status()

            return await response.json()
