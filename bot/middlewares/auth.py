"""Access control and user registration middleware."""

from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, Update

from bot.repositories import SQLiteRepository


class AccessMiddleware(BaseMiddleware):
    def __init__(self, allowed_ids: set[int], repository: SQLiteRepository) -> None:
        self._allowed_ids = allowed_ids
        self._repository = repository

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is None:
            return await handler(event, data)
        if self._allowed_ids and user.id not in self._allowed_ids:
            target = (event.callback_query or event.message) if isinstance(event, Update) else event
            if isinstance(target, CallbackQuery):
                try:
                    await target.answer("This bot is private.", show_alert=True)
                except Exception:
                    pass
            elif isinstance(target, Message):
                try:
                    await target.answer("This bot is private.")
                except Exception:
                    pass
            return None
        await self._repository.upsert_user(user.id, user.username, user.first_name)
        structlog.contextvars.bind_contextvars(user_id=user.id)
        try:
            return await handler(event, data)
        finally:
            structlog.contextvars.clear_contextvars()
