
import logging
import aiohttp

from datetime import datetime, timezone
from loyalty import ensure_loyalty_account, get_config


async def register_user(user):
    if not user or user.is_bot:
        return False

    if type(user.id) is not int or not 0 < user.id < 2**63:
        return False

    try:
        account_url, headers = get_config()
    except ValueError:
        logging.warning("Invalid Supabase configuration")
        return False

    url = account_url.rsplit('/', 1)[0] + '/bot_users'
    headers['Prefer'] = 'resolution=merge-duplicates,return=minimal'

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
                allow_redirects=False,
                params={
                    "on_conflict": "user_id"
                }
            ) as response:

                if not 200 <= response.status < 300:
                    logging.warning("User registration HTTP failure: %s", response.status)
                    return False

        await ensure_loyalty_account(user.id)
        return True

    except Exception:
        logging.warning(
            "User or loyalty account registration failed"
        )

        return False
