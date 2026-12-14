"""Settings screen — 4-provider selection, per-session API keys, and cloud SSH key management."""

from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.config import get_settings
from bot.keyboards.common import menu_keyboard
from bot.services.base import CloudService
from bot.services.digitalocean import DigitalOceanService
from bot.services.errors import LinodeError
from bot.services.hetzner import HetznerService
from bot.services.linode import LinodeService
from bot.services.vultr import VultrService
from bot.states import SSHKeyState, UserSettings
from bot.utils.telegram import safe_answer, safe_clear, safe_edit

router = Router(name="settings")

_PRIVACY_NOTE = (
    "\n\n🔒 <i>Your key is held in memory only for this session. "
    "It is never saved to disk, never logged, and is permanently erased "
    "when you leave or the bot restarts. It is only transmitted directly "
    "to the provider's API on your behalf.</i>"
)

_PROVIDERS: dict[str, tuple[str, str, str, object]] = {
    "linode": ("🔷 Linode", "linode_token", "cloud.linode.com → API Tokens", UserSettings.enter_linode_token),
    "do": ("🌊 DigitalOcean", "do_token", "cloud.digitalocean.com → API → Tokens", UserSettings.enter_do_token),
    "hetzner": ("🔴 Hetzner", "hetzner_token", "console.hetzner.cloud → Security → API Tokens", UserSettings.enter_hetzner_token),
    "vultr": ("🟣 Vultr", "vultr_token", "my.vultr.com → Settings → API", UserSettings.enter_vultr_token),
}


def _mask(token: str | None) -> str:
    if not token:
        return "—  <i>(not set)</i>"
    visible = token[-4:] if len(token) >= 4 else token
    return f"<code>••••••••••••{visible}</code> ✅"


def _provider_label(provider: str) -> str:
    info = _PROVIDERS.get(provider)
    return info[0] if info else "—"


def _make_validator(provider: str, token: str) -> CloudService:
    if provider == "linode":
        return LinodeService(token, get_settings().linode_base_url)
    if provider == "do":
        return DigitalOceanService(token)
    if provider == "hetzner":
        return HetznerService(token)
    return VultrService(token)


async def _show_settings(target: CallbackQuery | Message, state: FSMContext) -> None:
    fsm = await state.get_data()
    provider = fsm.get("active_provider", "")

    if provider and provider in _PROVIDERS:
        active_line = f"Active provider:  <b>{_provider_label(provider)}</b>"
    else:
        active_line = "Active provider:  <b>—  <i>(none selected)</i></b>"

    key_lines = [
        f"{label}: {_mask(fsm.get(tok_key))}"
        for _, (label, tok_key, _, _) in _PROVIDERS.items()
    ]
    any_key = any(fsm.get(tok_key) for _, tok_key, _, _ in _PROVIDERS.values())

    text = "⚙️ <b>Settings</b>\n\n" + active_line + "\n\n" + "\n".join(key_lines) + _PRIVACY_NOTE

    kb = InlineKeyboardBuilder()
    # Switch buttons for any other provider that has a token set (or all other providers)
    switch_btns = [
        InlineKeyboardButton(text=f"Use {label}", callback_data=f"settings:switch:{key}")
        for key, (label, _, _, _) in _PROVIDERS.items()
        if key != provider
    ]
    for i in range(0, len(switch_btns), 2):
        kb.row(*switch_btns[i : i + 2])

    # Key entry buttons (2x2 grid)
    key_btns = [
        InlineKeyboardButton(text=f"🔑 {label}", callback_data=f"settings:key:{key}")
        for key, (label, _, _, _) in _PROVIDERS.items()
    ]
    for i in range(0, len(key_btns), 2):
        kb.row(*key_btns[i : i + 2])

    if any_key:
        kb.row(InlineKeyboardButton(text="🗝 Manage Cloud SSH Keys", callback_data="settings:sshkeys"))
        kb.row(InlineKeyboardButton(text="🗑 Clear All Keys", callback_data="settings:clear"))
    kb.row(InlineKeyboardButton(text="← Back to Menu", callback_data="menu"))

    if isinstance(target, CallbackQuery):
        await safe_edit(target.message, text, reply_markup=kb.as_markup())
        await safe_answer(target)
    else:
        await target.answer(text, reply_markup=kb.as_markup())


