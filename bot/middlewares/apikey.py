"""Per-user cloud service injection middleware.

Reads the active provider and token from FSM state and builds (or reuses)
the appropriate CloudService instance. Injects it as data["cloud"].
"""

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.types import TelegramObject

from bot.services.base import CloudService
from bot.services.digitalocean import DigitalOceanService
from bot.services.hetzner import HetznerService
from bot.services.linode import LinodeService
from bot.services.vultr import VultrService

MAX_CACHE_SIZE = 500


class ApiKeyMiddleware(BaseMiddleware):
    """Inject a per-user CloudService into every handler from FSM state."""

    def __init__(self, linode_base_url: str, max_cache_size: int = MAX_CACHE_SIZE) -> None:
        self._linode_base_url = linode_base_url
        self._max_cache_size = max_cache_size
        # Cache keyed by (user_id, provider) -> (provider, token, service)
        # Keeping sessions per (user, provider) preserves TTL caches and active background tasks when switching clouds
        self._cache: dict[Any, tuple[str, str, CloudService]] = {}

    async def close(self) -> None:
        """Close all cached CloudService client sessions on shutdown."""
        services = [entry[-1] for entry in self._cache.values()]
        self._cache.clear()
        for svc in services:
            try:
                await svc.close()
            except Exception:
                pass

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        state: FSMContext | None = data.get("state")

        cloud: CloudService | None = None
        if user and state:
            fsm_data = await state.get_data()
            provider = fsm_data.get("active_provider", "")
            token_key_map = {
                "linode": "linode_token",
                "do": "do_token",
                "hetzner": "hetzner_token",
                "vultr": "vultr_token",
            }
            token = fsm_data.get(token_key_map.get(provider, ""))

            # Close any cached sessions whose tokens were cleared in FSM
            for p_key, tok_field in token_key_map.items():
                if not fsm_data.get(tok_field):
                    stale = self._cache.pop((user.id, p_key), None)
                    if stale:
                        try:
                            await stale[2].close()
                        except Exception:
                            pass

            if provider and token:
                cache_key = (user.id, provider)
                cached = self._cache.get(cache_key)
                if cached and cached[0] == provider and cached[1] == token:
                    cloud = cached[2]
                else:
                    # Close the old session if the token changed
                    if cached:
                        try:
                            await cached[2].close()
                        except Exception:
                            pass

                    # Evict oldest entry if cache exceeds capacity
                    if len(self._cache) >= self._max_cache_size:
                        oldest_key, oldest_val = next(iter(self._cache.items()))
                        del self._cache[oldest_key]
                        try:
                            await oldest_val[2].close()
                        except Exception:
                            pass

                    if provider == "linode":
                        svc: CloudService = LinodeService(token, self._linode_base_url)
                    elif provider == "do":
                        svc = DigitalOceanService(token)
                    elif provider == "hetzner":
                        svc = HetznerService(token)
                    elif provider == "vultr":
                        svc = VultrService(token)
                    else:
                        svc = DigitalOceanService(token)
                    await svc.start()
                    self._cache[cache_key] = (provider, token, svc)
                    cloud = svc

        data["cloud"] = cloud
        return await handler(event, data)
