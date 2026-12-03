
import asyncio
import time

from aiogram import BaseMiddleware
from aiogram.types import Message, CallbackQuery

from users import register_user


class UserMiddleware(BaseMiddleware):

    def __init__(self):
        self.last_updates = {}
        self.interval = 300
        self._locks = {}
        self._next_cleanup = 0

    def _cleanup(self, now):
        if now >= self._next_cleanup:
            self._next_cleanup = now + self.interval
            for uid, updated in list(self.last_updates.items()):
                if now - updated >= self.interval:
                    self.last_updates.pop(uid, None)

    async def _register(self, user, force_update):
        uid = user.id
        self._cleanup(time.monotonic())
        lock, count = self._locks.get(uid, (asyncio.Lock(), 0))
        self._locks[uid] = (lock, count + 1)
        try:
            async with lock:
                last = self.last_updates.get(uid)
                if force_update or last is None or time.monotonic() - last >= self.interval:
                    self.last_updates.pop(uid, None)
                    if await register_user(user):
                        self.last_updates[uid] = time.monotonic()
        finally:
            _, count = self._locks[uid]
            if count == 1:
                del self._locks[uid]
            else:
                self._locks[uid] = (lock, count - 1)

    async def __call__(
        self,
        handler,
        event,
        data
    ):
        user = None
        force_update = False

        if isinstance(event, Message):
            if event.chat.type == "private":
                user = event.from_user
                parts = (event.text or "").split(maxsplit=1)
                force_update = bool(parts and parts[0].split("@", 1)[0] == "/start")

        elif isinstance(event, CallbackQuery):
            if (
                event.message
                and event.message.chat.type == "private"
            ):
                user = event.from_user

        if user and not user.is_bot:
            await self._register(user, force_update)

        return await handler(event, data)