@router.message(Command("settings"))
async def settings_cmd(message: Message, state: FSMContext) -> None:
    await safe_clear(state)
    await _show_settings(message, state)


@router.callback_query(F.data == "settings")
async def settings_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_clear(state)
    await _show_settings(callback, state)


@router.callback_query(F.data.startswith("settings:switch:"))
async def switch_provider(callback: CallbackQuery, state: FSMContext) -> None:
    provider = callback.data.rsplit(":", 1)[1]
    if provider not in _PROVIDERS:
        await safe_answer(callback, "Unknown provider.", show_alert=True)
        return
    await state.update_data(active_provider=provider)
    await safe_answer(callback, f"Switched to {_provider_label(provider)}")
    await _show_settings(callback, state)


@router.callback_query(F.data == "settings:clear")
async def clear_keys(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(
        linode_token=None,
        do_token=None,
        hetzner_token=None,
        vultr_token=None,
        active_provider="",
    )
    await safe_answer(callback, "All keys cleared.")
    await _show_settings(callback, state)


@router.callback_query(F.data.startswith("settings:key:"))
async def prompt_key(callback: CallbackQuery, state: FSMContext) -> None:
    provider = callback.data.rsplit(":", 1)[1]
    info = _PROVIDERS.get(provider)
    if not info:
        await safe_answer(callback, "Unknown provider.", show_alert=True)
        return
    label, _, console_hint, target_state = info
    await state.set_state(target_state)
    prompt = (
        f"{label} <b>API Token</b>\n\n"
        f"Paste your {label} API Token below.\n"
        f"Create one at: <code>{console_hint}</code>"
        + _PRIVACY_NOTE
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="✖ Cancel", callback_data="settings")
    await safe_edit(callback.message, prompt, reply_markup=kb.as_markup())
    await state.update_data(prompt_msg_id=callback.message.message_id)
    await safe_answer(callback)


async def _handle_token_input(message: Message, state: FSMContext, provider: str) -> None:
    token = message.text.strip()
    try:
        await message.delete()
    except Exception:
        pass

    label, tok_key, _, _ = _PROVIDERS[provider]
    data = await state.get_data()
    prompt_msg_id = data.get("prompt_msg_id")

    svc = _make_validator(provider, token)
    valid = await svc.validate_token()
    await svc.close()

    if not valid:
        err = f"❌ <b>Invalid token</b>\n\n{label} rejected that API key. Please check it and try again." + _PRIVACY_NOTE
        kb = InlineKeyboardBuilder()
        kb.button(text="🔑 Try Again", callback_data=f"settings:key:{provider}")
        kb.button(text="✖ Cancel", callback_data="settings")
        kb.adjust(1)
        if prompt_msg_id:
            try:
                await message.bot.edit_message_text(err, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb.as_markup())
                return
            except Exception:
                pass
        await message.answer(err, reply_markup=kb.as_markup())
        return

    await state.update_data(**{tok_key: token, "active_provider": provider})
    await state.set_state(None)

    ok_text = (
        f"✅ <b>{label} token saved!</b>\n\n"
        f"You're now using <b>{label}</b>.\n\n"
        "Head back to the menu to manage your servers."
        + _PRIVACY_NOTE
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="← Back to Settings", callback_data="settings")
    kb.button(text="🏠 Menu", callback_data="menu")
    kb.adjust(2)
    if prompt_msg_id:
        try:
            await message.bot.edit_message_text(ok_text, chat_id=message.chat.id, message_id=prompt_msg_id, reply_markup=kb.as_markup())
            return
        except Exception:
            pass
    await message.answer(ok_text, reply_markup=kb.as_markup())


@router.message(UserSettings.enter_linode_token, F.text)
async def receive_linode_token(message: Message, state: FSMContext) -> None:
    await _handle_token_input(message, state, "linode")


@router.message(UserSettings.enter_do_token, F.text)
async def receive_do_token(message: Message, state: FSMContext) -> None:
    await _handle_token_input(message, state, "do")


@router.message(UserSettings.enter_hetzner_token, F.text)
async def receive_hetzner_token(message: Message, state: FSMContext) -> None:
    await _handle_token_input(message, state, "hetzner")


@router.message(UserSettings.enter_vultr_token, F.text)
async def receive_vultr_token(message: Message, state: FSMContext) -> None:
    await _handle_token_input(message, state, "vultr")


# ── SSH Key Management ────────────────────────────────────────────────────────


@router.callback_query(F.data == "settings:sshkeys")
async def settings_sshkeys(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please select and configure an active provider first.", show_alert=True)
        return
    try:
        keys = await cloud.list_ssh_keys()
        await state.update_data(ssh_key_labels={str(k.id): k.label for k in keys})
        lines = [
            f"🗝 <b>Cloud SSH Keys</b>  ·  {cloud.provider_badge}\n",
            "Public SSH keys registered on your active cloud account:\n",
        ]
        builder = InlineKeyboardBuilder()
        builder.button(text="➕ Add New SSH Key", callback_data="sshkey:add:ask")

        if keys:
            for k in keys:
                lines.append(f"• <b>{escape(k.label)}</b> · ID <code>{k.id}</code>")
                builder.button(text=f"🗑 Delete: {k.label[:20]}", callback_data=f"sshkey:del:ask:{k.id}")
        else:
            lines.append("<i>No SSH keys registered yet. You can add one below.</i>")

        builder.button(text="← Back to Settings", callback_data="settings")
        builder.adjust(1)

        await safe_edit(callback.message, "\n".join(lines), reply_markup=builder.as_markup())
    except (LinodeError, Exception) as exc:
        msg = exc.message if isinstance(exc, LinodeError) else str(exc)
        await safe_answer(callback, f"Could not load SSH keys: {msg}", show_alert=True)
    await safe_answer(callback)


@router.callback_query(F.data == "sshkey:add:ask")
async def sshkey_add_ask(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please configure an active provider first.", show_alert=True)
        return
    await state.set_state(SSHKeyState.label)
    await state.update_data(prompt_msg_id=callback.message.message_id)

    builder = InlineKeyboardBuilder()
    builder.button(text="✖ Cancel", callback_data="settings:sshkeys")
    builder.adjust(1)

    await safe_edit(
        callback.message,
        "🗝 <b>Add SSH Public Key</b> (Step 1/2)\n\n"
        "Please type a friendly label for this key (e.g. <code>MacBook Pro</code> or <code>Workstation</code>):",
        reply_markup=builder.as_markup(),
    )
    await safe_answer(callback)


@router.message(SSHKeyState.label)
async def sshkey_label_input(message: Message, state: FSMContext) -> None:
    label = (message.text or "").strip()[:64]
    if not label:
        await message.answer("Please enter a valid key label.")
        return

    data = await state.get_data()
    prompt_msg_id = data.get("prompt_msg_id")

    try:
        await message.delete()
    except Exception:
        pass

    await state.update_data(ssh_label=label)
    await state.set_state(SSHKeyState.ssh_key)

    builder = InlineKeyboardBuilder()
    builder.button(text="✖ Cancel", callback_data="settings:sshkeys")
    builder.adjust(1)

    prompt = (
        f"🗝 <b>Add SSH Public Key</b> (Step 2/2)\n\n"
        f"Label: <b>{escape(label)}</b>\n\n"
        "Now paste your public SSH key.\n"
        "It should start with <code>ssh-rsa</code>, <code>ssh-ed25519</code>, or <code>ecdsa-</code>:"
    )

    if prompt_msg_id:
        try:
            await message.bot.edit_message_text(
                text=prompt,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=builder.as_markup(),
            )
            return
        except Exception:
            pass
    await message.answer(prompt, reply_markup=builder.as_markup())


@router.message(SSHKeyState.ssh_key)
async def sshkey_value_input(message: Message, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await message.answer("⚙️ Please configure an active provider first.")
        return

    key_text = (message.text or "").strip()
    data = await state.get_data()
    label = data.get("ssh_label", "SSH Key")
    prompt_msg_id = data.get("prompt_msg_id")

    try:
        await message.delete()
    except Exception:
        pass

    valid_prefixes = ("ssh-rsa", "ssh-ed25519", "ecdsa-sha2", "ssh-dss")
    if not any(key_text.startswith(p) for p in valid_prefixes):
        builder = InlineKeyboardBuilder()
        builder.button(text="✖ Cancel", callback_data="settings:sshkeys")
        err_msg = (
            "❌ <b>Invalid public key format</b>\n\n"
            "Public SSH keys typically begin with <code>ssh-ed25519</code> or <code>ssh-rsa</code>.\n"
            "Please paste a valid public key."
        )
        if prompt_msg_id:
            try:
                await message.bot.edit_message_text(
                    text=err_msg,
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=builder.as_markup(),
                )
                return
            except Exception:
                pass
        await message.answer(err_msg, reply_markup=builder.as_markup())
        return

    try:
        new_key = await cloud.add_ssh_key(label, key_text)
        builder = InlineKeyboardBuilder()
        builder.button(text="🗝 View SSH Keys", callback_data="settings:sshkeys")
        builder.button(text="⚙️ Settings", callback_data="settings")
        builder.adjust(1, 1)

        ok_text = (
            f"✅ <b>SSH Key Added!</b>\n\n"
            f"🏷 Label: <b>{escape(new_key.label)}</b>\n"
            f"ID: <code>{new_key.id}</code>\n\n"
            f"<i>This key is now saved to your cloud account and will be available when deploying servers.</i>"
        )
        if prompt_msg_id:
            try:
                await message.bot.edit_message_text(
                    text=ok_text,
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=builder.as_markup(),
                )
                return
            except Exception:
                pass
        await message.answer(ok_text, reply_markup=builder.as_markup())
    except (LinodeError, Exception) as exc:
        msg = exc.message if isinstance(exc, LinodeError) else str(exc)
        await message.answer(f"❌ Failed to add SSH key: {msg}", reply_markup=menu_keyboard())
    finally:
        await safe_clear(state)


@router.callback_query(F.data.startswith("sshkey:del:ask:"))
async def sshkey_del_ask(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please configure an active provider first.", show_alert=True)
        return
    raw_id = callback.data.rsplit(":", 1)[1]
    labels = (await state.get_data()).get("ssh_key_labels", {})
    label = labels.get(raw_id, f"Key #{raw_id}")

    builder = InlineKeyboardBuilder()
    builder.button(text="🗑 Yes, Delete Key", callback_data=f"sshkey:del:do:{raw_id}")
    builder.button(text="✖ Cancel", callback_data="settings:sshkeys")
    builder.adjust(1, 1)

    await safe_edit(
        callback.message,
        f"⚠️ <b>Delete SSH Key?</b>\n\n"
        f"Are you sure you want to remove <b>{escape(label)}</b> (ID <code>{escape(raw_id)}</code>) from your cloud account?\n"
        f"Existing servers with this key will not be affected, but future servers will not receive it.",
        reply_markup=builder.as_markup(),
    )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("sshkey:del:do:"))
async def sshkey_del_do(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please configure an active provider first.", show_alert=True)
        return
    key_id = callback.data.rsplit(":", 1)[1]
    try:
        await cloud.delete_ssh_key(key_id)
        await safe_answer(callback, "✅ SSH key removed.")
        await settings_sshkeys(callback, state, cloud)
    except (LinodeError, Exception) as exc:
        msg = exc.message if isinstance(exc, LinodeError) else str(exc)
        await safe_answer(callback, f"Failed to delete key: {msg}", show_alert=True)
