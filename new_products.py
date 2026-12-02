import os
import asyncio
import logging
import aiohttp

from datetime import datetime, timedelta, timezone

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")

_sync_lock = asyncio.Lock()


def product_key(product):
    return str(
        product.get("group_id")
        or product.get("id")
        or product.get("vendor_code")
        or product.get("name")
    )


async def sync_new_products(products):
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError("Supabase is not configured")

    if not products:
        return []

    url = f"{SUPABASE_URL}/rest/v1/products_history"

    headers = {
        "apikey": SUPABASE_KEY,
        "Content-Type": "application/json"
    }

    async with _sync_lock:
        timeout = aiohttp.ClientTimeout(total=60)

        async with aiohttp.ClientSession(
            headers=headers,
            timeout=timeout
        ) as session:

            history = {}
            offset = 0

            while True:
                params = {
                    "select": "product_key,first_seen,is_baseline",
                    "order": "product_key.asc",
                    "limit": "1000",
                    "offset": str(offset)
                }

                async with session.get(
                    url,
                    params=params
                ) as response:
                    response.raise_for_status()
                    rows = await response.json()

                for row in rows:
                    history[row["product_key"]] = row

                if len(rows) < 1000:
                    break

                offset += len(rows)

            is_baseline = not history
            now = datetime.now(timezone.utc)
            new_rows = []
            seen = set(history)

            for product in products:
                key = product_key(product)

                if key in seen:
                    continue

                seen.add(key)

                new_rows.append({
                    "product_key": key,
                    "name": product.get("name", ""),
                    "article": product.get("vendor_code", ""),
                    "first_seen": now.isoformat(),
                    "is_baseline": is_baseline
                })

            if new_rows:
                async with session.post(
                    url,
                    params={
                        "on_conflict": "product_key"
                    },
                    json=new_rows,
                    headers={
                        "Prefer": "resolution=ignore-duplicates,return=minimal"
                    }
                ) as response:
                    response.raise_for_status()

                for row in new_rows:
                    history[row["product_key"]] = row

            cutoff = now - timedelta(days=7)
            results = []

            for product in products:
                row = history.get(product_key(product))

                if not row or row["is_baseline"]:
                    continue

                first_seen = datetime.fromisoformat(
                    row["first_seen"].replace("Z", "+00:00")
                )

                if first_seen >= cutoff:
                    results.append((first_seen, product))

            results.sort(
                key=lambda item: item[0],
                reverse=True
            )

            logging.info(
                "Supabase history: %s models, %s new records, %s recent models",
                len(history),
                len(new_rows),
                len(results)
            )

            return [
                product for _, product in results
            ]
