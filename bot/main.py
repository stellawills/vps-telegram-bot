"""Application entry point and dependency wiring with health checks and webhook/polling dual mode."""

import asyncio

import structlog
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand
from aiohttp import web

from bot.config import get_settings
from bot.handlers import build_router
from bot.logging import configure_logging
from bot.middlewares import AccessMiddleware, ApiKeyMiddleware, ThrottlingMiddleware
from bot.repositories import SQLiteRepository
from bot.server import create_web_app, start_health_server
from bot.services.background import stop_all_background_tasks


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger = structlog.get_logger(__name__)

    repository = SQLiteRepository(settings.database_path)
    await repository.initialize()

    bot = Bot(settings.telegram_bot_token.get_secret_value(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher["repository"] = repository

    api_key_middleware = ApiKeyMiddleware(linode_base_url=settings.linode_base_url)
    throttling_middleware = ThrottlingMiddleware(rate_limit_per_second=settings.rate_limit_per_second)

    # Middleware order:
    # 1. Throttling / anti-spam (drops rapid clicks immediately)
    # 2. Access control (private bot whitelist & user upsert)
    # 3. API key injection (builds CloudService per user from FSM state)
    dispatcher.update.outer_middleware(throttling_middleware)
    dispatcher.update.outer_middleware(AccessMiddleware(settings.allowed_user_ids, repository))
    dispatcher.update.outer_middleware(api_key_middleware)

    dispatcher.include_router(build_router())

    @dispatcher.error()
    async def global_error_handler(event: object) -> bool:
        """Catch all uncaught exceptions, log them, and notify user gracefully."""
        from aiogram.types import ErrorEvent
        if isinstance(event, ErrorEvent):
            logger.error("unhandled_error", exception=str(event.exception), exc_info=event.exception)
            update = event.update
            if update.callback_query:
                try:
                    await update.callback_query.answer(
                        "⚠️ An unexpected error occurred. Please try again.", show_alert=True
                    )
                except Exception:
                    pass
            elif update.message:
                try:
                    await update.message.answer(
                        "⚠️ An unexpected error occurred. Please try again or type /menu."
                    )
                except Exception:
                    pass
            return True
        return False

    # Register slash commands so they appear in Telegram's / menu
    await bot.set_my_commands([
        BotCommand(command="start",     description="Open the main menu"),
        BotCommand(command="menu",      description="Open the main menu"),
        BotCommand(command="servers",   description="Manage & search your servers"),
        BotCommand(command="firewalls", description="Manage firewalls & presets"),
        BotCommand(command="templates", description="Quick-deploy saved templates"),
        BotCommand(command="history",   description="View action audit log"),
        BotCommand(command="settings",  description="Manage API keys & SSH keys"),
        BotCommand(command="help",      description="Show help & commands"),
    ])

    health_runner: web.AppRunner | None = None

    try:
        if settings.webhook_url:
            secret = settings.webhook_secret.get_secret_value() if settings.webhook_secret else None
            webhook_path = "/webhook"
            app = create_web_app(
                bot=bot,
                dispatcher=dispatcher,
                webhook_path=webhook_path,
                secret_token=secret,
                extra_data={"repository": repository},
            )
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, host=settings.host, port=settings.port)
            await site.start()
            health_runner = runner

            await bot.set_webhook(
                url=settings.webhook_url,
                secret_token=secret,
                allowed_updates=dispatcher.resolve_used_update_types(),
            )
            logger.info("bot_started_webhook", url=settings.webhook_url, port=settings.port)
            # Keep server running until cancelled
            await asyncio.Event().wait()
        else:
            # Polling mode: start background healthcheck HTTP server
            try:
                health_runner = await start_health_server(host=settings.host, port=settings.port)
                logger.info("health_server_started", host=settings.host, port=settings.port)
            except Exception as exc:
                logger.warning("health_server_failed_to_bind", error=str(exc))

            logger.info("bot_starting_polling")
            while True:
                try:
                    await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
                    break
                except Exception as exc:
                    logger.warning("telegram_polling_error", error=str(exc))
                    await asyncio.sleep(5)
    finally:
        if settings.webhook_url:
            try:
                await bot.delete_webhook()
            except Exception:
                pass
        if health_runner:
            try:
                await health_runner.cleanup()
            except Exception:
                pass
        await stop_all_background_tasks()
        await api_key_middleware.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run())
