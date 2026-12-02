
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


async def create_order(order):
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError(
            "Supabase is not configured"
        )

    url = (
        f"{SUPABASE_URL}/rest/v1/orders"
    )

    headers = {
        "apikey": SUPABASE_KEY,
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }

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
