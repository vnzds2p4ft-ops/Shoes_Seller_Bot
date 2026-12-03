import aiohttp
import hashlib
import json
import secrets

from datetime import datetime, timezone

from broadcast_builder import get_config, ADMIN_IDS

from broadcast_audience import (
    get_owned_draft,
    get_recipients
)


CONFIRMATION_MINUTES = 10

CLIENT_BROADCAST_MODE = "admin_only"
CLIENT_AUDIENCES = {"subscribed", "buyers", "regular", "new"}


def confirmation_hash(draft, recipients):

    payload = {
        "id": int(draft["id"]),
        "admin_id": int(draft["admin_id"]),
        "message_text": draft["message_text"],
        "photo_file_id": draft.get("photo_file_id"),
        "audience": draft["audience"],
        "include_catalog_button": bool(
            draft["include_catalog_button"]
        ),
        "recipients": sorted(
            set(int(user_id) for user_id in recipients)
        )
    }

    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":")
    )

    return hashlib.sha256(
        serialized.encode("utf-8")
    ).hexdigest()


def check_audience(audience):
    if audience == "test":
        return
    if audience not in CLIENT_AUDIENCES:
        raise ValueError("Невідома аудиторія розсилки.")
    if CLIENT_BROADCAST_MODE not in {"admin_only", "enabled"}:
        raise ValueError("Клієнтські розсилки поки вимкнено.")


async def get_test_recipients(draft):
    if draft["audience"] != "test":
        raise ValueError("Це не тестова розсилка.")
    recipients = await get_recipients("test")
    return sorted({int(uid) for uid in recipients if int(uid) in ADMIN_IDS})


async def get_confirmation_recipients(draft):
    audience = draft["audience"]
    check_audience(audience)
    if audience == "test":
        return await get_test_recipients(draft)
    recipients = await get_recipients(audience)
    recipients = {int(uid) for uid in recipients}
    if CLIENT_BROADCAST_MODE == "admin_only":
        recipients.intersection_update(ADMIN_IDS)
    elif CLIENT_BROADCAST_MODE != "enabled":
        raise ValueError("Клієнтські розсилки поки вимкнено.")
    return sorted(recipients)


async def create_confirmation(
    draft_id,
    admin_id
):

    if admin_id not in ADMIN_IDS:

        raise ValueError(
            "Доступ заборонено."
        )

    draft = await get_owned_draft(
        draft_id,
        admin_id
    )

    if not draft:

        raise ValueError(
            "Чернетка недоступна."
        )

    recipients = await get_confirmation_recipients(
        draft
    )

    if not recipients:

        raise ValueError(
            "Немає доступних отримувачів."
        )

    token = secrets.token_hex(8)

    digest = confirmation_hash(
        draft,
        recipients
    )

    created_at = datetime.now(
        timezone.utc
    ).isoformat()

    url, headers = get_config()

    timeout = aiohttp.ClientTimeout(
        total=30
    )

    async with aiohttp.ClientSession(
        headers=headers,
        timeout=timeout
    ) as session:

        async with session.patch(
            url,
            params={
                "id": f"eq.{draft_id}",
                "admin_id": f"eq.{admin_id}",
                "status": "eq.draft",
                "audience": f"eq.{draft['audience']}"
            },
            json={
                "confirmation_token": token,
                "confirmation_hash": digest,
                "confirmation_at": created_at
            }
        ) as response:

            response.raise_for_status()

            rows = await response.json()

    if not rows:

        raise ValueError(
            "Чернетка більше недоступна."
        )

    saved = rows[0]

    if (
        saved.get("confirmation_token") != token
        or saved.get("confirmation_hash") != digest
        or confirmation_hash(
            saved,
            recipients
        ) != digest
    ):

        raise ValueError(
            "Чернетку змінено. "
            "Підтвердь розсилку повторно."
        )

    return {
        "draft": saved,
        "token": token,
        "hash": digest,
        "recipients": recipients,
        "count": len(recipients)
    }


async def validate_confirmation(
    draft_id,
    admin_id,
    token
):

    if admin_id not in ADMIN_IDS:

        raise ValueError(
            "Доступ заборонено."
        )

    draft = await get_owned_draft(
        draft_id,
        admin_id
    )

    if not draft:

        raise ValueError(
            "Чернетка недоступна "
            "або розсилку вже запущено."
        )

    check_audience(draft["audience"])

    saved_token = draft.get(
        "confirmation_token"
    )

    if not saved_token or not token:

        raise ValueError(
            "Підтвердження недійсне."
        )

    if not secrets.compare_digest(
        saved_token,
        token
    ):

        raise ValueError(
            "Підтвердження застаріло. "
            "Підтвердь розсилку повторно."
        )

    confirmation_at = draft.get(
        "confirmation_at"
    )

    if not confirmation_at:

        raise ValueError(
            "Підтвердження відсутнє."
        )

    confirmed = datetime.fromisoformat(
        confirmation_at.replace(
            "Z",
            "+00:00"
        )
    )

    elapsed = (
        datetime.now(timezone.utc)
        - confirmed
    ).total_seconds()

    if (
        elapsed < 0
        or elapsed >= CONFIRMATION_MINUTES * 60
    ):

        raise ValueError(
            "Час підтвердження минув. "
            "Підтвердь розсилку повторно."
        )

    recipients = await get_confirmation_recipients(
        draft
    )

    if not recipients:

        raise ValueError(
            "Немає доступних отримувачів."
        )

    digest = confirmation_hash(
        draft,
        recipients
    )

    saved_hash = draft.get(
        "confirmation_hash"
    )

    if (
        not saved_hash
        or not secrets.compare_digest(
            saved_hash,
            digest
        )
    ):

        raise ValueError(
            "Повідомлення або аудиторію змінено. "
            "Підтвердь розсилку повторно."
        )

    return {
        "draft": draft,
        "token": token,
        "hash": digest,
        "recipients": recipients,
        "count": len(recipients)
    }
