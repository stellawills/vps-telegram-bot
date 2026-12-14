"""Quick Deploy Templates: save favorite server specs and deploy in 2 taps (hostname + password)."""

from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.keyboards.common import menu_keyboard
from bot.repositories import SQLiteRepository
from bot.services.background import monitor_vps_boot, start_background_task
from bot.services.base import CloudService
from bot.services.errors import LinodeError
from bot.states import Provisioning, TemplateState
from bot.utils.telegram import safe_answer, safe_clear, safe_edit, update_prompt
from bot.utils.text import valid_hostname

router = Router(name="templates")
_IN_FLIGHT_TEMPLATE_DEPLOYS: set[int] = set()


async def _show_templates(
    target: CallbackQuery | Message, cloud: CloudService, repository: SQLiteRepository, user_id: int
) -> None:
    templates = await repository.list_templates(user_id, provider=cloud.provider_key)
    builder = InlineKeyboardBuilder()

    if templates:
        text = (
            f"⚡ <b>Quick Deploy Templates</b>  ·  {cloud.provider_badge}\n\n"
            f"Saved presets for fast 2-tap VPS deployment (never stores passwords):\n"
        )
        for tpl in templates[:15]:
            builder.button(
                text=f"⚡ {tpl['name'][:36]} ({tpl['region']})",
                callback_data=f"tpl:view:{tpl['id']}",
            )
    else:
        text = (
            f"⚡ <b>Quick Deploy Templates</b>  ·  {cloud.provider_badge}\n\n"
            "<i>No saved templates for this cloud yet.</i>\n\n"
            "Configure a VPS via <b>＋ Create VPS</b> and tap <b>⭐ Save as Template</b> on the Review screen!"
        )

    builder.button(text="＋ Create VPS", callback_data="create")
    builder.button(text="← Menu", callback_data="menu")
    builder.adjust(1)

    if isinstance(target, CallbackQuery):
        await safe_edit(target.message, text, reply_markup=builder.as_markup())
    else:
        await target.answer(text, reply_markup=builder.as_markup())


