
import time

from aiogram import BaseMiddleware
from aiogram.types import Message, CallbackQuery

from users import register_user


class UserMiddleware(BaseMiddleware):

    def __init__(self):
        self.last_updates = {}
        self.interval = 300

    async def __call__(
        self,
        handler,
        event,
        data
    ):
        user = None

        if isinstance(event, Message):
            if event.chat.type == "private":
                user = event.from_user

        elif isinstance(event, CallbackQuery):
            if (
                event.message
                and event.message.chat.type == "private"
            ):
                user = event.from_user

        if user and not user.is_bot:
            now = time.monotonic()

            last_update = self.last_updates.get(
                user.id
            )

            if (
                last_update is None
                or now - last_update >= self.interval
            ):
                self.last_updates[user.id] = now

                success = await register_user(user)

                if not success:
                    self.last_updates.pop(
                        user.id,
                        None
                    )

        return await handler(event, data)
