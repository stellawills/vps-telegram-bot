"""Lightweight HTTP server for container health checks and optional Telegram webhooks."""

from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web


async def health_check_handler(_request: web.Request) -> web.Response:
    """Respond to container health probes (Docker, Kubernetes, Railway, Render)."""
    return web.json_response({
        "status": "ok",
        "app": "cloud-telegram-bot",
    })


def create_web_app(
    bot: Bot,
    dispatcher: Dispatcher,
    webhook_path: str = "/webhook",
    secret_token: str | None = None,
    extra_data: dict[str, Any] | None = None,
) -> web.Application:
    """Create an aiohttp web application with health checks and optional webhook endpoint."""
    app = web.Application()

    # Health check routes
    app.router.add_get("/", health_check_handler)
    app.router.add_get("/healthz", health_check_handler)

    if webhook_path:
        webhook_handler = SimpleRequestHandler(
            dispatcher=dispatcher,
            bot=bot,
            secret_token=secret_token,
            **(extra_data or {}),
        )
        webhook_handler.register(app, path=webhook_path)
        setup_application(app, dispatcher, bot=bot)

    return app


async def start_health_server(host: str, port: int) -> web.AppRunner:
    """Start a standalone healthcheck server in the background for polling mode."""
    app = web.Application()
    app.router.add_get("/", health_check_handler)
    app.router.add_get("/healthz", health_check_handler)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host=host, port=port)
    await site.start()
    return runner