@router.message(Command("templates"))
async def templates_cmd(
    message: Message, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await message.answer("⚙️ Please add your API key in /settings first.")
        return
    await safe_clear(state)
    await _show_templates(message, cloud, repository, message.from_user.id)


@router.callback_query(F.data == "templates")
async def templates_cb(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    await safe_clear(state)
    await _show_templates(callback, cloud, repository, callback.from_user.id)
    await safe_answer(callback)


# ── Save current provisioning review as a template ────────────────────────────


@router.callback_query(Provisioning.review, F.data == "provision:savetpl")
async def save_tpl_ask(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    await state.set_state(TemplateState.save_name)
    await state.update_data(prompt_msg_id=callback.message.message_id)
    kb = InlineKeyboardBuilder()
    kb.button(text="✖ Cancel", callback_data="provback:review")
    await safe_edit(
        callback.message,
        "⭐ <b>Save Deploy Template</b>\n\n"
        "Give this configuration a short name (e.g. <code>Ubuntu EU Nanode</code>).\n"
        "<i>Your root password is NOT saved in templates.</i>",
        reply_markup=kb.as_markup(),
    )
    await safe_answer(callback)


@router.message(TemplateState.save_name, F.text)
async def save_tpl_name(
    message: Message, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await message.answer("⚙️ Please add your API key in Settings first.")
        return
    name = message.text.strip()[:40]
    if not name:
        cancel_kb = InlineKeyboardBuilder()
        cancel_kb.button(text="✖ Cancel", callback_data="provback:review")
        await update_prompt(
            message,
            state,
            "⚠️ Please enter a valid template name.",
            reply_markup=cancel_kb.as_markup(),
        )
        return

    data = await state.get_data()
    if "region" not in data or "image" not in data or "plan" not in data:
        await safe_clear(state)
        await message.answer("Session expired. Please start Create VPS again.", reply_markup=menu_keyboard())
        return

    await repository.save_template(
        telegram_id=message.from_user.id,
        name=name,
        provider=cloud.provider_key,
        region=data["region"],
        image=data["image"],
        plan=data["plan"],
        backups_enabled=bool(data.get("backups_enabled")),
        private_ip=bool(data.get("private_ip")),
        firewall_id=data.get("firewall_id"),
        ssh_key_id=data.get("ssh_key_id"),
        tags=data.get("tags") or [],
    )
    # Return user right back to Provisioning.review so they can still deploy immediately!
    await state.set_state(Provisioning.review)
    kb = InlineKeyboardBuilder()
    kb.button(text="🚀 Confirm & Create Now", callback_data="provision:confirm")
    kb.button(text="⚡ View Templates", callback_data="templates")
    kb.button(text="🏠 Menu", callback_data="menu")
    kb.adjust(1)
    await update_prompt(
        message,
        state,
        f"⭐ <b>Template saved!</b>\n\n"
        f"Name: <b>{escape(name)}</b>\n"
        f"🌍 {escape(data['region'])} · 🖼 {escape(data['image'])} · 🗂 {escape(data['plan'])}\n\n"
        "You can deploy this VPS now or reuse the template anytime from <b>⚡ Templates</b>.",
        reply_markup=kb.as_markup(),
    )


# ── View, Delete & Quick-Deploy a saved template ──────────────────────────────


@router.callback_query(F.data.startswith("tpl:view:"))
async def tpl_view(
    callback: CallbackQuery, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    tpl_id = int(callback.data.rsplit(":", 1)[1])
    tpl = await repository.get_template(callback.from_user.id, tpl_id)
    if not tpl:
        await safe_answer(callback, "Template not found.", show_alert=True)
        return

    tags = ", ".join(escape(t) for t in tpl["tags"]) or "None"
    backups = "✅ Enabled" if tpl["backups_enabled"] else "❌ Disabled"
    private = "✅ Yes" if tpl["private_ip"] else "❌ No"

    text = (
        f"⚡ <b>Template: {escape(tpl['name'])}</b>\n\n"
        f"🌍 Region:     <code>{escape(tpl['region'])}</code>\n"
        f"🖼 Image:      <code>{escape(tpl['image'])}</code>\n"
        f"🗂 Plan:       <code>{escape(tpl['plan'])}</code>\n"
        f"💾 Backups:    {backups}\n"
        f"🔒 Private IP: {private}\n"
        f"🛡 Firewall:   <code>{escape(tpl['firewall_id'] or 'None')}</code>\n"
        f"🗝 SSH key:    <code>{escape(tpl['ssh_key_id'] or 'None')}</code>\n"
        f"🏷 Tags:       {tags}"
    )
    kb = InlineKeyboardBuilder()
    kb.button(text="🚀 Quick Deploy", callback_data=f"tpl:deploy:{tpl_id}")
    kb.row(
        InlineKeyboardButton(text="🗑 Delete", callback_data=f"tpl:del:{tpl_id}"),
        InlineKeyboardButton(text="← Templates", callback_data="templates"),
    )
    await safe_edit(callback.message, text, reply_markup=kb.as_markup())
    await safe_answer(callback)


@router.callback_query(F.data.startswith("tpl:del:"))
async def tpl_delete(
    callback: CallbackQuery, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    tpl_id = int(callback.data.rsplit(":", 1)[1])
    await repository.delete_template(callback.from_user.id, tpl_id)
    await safe_answer(callback, "🗑 Template deleted.")
    await _show_templates(callback, cloud, repository, callback.from_user.id)


@router.callback_query(F.data.startswith("tpl:deploy:"))
async def tpl_deploy_start(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    tpl_id = int(callback.data.rsplit(":", 1)[1])
    tpl = await repository.get_template(callback.from_user.id, tpl_id)
    if not tpl:
        await safe_answer(callback, "Template not found.", show_alert=True)
        return
    if tpl["provider"] != cloud.provider_key:
        await safe_answer(callback, "Switch to this template's cloud provider first.", show_alert=True)
        return

    await safe_clear(state)
    await state.set_state(TemplateState.deploy_hostname)
    await state.update_data(deploy_tpl_id=tpl_id, prompt_msg_id=callback.message.message_id)

    kb = InlineKeyboardBuilder()
    kb.button(text="✖ Cancel", callback_data="templates")
    await safe_edit(
        callback.message,
        f"⚡ <b>Quick Deploy: {escape(tpl['name'])}</b> (Step 1/2)\n\n"
        "🏷 Enter a hostname (letters, numbers, and hyphens only):",
        reply_markup=kb.as_markup(),
    )
    await safe_answer(callback)


@router.message(TemplateState.deploy_hostname, F.text)
async def tpl_deploy_hostname(message: Message, state: FSMContext) -> None:
    hostname = message.text.strip().lower()
    kb = InlineKeyboardBuilder()
    kb.button(text="✖ Cancel", callback_data="templates")
    if not valid_hostname(hostname):
        await update_prompt(
            message,
            state,
            "⚠️ Invalid hostname. Use letters, numbers, and hyphens only (up to 63 chars).",
            reply_markup=kb.as_markup(),
        )
        return
    await state.update_data(deploy_hostname=hostname)
    await state.set_state(TemplateState.deploy_password)
    await update_prompt(
        message,
        state,
        f"⚡ <b>Quick Deploy</b> (Step 2/2)\n\n"
        f"🏷 Hostname: <b>{escape(hostname)}</b>\n\n"
        "🔑 Enter a root password (at least 12 characters). <i>Deleted immediately &amp; never stored.</i>",
        reply_markup=kb.as_markup(),
    )


@router.message(TemplateState.deploy_password, F.text)
async def tpl_deploy_password(
    message: Message, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await message.answer("⚙️ Please add your API key in Settings first.")
        return

    root_pass = message.text
    kb = InlineKeyboardBuilder()
    kb.button(text="✖ Cancel", callback_data="templates")
    if len(root_pass) < 12:
        await update_prompt(
            message,
            state,
            "⚠️ Use at least 12 characters for the root password.",
            reply_markup=kb.as_markup(),
        )
        return

    user_id = message.from_user.id
    if user_id in _IN_FLIGHT_TEMPLATE_DEPLOYS:
        return
    _IN_FLIGHT_TEMPLATE_DEPLOYS.add(user_id)

    data = await state.get_data()
    tpl_id = data.get("deploy_tpl_id")
    hostname = data.get("deploy_hostname", "vps")
    prompt_msg_id = data.get("prompt_msg_id")
    await safe_clear(state)

    try:
        await message.delete()
    except Exception:
        pass

    payload: dict = {}
    try:
        if tpl_id is None:
            await message.answer("❌ Session expired. Please pick a template again.", reply_markup=menu_keyboard())
            return
        tpl = await repository.get_template(user_id, int(tpl_id))
        if not tpl:
            await message.answer("❌ Template no longer exists.", reply_markup=menu_keyboard())
            return

        payload = {
            "region": tpl["region"],
            "image": tpl["image"],
            "type": tpl["plan"],
            "label": hostname,
            "root_pass": root_pass,
            "backups_enabled": tpl["backups_enabled"],
            "private_ip": tpl["private_ip"],
            "tags": tpl["tags"],
        }

        if tpl.get("ssh_key_id"):
            raw_kid = str(tpl["ssh_key_id"])
            kid: int | str = int(raw_kid) if raw_kid.isdigit() else raw_kid
            payload["ssh_key_ids"] = [kid]
            keys = await cloud.list_ssh_keys()
            matched = next((k for k in keys if str(k.id) == raw_kid), None)
            if matched:
                payload["authorized_keys"] = [matched.ssh_key]

        instance = await cloud.create_instance(payload)
        has_firewall = bool(tpl.get("firewall_id"))
        fw_warning = ""
        fw_attached = False
        if has_firewall:
            raw_fw = str(tpl["firewall_id"])
            fw_id: int | str = int(raw_fw) if raw_fw.isdigit() else raw_fw
            try:
                await cloud.attach_firewall(fw_id, instance.id)
                fw_attached = True
            except LinodeError as fw_exc:
                fw_warning = f"⚠️ Firewall not attached ({escape(fw_exc.message)})\n"

        await repository.record_server(user_id, instance.id, instance.label)
        await repository.save_last_choices(user_id, tpl["region"], tpl["image"])
        await repository.log_action(
            user_id, cloud.provider_key, "template_deploy", instance.label, f"{tpl['name']} ({tpl['region']})"
        )

        public_ip = instance.ipv4[0] if instance.ipv4 else "Pending"
        nav_kb = InlineKeyboardBuilder()
        nav_kb.row(
            InlineKeyboardButton(text="🖥 My Servers", callback_data="servers:1"),
            InlineKeyboardButton(text="🏠 Menu", callback_data="menu"),
        )
        text = (
            f"⚡ <b>Quick Deploy launched!</b>\n\n"
            f"🏷 <b>{escape(instance.label)}</b> · ID <code>{instance.id}</code>\n"
            f"🌍 {escape(instance.region)}\n"
            f"🌐 IPv4: <code>{escape(public_ip)}</code>\n"
            f"{fw_warning}"
            f"⏳ Booting in background…\n\n"
            f"<i>We'll notify you here the second it's live and ready for SSH.</i>"
        )
        target_msg_id = prompt_msg_id
        if prompt_msg_id:
            try:
                await message.bot.edit_message_text(
                    text=text,
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=nav_kb.as_markup(),
                )
            except Exception:
                sent = await message.answer(text, reply_markup=nav_kb.as_markup())
                target_msg_id = sent.message_id
        else:
            sent = await message.answer(text, reply_markup=nav_kb.as_markup())
            target_msg_id = sent.message_id

        start_background_task(
            monitor_vps_boot(
                bot=message.bot,
                chat_id=message.chat.id,
                message_id=target_msg_id,
                cloud=cloud,
                instance_id=instance.id,
                label=instance.label,
                region=instance.region,
                has_firewall=fw_attached,
            )
        )
    except LinodeError as exc:
        await message.answer(f"❌ <b>Quick Deploy failed</b>\n\n{escape(exc.message)}", reply_markup=menu_keyboard())
    finally:
        payload["root_pass"] = None
        _IN_FLIGHT_TEMPLATE_DEPLOYS.discard(user_id)
