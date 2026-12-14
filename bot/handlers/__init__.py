from aiogram import Router

from bot.handlers import (
    account,
    common,
    firewalls,
    history,
    provisioning,
    servers,
    settings,
    templates,
)


def build_router() -> Router:
    router = Router()
    router.include_router(settings.router)
    router.include_router(common.router)
    router.include_router(account.router)
    router.include_router(templates.router)
    router.include_router(provisioning.router)
    router.include_router(firewalls.router)
    router.include_router(history.router)
    router.include_router(servers.router)
    return router
