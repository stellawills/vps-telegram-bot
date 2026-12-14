"""Background worker task management and asynchronous status polling for VPS operations."""

import asyncio
from collections.abc import Coroutine
from html import escape
from typing import Any

import structlog
from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.services.base import CloudService
from bot.services.errors import LinodeError
from bot.utils.text import first_public_ip

LOGGER = structlog.get_logger(__name__)

# Active background monitoring tasks
_ACTIVE_TASKS: set[asyncio.Task[Any]] = set()


def start_background_task(coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
    """Spawn an asynchronous background task, tracking it to prevent garbage collection or leaks."""
    task = asyncio.create_task(coro)
    _ACTIVE_TASKS.add(task)
    task.add_done_callback(_ACTIVE_TASKS.discard)
    return task


async def stop_all_background_tasks() -> None:
    """Gracefully cancel all ongoing background monitoring tasks on shutdown."""
    if not _ACTIVE_TASKS:
        return
    tasks = list(_ACTIVE_TASKS)
    _ACTIVE_TASKS.clear()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    LOGGER.info("background_tasks_stopped", count=len(tasks))


def _manage_server_keyboard(instance_id: int | str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🖥 Manage Server", callback_data=f"server:pick:{instance_id}"),
        InlineKeyboardButton(text="🏠 Menu", callback_data="menu"),
    )
    return builder.as_markup()


async def monitor_vps_boot(
    bot: Bot,
    chat_id: int,
    message_id: int,
    cloud: CloudService,
    instance_id: int | str,
    label: str,
    region: str,
    has_firewall: bool = False,
    max_attempts: int = 18,
    interval_seconds: float = 5.0,
) -> None:
    """Poll instance boot status in the background and update the user once live."""
    booted = False
    instance = None

    for _ in range(max_attempts):
        await asyncio.sleep(interval_seconds)
        try:
            refreshed = await cloud.get_instance(instance_id)
            if refreshed.status == "running":
                booted = True
                instance = refreshed
                break
        except (LinodeError, Exception) as exc:
            LOGGER.warning("boot_monitor_poll_failed", instance_id=instance_id, error=str(exc))

    public_ip = first_public_ip(instance.ipv4) if instance else "Pending"
    fw_line = "✅ Firewall attached\n" if has_firewall else ""

    if booted:
        success_text = (
            f"🎉 <b>VPS is live and ready!</b>\n\n"
            f"✅ Validated\n✅ Request sent\n✅ Instance created\n"
            f"{fw_line}"
            f"✅ Booted\n✅ Done\n\n"
            f"🏷 <b>{escape(label)}</b>  ·  ID <code>{instance_id}</code>\n"
            f"🌍 {escape(region)}\n"
            f"🟢 <b>Running</b>\n\n"
            f"🌐 IPv4: <code>{escape(public_ip)}</code>\n"
            f"⌨️  <code>ssh root@{escape(public_ip)}</code>"
        )
        try:
            await bot.edit_message_text(
                text=success_text,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=_manage_server_keyboard(instance_id),
            )
        except Exception:
            # If the original prompt was deleted or navigated away from, send push notification
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=success_text,
                    reply_markup=_manage_server_keyboard(instance_id),
                )
            except Exception as send_exc:
                LOGGER.error("boot_notification_failed", instance_id=instance_id, error=str(send_exc))
    else:
        pending_text = (
            f"⚠️ <b>VPS creation is taking longer than usual</b>\n\n"
            f"Your server was created, but is still completing its initial boot sequence.\n\n"
            f"🏷 <b>{escape(label)}</b>  ·  ID <code>{instance_id}</code>\n"
            f"🌍 {escape(region)}\n\n"
            f"<i>You can check its live status anytime under My Servers.</i>"
        )
        try:
            await bot.edit_message_text(
                text=pending_text,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=_manage_server_keyboard(instance_id),
            )
        except Exception:
            pass


async def monitor_vps_rebuild(
    bot: Bot,
    chat_id: int,
    message_id: int,
    cloud: CloudService,
    instance_id: int | str,
    label: str,
    image_id: str,
    max_attempts: int = 18,
    interval_seconds: float = 5.0,
) -> None:
    """Poll rebuild completion in the background and notify the user once running."""
    rebuilt = False
    instance = None

    for _ in range(max_attempts):
        await asyncio.sleep(interval_seconds)
        try:
            refreshed = await cloud.get_instance(instance_id)
            if refreshed.status == "running":
                rebuilt = True
                instance = refreshed
                break
        except (LinodeError, Exception) as exc:
            LOGGER.warning("rebuild_monitor_poll_failed", instance_id=instance_id, error=str(exc))

    ip = first_public_ip(instance.ipv4) if instance else "Pending"

    if rebuilt:
        success_text = (
            f"✅ <b>Server rebuilt successfully!</b>\n\n"
            f"🏷 <b>{escape(label)}</b>  ·  ID <code>{instance_id}</code>\n"
            f"🖼 Image: <b>{escape(image_id)}</b>\n"
            f"🟢 Status: <b>Running</b>\n\n"
            f"🌐 IPv4: <code>{escape(ip)}</code>\n"
            f"⌨️  <code>ssh root@{escape(ip)}</code>"
        )
        try:
            await bot.edit_message_text(
                text=success_text,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=_manage_server_keyboard(instance_id),
            )
        except Exception:
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=success_text,
                    reply_markup=_manage_server_keyboard(instance_id),
                )
            except Exception as send_exc:
                LOGGER.error("rebuild_notification_failed", instance_id=instance_id, error=str(send_exc))
    else:
        pending_text = (
            f"⚠️ <b>Rebuild is taking longer than usual</b>\n\n"
            f"Your server disk is still rebuilding.\n\n"
            f"🏷 <b>{escape(label)}</b>  ·  ID <code>{instance_id}</code>\n"
            f"🖼 Image: <b>{escape(image_id)}</b>\n\n"
            f"<i>Check back in a moment under My Servers.</i>"
        )
        try:
            await bot.edit_message_text(
                text=pending_text,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=_manage_server_keyboard(instance_id),
            )
        except Exception:
            pass
