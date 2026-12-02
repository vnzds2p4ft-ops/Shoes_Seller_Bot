import os
import logging
import aiohttp

from new_products import product_key

SUPABASE_URL = os.getenv(
    "SUPABASE_URL", ""
).rstrip("/")

SUPABASE_KEY = os.getenv(
    "SUPABASE_KEY", ""
)

URL = f"{SUPABASE_URL}/rest/v1/favorites"


def get_headers():
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError(
            "Supabase is not configured"
        )

    return {
        "apikey": SUPABASE_KEY,
        "Content-Type": "application/json"
    }


async def get_favorites(user_id):
    results = []
    offset = 0

    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(
        headers=get_headers(),
        timeout=timeout
    ) as session:

        while True:
            params = {
                "user_id": f"eq.{user_id}",
                "select": (
                    "product_key,"
                    "product_name,"
                    "created_at"
                ),
                "order": "created_at.desc,product_key.asc",
                "limit": "1000",
                "offset": str(offset)
            }

            async with session.get(
                URL,
                params=params
            ) as response:

                response.raise_for_status()
                rows = await response.json()

            results.extend(rows)

            if len(rows) < 1000:
                break

            offset += len(rows)

    return results


async def is_favorite(user_id, product):
    params = {
        "user_id": f"eq.{user_id}",
        "product_key": f"eq.{product_key(product)}",
        "select": "product_key",
        "limit": "1"
    }

    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(
        headers=get_headers(),
        timeout=timeout
    ) as session:

        async with session.get(
            URL,
            params=params
        ) as response:

            response.raise_for_status()
            rows = await response.json()

    return bool(rows)


async def add_favorite(user_id, product):
    data = {
        "user_id": user_id,
        "product_key": product_key(product),
        "product_name": (
            product.get("name") or "Кросівки"
        )
    }

    headers = get_headers()

    headers["Prefer"] = (
        "resolution=ignore-duplicates,"
        "return=minimal"
    )

    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(
        headers=headers,
        timeout=timeout
    ) as session:

        async with session.post(
            URL,
            params={
                "on_conflict": "user_id,product_key"
            },
            json=data
        ) as response:

            response.raise_for_status()

    logging.info("Favorite added")


async def remove_favorite(user_id, key):
    params = {
        "user_id": f"eq.{user_id}",
        "product_key": f"eq.{key}"
    }

    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(
        headers=get_headers(),
        timeout=timeout
    ) as session:

        async with session.delete(
            URL,
            params=params
        ) as response:

            response.raise_for_status()

    logging.info("Favorite removed")
