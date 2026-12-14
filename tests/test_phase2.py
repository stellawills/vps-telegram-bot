"""Unit tests for Phase 2: Throttling middleware, health check server, and operational config."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import CallbackQuery, User
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from bot.config import Settings
from bot.middlewares.throttling import ThrottlingMiddleware
from bot.server import health_check_handler


def test_settings_phase2_defaults():
    """Verify Phase 2 settings defaults for container health checks and throttling."""
    settings = Settings(
        telegram_bot_token="test:1234567890",
        _env_file=None,
    )
    assert settings.port == 8080
    assert settings.host == "0.0.0.0"
    assert settings.webhook_url is None
    assert settings.webhook_secret is None
    assert settings.rate_limit_per_second == 3.0


@pytest.mark.asyncio
async def test_throttling_middleware_allows_single_request():
    """Verify single request passes through ThrottlingMiddleware."""
    middleware = ThrottlingMiddleware(rate_limit_per_second=2.0, burst_limit=3)

    handler = AsyncMock(return_value="success")
    user = User(id=123, is_bot=False, first_name="Test")
    event = MagicMock(spec=CallbackQuery)

    data = {"event_from_user": user}
    result = await middleware(handler, event, data)

    assert result == "success"
    handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_throttling_middleware_blocks_burst_exceeding_limit():
    """Verify rapid requests exceeding burst limit are rejected and answered."""
    middleware = ThrottlingMiddleware(rate_limit_per_second=1.0, burst_limit=2)

    handler = AsyncMock(return_value="ok")
    user = User(id=456, is_bot=False, first_name="Spammer")

    event = MagicMock(spec=CallbackQuery)
    event.answer = AsyncMock()
    data = {"event_from_user": user}

    # First two requests consume burst limit
    res1 = await middleware(handler, event, data)
    res2 = await middleware(handler, event, data)
    assert res1 == "ok"
    assert res2 == "ok"
    assert handler.await_count == 2

    # Third rapid request should be throttled (returns None, does not call handler)
    res3 = await middleware(handler, event, data)
    assert res3 is None
    assert handler.await_count == 2

    # Verify user received a warning
    event.answer.assert_awaited_once_with(
        "⏳ Please slow down! Too many requests.",
        show_alert=False,
    )


@pytest.mark.asyncio
async def test_health_check_endpoint():
    """Verify that /healthz returns 200 OK and json status."""
    app = web.Application()
    app.router.add_get("/healthz", health_check_handler)
    app.router.add_get("/", health_check_handler)

    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        resp = await client.get("/healthz")
        assert resp.status == 200
        data = await resp.json()
        assert data["status"] == "ok"
        assert data["app"] == "cloud-telegram-bot"

        resp_root = await client.get("/")
        assert resp_root.status == 200
    finally:
        await client.close()
