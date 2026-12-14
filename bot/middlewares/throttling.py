"""Rate-limiting and anti-spam middleware to prevent rapid-fire clicks and API abuse."""

import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, Update


class ThrottlingMiddleware(BaseMiddleware):
    """Enforces rate limiting per Telegram user to debounce UI clicks and prevent spam."""

    def __init__(self, rate_limit_per_second: float = 3.0, burst_limit: int = 5) -> None:
        self._rate_limit = rate_limit_per_second
        self._burst_limit = burst_limit
        # user_id -> (tokens, last_update_timestamp)
        self._buckets: dict[int, tuple[float, float]] = {}
        self._last_cleanup = time.monotonic()

    def _allow_request(self, user_id: int) -> bool:
        now = time.monotonic()

        # Periodic cleanup of inactive users every 60 seconds
        if now - self._last_cleanup > 60.0:
            self._buckets = {
                uid: (tokens, ts)
                for uid, (tokens, ts) in self._buckets.items()
                if now - ts < 60.0
            }
            self._last_cleanup = now

        tokens, last_time = self._buckets.get(user_id, (float(self._burst_limit), now))
        elapsed = now - last_time
        # Replenish tokens based on rate limit
        tokens = min(float(self._burst_limit), tokens + elapsed * self._rate_limit)

        if tokens >= 1.0:
            self._buckets[user_id] = (tokens - 1.0, now)
            return True

        self._buckets[user_id] = (tokens, now)
        return False

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is None:
            return await handler(event, data)

        if not self._allow_request(user.id):
            target = (event.callback_query or event.message) if isinstance(event, Update) else event
            if isinstance(target, CallbackQuery):
                try:
                    await target.answer("⏳ Please slow down! Too many requests.", show_alert=False)
                except Exception:
                    pass
            elif isinstance(target, Message):
                # Throttle message without crashing
                pass
            return None

        return await handler(event, data)
