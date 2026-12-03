
import os
import logging
import aiohttp

from datetime import datetime, timezone
from loyalty import ensure_loyalty_account


SUPABASE_URL = os.getenv(
    "SUPABASE_URL", ""
).rstrip("/")

SUPABASE_KEY = os.getenv(
    "SUPABASE_KEY", ""
)

if SUPABASE_URL.endswith("/rest/v1"):
    SUPABASE_URL = SUPABASE_URL[:-8]


async def register_user(user):
    if not user or user.is_bot:
        return False

    if not SUPABASE_URL or not SUPABASE_KEY:
        return False

    url = f"{SUPABASE_URL}/rest/v1/bot_users"

    headers = {
        "apikey": SUPABASE_KEY,
        "Content-Type": "application/json",
        "Prefer": (
            "resolution=merge-duplicates,"
            "return=minimal"
        )
    }

    data = {
        "user_id": user.id,
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "last_seen": datetime.now(
            timezone.utc
        ).isoformat(),
        "is_blocked": False
    }

    timeout = aiohttp.ClientTimeout(
        total=10
    )

    try:
        async with aiohttp.ClientSession(
            timeout=timeout,
            headers=headers
        ) as session:

            async with session.post(
                url,
                json=data,
                params={
                    "on_conflict": "user_id"
                }
            ) as response:

                response.raise_for_status()

        await ensure_loyalty_account(user.id)
        return True

    except Exception:
        logging.warning(
            "User or loyalty account registration failed"
        )

        return False
