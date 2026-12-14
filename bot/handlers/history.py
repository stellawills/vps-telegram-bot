"""Action audit log viewer (/history)."""

from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.repositories import SQLiteRepository
from bot.utils.telegram import safe_answer, safe_edit

router = Router(name="history")

_PROVIDER_ICONS = {
    "linode": "🔷",
    "do": "🌊",
    "hetzner": "🔴",
    "vultr": "🟣",
}

_ACTION_LABELS = {
    "create_vps": "🚀 Created VPS",
    "template_deploy": "⚡ Quick-deployed VPS",
    "delete_vps": "🗑 Deleted VPS",
    "power_on": "▶️ Powered On",
    "shutdown": "⏻ Powered Off",
    "reboot": "🔄 Rebooted",
    "rename": "✏️ Renamed",
    "resize": "⚙️ Resized",
    "rebuild": "🔁 Rebuilt",
    "reset_password": "🔑 Reset Password",
    "snapshot_create": "📸 Snapshot Created",
    "snapshot_restore": "🔄 Snapshot Restored",
    "firewall_create": "🛡 Firewall Created",
    "firewall_attach": "🔗 Firewall Attached",
    "firewall_detach": "🔓 Firewall Detached",
    "firewall_delete": "🗑 Firewall Deleted",
}


def _format_history(logs: list[dict]) -> str:
    if not logs:
        return (
            "📜 <b>Action History</b>\n\n"
            "<i>No infrastructure actions recorded yet. Creates, reboots, resizes, rebuilds, "
            "snapshots, and firewall changes will appear here automatically.</i>"
        )
    lines = ["📜 <b>Recent Action History</b>\n"]
    for row in logs:
        p_icon = _PROVIDER_ICONS.get(row["provider"], "☁️")
        act = _ACTION_LABELS.get(row["action"], row["action"])
        ts = str(row.get("created_at", ""))[:16].replace("T", " ")
        target = escape(str(row.get("target", "")))
        detail = f" · <i>{escape(str(row['details']))}</i>" if row.get("details") else ""
        lines.append(f"{p_icon} {act} <code>{target}</code>{detail}\n   <code>{escape(ts)} UTC</code>")
    return "\n".join(lines)


def _history_kb() -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="↻ Refresh", callback_data="history"),
        InlineKeyboardButton(text="← Menu", callback_data="menu"),
    )
    return kb


@router.message(Command("history"))
async def history_cmd(message: Message, repository: SQLiteRepository) -> None:
    logs = await repository.get_audit_logs(message.from_user.id, limit=15)
    await message.answer(_format_history(logs), reply_markup=_history_kb().as_markup())


@router.callback_query(F.data == "history")
async def history_cb(callback: CallbackQuery, repository: SQLiteRepository) -> None:
    logs = await repository.get_audit_logs(callback.from_user.id, limit=15)
    await safe_edit(callback.message, _format_history(logs), reply_markup=_history_kb().as_markup())
    await safe_answer(callback)
