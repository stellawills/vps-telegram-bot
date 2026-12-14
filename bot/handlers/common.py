from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.keyboards.common import menu_keyboard
from bot.services.base import CloudService
from bot.services.errors import LinodeError
from bot.utils.telegram import safe_answer, safe_clear, safe_edit

router = Router(name="common")

_PROVIDER_ORDER = ("linode", "do", "hetzner", "vultr")
_PROVIDER_BADGES = {
    "linode": "🔷 Linode",
    "do": "🌊 DigitalOcean",
    "hetzner": "🔴 Hetzner",
    "vultr": "🟣 Vultr",
}

_HELP_TEXT = (
    "☁️ <b>Cloud Manager — Commands</b>\n\n"
    "/start     — Open the main menu\n"
    "/menu      — Same as /start\n"
    "/servers   — Manage &amp; search your servers\n"
    "/firewalls — Manage firewalls &amp; presets\n"
    "/templates — Quick-deploy saved templates\n"
    "/history   — View recent action audit log\n"
    "/settings  — Manage API keys &amp; SSH keys\n"
    "/help      — Show this message\n\n"
    "<b>Supported providers:</b>\n"
    "  🔷 Linode (Akamai Cloud)\n"
    "  🌊 DigitalOcean\n"
    "  🔴 Hetzner Cloud\n"
    "  🟣 Vultr\n\n"
    "<b>From the menu you can:</b>\n"
    "• <b>＋ Create VPS</b>    — Guided setup + save as template\n"
    "• <b>🖥 My Servers</b>   — Filter/search, power, rename, reset pass, resize, rebuild, metrics, snapshots\n"
    "• <b>🛡 Firewalls</b>    — Inspect rules, 1-tap presets, attach/detach\n"
    "• <b>⚡ Templates</b>    — 2-tap quick deploy from saved presets\n"
    "• <b>💳 Billing</b>      — Balance, promotions, transfer &amp; monthly cost estimate\n"
    "• <b>📜 History</b>      — Audit log of infrastructure changes\n\n"
    "🔒 <i>Your API keys are stored only in memory for this session.\n"
    "   They are never saved to disk or logged.\n"
    "   All sensitive inputs (tokens &amp; passwords) are deleted from chat immediately.</i>"
)


def _welcome(first_name: str, provider_badge: str | None) -> str:
    name = escape(first_name) if first_name else "there"
    base = (
        f"☁️ <b>Cloud Manager</b>\n\n"
        f"Hey {name}! Manage your cloud infrastructure right from Telegram.\n\n"
    )
    if provider_badge:
        base += f"Active cloud: <b>{provider_badge}</b>\n\n"
    else:
        base += (
            "⚠️ <b>No API key set.</b>\n"
            "Go to <b>⚙️ Settings</b> to add your Linode, DigitalOcean, Hetzner, or Vultr key.\n\n"
        )
    base += "What would you like to do?"
    return base


def _switch_button(fsm_data: dict) -> tuple[str, str] | None:
    """Offer a 1-tap provider switch button when 2+ cloud keys are configured."""
    configured = [p for p in _PROVIDER_ORDER if fsm_data.get(f"{p}_token")]
    if len(configured) < 2:
        return None
    active = fsm_data.get("active_provider", "")
    if active in configured:
        next_idx = (configured.index(active) + 1) % len(configured)
        nxt = configured[next_idx]
    else:
        nxt = configured[0]
    return (f"⇄ Switch to {_PROVIDER_BADGES[nxt]}", f"menu:switch:{nxt}")


async def _build_menu(
    state: FSMContext,
    cloud: CloudService | None,
    *,
    fetch_count: bool = True,
) -> tuple[str | None, InlineKeyboardMarkup]:
    """Return (provider_badge, menu_keyboard) for the current session."""
    fsm_data = await state.get_data()
    active = fsm_data.get("active_provider", "")
    has_active_token = active in _PROVIDER_BADGES and bool(fsm_data.get(f"{active}_token"))
    badge = _PROVIDER_BADGES.get(active) if (cloud is not None or has_active_token) else None
    switch_btn = _switch_button(fsm_data)

    if cloud is None or not fetch_count:
        return badge, menu_keyboard(server_count=None, switch_button=switch_btn)

    try:
        instances = await cloud.list_instances()
        count: int | None = len(instances)
    except LinodeError:
        count = None
    return cloud.provider_badge, menu_keyboard(server_count=count, switch_button=switch_btn)


@router.message(Command("start", "menu"))
async def start(message: Message, state: FSMContext, cloud: CloudService | None) -> None:
    await safe_clear(state)
    name = message.from_user.first_name if message.from_user else ""
    badge, kb = await _build_menu(state, cloud)
    await message.answer(_welcome(name, badge), reply_markup=kb)


@router.message(Command("help"))
async def help_cmd(message: Message) -> None:
    await message.answer(_HELP_TEXT)


@router.callback_query(F.data == "menu")
async def menu(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    await safe_clear(state)
    name = callback.from_user.first_name if callback.from_user else ""
    badge, kb = await _build_menu(state, cloud)
    await safe_edit(callback.message, _welcome(name, badge), reply_markup=kb)
    await safe_answer(callback)


@router.callback_query(F.data.startswith("menu:switch:"))
async def menu_switch(callback: CallbackQuery, state: FSMContext) -> None:
    provider = callback.data.rsplit(":", 1)[1]
    if provider not in _PROVIDER_BADGES:
        await safe_answer(callback, "Unknown provider.", show_alert=True)
        return
    await state.update_data(active_provider=provider)
    name = callback.from_user.first_name if callback.from_user else ""
    badge, kb = await _build_menu(state, cloud=None, fetch_count=False)
    await safe_edit(callback.message, _welcome(name, badge), reply_markup=kb)
    await safe_answer(callback, f"Switched to {_PROVIDER_BADGES[provider]}")


@router.callback_query(F.data == "cancel")
async def cancel(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    await safe_clear(state)
    name = callback.from_user.first_name if callback.from_user else ""
    badge, kb = await _build_menu(state, cloud)
    await safe_edit(callback.message, _welcome(name, badge), reply_markup=kb)
    await safe_answer(callback)


@router.callback_query(F.data == "noop")
async def noop(callback: CallbackQuery) -> None:
    await safe_answer(callback)
