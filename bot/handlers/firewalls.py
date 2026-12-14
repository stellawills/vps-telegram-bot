"""Full firewall management: inspect rules, create 1-tap presets, attach/detach servers, and delete."""

from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.keyboards.common import menu_keyboard
from bot.models import Firewall
from bot.repositories import SQLiteRepository
from bot.services.base import CloudService
from bot.services.errors import LinodeError
from bot.states import FirewallCreateState
from bot.utils.telegram import safe_answer, safe_clear, safe_edit, update_prompt

router = Router(name="firewalls")

_PRESET_LABELS = {
    "web": "🌐 Web Server (SSH 22 + HTTP 80 + HTTPS 443)",
    "ssh": "🔒 SSH Only (Port 22)",
    "strict": "🧱 Strict (Block all inbound)",
}


def _parse_id(raw: str) -> int | str:
    return int(raw) if raw.isdigit() else raw


def _format_firewall(fw: Firewall) -> str:
    lines = [
        f"🛡 <b>{escape(fw.label)}</b>",
        f"ID: <code>{escape(str(fw.id))}</code> · Status: <b>{escape(fw.status or 'active')}</b>",
        f"Policy: Inbound <code>{escape(fw.inbound_policy)}</code> · Outbound <code>{escape(fw.outbound_policy)}</code>",
        f"Attached servers: <b>{len(fw.attached_ids)}</b>\n",
    ]
    if fw.inbound:
        lines.append("<b>Inbound Rules:</b>")
        for r in fw.inbound[:10]:
            proto = escape(str(r.get("protocol", "TCP")))
            ports = escape(str(r.get("ports") or "all"))
            action = escape(str(r.get("action", "ACCEPT")))
            lbl = f" — {escape(str(r['label']))}" if r.get("label") else ""
            lines.append(f"  • {action} {proto} port <code>{ports}</code>{lbl}")
    else:
        lines.append("<i>No inbound allow rules (all inbound blocked).</i>")
    return "\n".join(lines)


async def _show_firewalls(target: CallbackQuery | Message, cloud: CloudService) -> None:
    fws = await cloud.list_firewalls()
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Create Preset Firewall", callback_data="fw:create:presets")

    if fws:
        text = (
            f"🛡 <b>Firewalls</b>  ·  {cloud.provider_badge}\n\n"
            f"Found <b>{len(fws)}</b> firewall(s). Choose one to inspect or attach:"
        )
        for fw in fws[:15]:
            count_suffix = f" ({len(fw.attached_ids)})" if fw.attached_ids else ""
            builder.button(text=f"🛡 {fw.label[:42]}{count_suffix}", callback_data=f"fw:view:{fw.id}")
    else:
        text = (
            f"🛡 <b>Firewalls</b>  ·  {cloud.provider_badge}\n\n"
            "<i>No firewalls found. Create one in seconds with a preset below!</i>"
        )

    builder.button(text="← Menu", callback_data="menu")
    builder.adjust(1)

    if isinstance(target, CallbackQuery):
        await safe_edit(target.message, text, reply_markup=builder.as_markup())
    else:
        await target.answer(text, reply_markup=builder.as_markup())


@router.message(Command("firewalls"))
async def firewalls_cmd(message: Message, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await message.answer("⚙️ Please add your API key in /settings first.")
        return
    await safe_clear(state)
    try:
        await _show_firewalls(message, cloud)
    except LinodeError as exc:
        await message.answer(f"⚠️ Could not load firewalls: {exc.message}", reply_markup=menu_keyboard())


@router.callback_query(F.data == "firewalls")
async def firewalls_cb(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    await safe_clear(state)
    try:
        await _show_firewalls(callback, cloud)
    except LinodeError as exc:
        await safe_edit(callback.message, f"⚠️ Could not load firewalls: {exc.message}", reply_markup=menu_keyboard())
    await safe_answer(callback)


@router.callback_query(F.data.startswith("fw:view:"))
async def fw_view(callback: CallbackQuery, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    fw_id = _parse_id(callback.data.split(":", 2)[2])
    try:
        fw = await cloud.get_firewall(fw_id)
        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(text="🔗 Attach Server", callback_data=f"fw:attachlist:{fw.id}"),
            InlineKeyboardButton(text="🔓 Detach Server", callback_data=f"fw:detachlist:{fw.id}"),
        )
        builder.row(
            InlineKeyboardButton(text="🗑 Delete Firewall", callback_data=f"fw:del:ask:{fw.id}"),
            InlineKeyboardButton(text="← Firewalls", callback_data="firewalls"),
        )
        await safe_edit(callback.message, _format_firewall(fw), reply_markup=builder.as_markup())
    except LinodeError as exc:
        await safe_answer(callback, exc.message, show_alert=True)
    await safe_answer(callback)


@router.callback_query(F.data == "fw:create:presets")
async def fw_create_presets(callback: CallbackQuery, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    builder = InlineKeyboardBuilder()
    for preset_key, label in _PRESET_LABELS.items():
        builder.button(text=label, callback_data=f"fw:preset:{preset_key}")
    builder.button(text="← Firewalls", callback_data="firewalls")
    builder.adjust(1)

    await safe_edit(
        callback.message,
        "🛡 <b>Create Firewall Preset</b>\n\n"
        "Choose a rule template to deploy:",
        reply_markup=builder.as_markup(),
    )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("fw:preset:"))
async def fw_preset_pick(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    preset = callback.data.rsplit(":", 1)[1]
    if preset not in _PRESET_LABELS:
        await safe_answer(callback, "Invalid preset.", show_alert=True)
        return
    await state.set_state(FirewallCreateState.name)
    await state.update_data(fw_preset=preset, prompt_msg_id=callback.message.message_id)
    builder = InlineKeyboardBuilder()
    builder.button(text="✖ Cancel", callback_data="firewalls")
    await safe_edit(
        callback.message,
        f"🛡 <b>Name Your Firewall</b>\n\n"
        f"Preset: <b>{_PRESET_LABELS[preset]}</b>\n\n"
        "Type a short name (letters, numbers, hyphens — e.g. <code>prod-web-fw</code>):",
        reply_markup=builder.as_markup(),
    )
    await safe_answer(callback)


@router.message(FirewallCreateState.name, F.text)
async def fw_create_name_input(
    message: Message, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await message.answer("⚙️ Please add your API key in Settings first.")
        return
    data = await state.get_data()
    preset = data.get("fw_preset", "web")
    name = message.text.strip()[:32]
    if not name:
        cancel_kb = InlineKeyboardBuilder()
        cancel_kb.button(text="✖ Cancel", callback_data="firewalls")
        await update_prompt(
            message,
            state,
            "⚠️ Please enter a valid firewall name.",
            reply_markup=cancel_kb.as_markup(),
        )
        return

    try:
        fw = await cloud.create_firewall(name, preset)
        await repository.log_action(message.from_user.id, cloud.provider_key, "firewall_create", fw.label, preset)
        builder = InlineKeyboardBuilder()
        builder.button(text="🔗 Attach to a Server", callback_data=f"fw:attachlist:{fw.id}")
        builder.button(text="🛡 All Firewalls", callback_data="firewalls")
        builder.adjust(1)
        await update_prompt(
            message,
            state,
            f"✅ <b>Firewall created!</b>\n\n{_format_firewall(fw)}",
            reply_markup=builder.as_markup(),
        )
    except LinodeError as exc:
        builder = InlineKeyboardBuilder()
        builder.button(text="← Firewalls", callback_data="firewalls")
        await update_prompt(
            message,
            state,
            f"❌ <b>Could not create firewall</b>\n\n{escape(exc.message)}",
            reply_markup=builder.as_markup(),
        )
    finally:
        await safe_clear(state)


@router.callback_query(F.data.startswith("fw:attachlist:"))
async def fw_attach_list(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    fw_id = callback.data.split(":", 2)[2]
    try:
        instances = await cloud.list_instances()
        # Store mapping in FSM so callback_data stays short even with UUIDs
        await state.update_data(fw_target_id=fw_id, fw_server_ids=[str(i.id) for i in instances])
        builder = InlineKeyboardBuilder()
        for idx, inst in enumerate(instances[:15]):
            builder.button(text=f"🖥 {inst.label[:45]}", callback_data=f"fw:attachdo:{idx}")
        builder.button(text="← Back", callback_data=f"fw:view:{fw_id}")
        builder.adjust(1)
        text = (
            "🔗 <b>Attach Firewall to Server</b>\n\nChoose a server:"
            if instances
            else "🔗 <b>Attach Firewall</b>\n\n<i>No servers available to attach.</i>"
        )
        await safe_edit(callback.message, text, reply_markup=builder.as_markup())
    except LinodeError as exc:
        await safe_answer(callback, exc.message, show_alert=True)
    await safe_answer(callback)


@router.callback_query(F.data.startswith("fw:attachdo:"))
async def fw_attach_do(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    idx = int(callback.data.rsplit(":", 1)[1])
    data = await state.get_data()
    fw_id = data.get("fw_target_id")
    server_ids = data.get("fw_server_ids", [])
    if not fw_id or idx >= len(server_ids):
        await safe_answer(callback, "Selection expired. Please try again.", show_alert=True)
        return
    inst_id = _parse_id(server_ids[idx])
    try:
        await cloud.attach_firewall(_parse_id(str(fw_id)), inst_id)
        await repository.log_action(callback.from_user.id, cloud.provider_key, "firewall_attach", str(fw_id), str(inst_id))
        await safe_answer(callback, "✅ Firewall attached!")
        fw = await cloud.get_firewall(_parse_id(str(fw_id)))
        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(text="🔗 Attach Server", callback_data=f"fw:attachlist:{fw.id}"),
            InlineKeyboardButton(text="🔓 Detach Server", callback_data=f"fw:detachlist:{fw.id}"),
        )
        builder.row(
            InlineKeyboardButton(text="🗑 Delete Firewall", callback_data=f"fw:del:ask:{fw.id}"),
            InlineKeyboardButton(text="← Firewalls", callback_data="firewalls"),
        )
        await safe_edit(callback.message, _format_firewall(fw), reply_markup=builder.as_markup())
    except LinodeError as exc:
        await safe_answer(callback, exc.message, show_alert=True)


@router.callback_query(F.data.startswith("fw:detachlist:"))
async def fw_detach_list(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    fw_id = callback.data.split(":", 2)[2]
    try:
        fw = await cloud.get_firewall(_parse_id(fw_id))
        instances = await cloud.list_instances()
        attached_set = {str(x) for x in fw.attached_ids}
        # If provider doesn't report attached_ids (e.g. Vultr), show all instances
        candidates = [i for i in instances if str(i.id) in attached_set] if attached_set else instances
        await state.update_data(fw_target_id=fw_id, fw_server_ids=[str(i.id) for i in candidates])
        builder = InlineKeyboardBuilder()
        for idx, inst in enumerate(candidates[:15]):
            builder.button(text=f"🔓 {inst.label[:45]}", callback_data=f"fw:detachdo:{idx}")
        builder.button(text="← Back", callback_data=f"fw:view:{fw_id}")
        builder.adjust(1)
        text = (
            "🔓 <b>Detach Firewall from Server</b>\n\nChoose a server to detach:"
            if candidates
            else "🔓 <b>Detach Firewall</b>\n\n<i>No servers are currently attached to this firewall.</i>"
        )
        await safe_edit(callback.message, text, reply_markup=builder.as_markup())
    except LinodeError as exc:
        await safe_answer(callback, exc.message, show_alert=True)
    await safe_answer(callback)


@router.callback_query(F.data.startswith("fw:detachdo:"))
async def fw_detach_do(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    idx = int(callback.data.rsplit(":", 1)[1])
    data = await state.get_data()
    fw_id = data.get("fw_target_id")
    server_ids = data.get("fw_server_ids", [])
    if not fw_id or idx >= len(server_ids):
        await safe_answer(callback, "Selection expired. Please try again.", show_alert=True)
        return
    inst_id = _parse_id(server_ids[idx])
    try:
        await cloud.detach_firewall(_parse_id(str(fw_id)), inst_id)
        await repository.log_action(callback.from_user.id, cloud.provider_key, "firewall_detach", str(fw_id), str(inst_id))
        await safe_answer(callback, "✅ Firewall detached!")
        fw = await cloud.get_firewall(_parse_id(str(fw_id)))
        builder = InlineKeyboardBuilder()
        builder.row(
            InlineKeyboardButton(text="🔗 Attach Server", callback_data=f"fw:attachlist:{fw.id}"),
            InlineKeyboardButton(text="🔓 Detach Server", callback_data=f"fw:detachlist:{fw.id}"),
        )
        builder.row(
            InlineKeyboardButton(text="🗑 Delete Firewall", callback_data=f"fw:del:ask:{fw.id}"),
            InlineKeyboardButton(text="← Firewalls", callback_data="firewalls"),
        )
        await safe_edit(callback.message, _format_firewall(fw), reply_markup=builder.as_markup())
    except LinodeError as exc:
        await safe_answer(callback, exc.message, show_alert=True)


@router.callback_query(F.data.startswith("fw:del:ask:"))
async def fw_del_ask(callback: CallbackQuery, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    fw_id = callback.data.split(":", 3)[3]
    builder = InlineKeyboardBuilder()
    builder.button(text="🗑 Yes, Delete Firewall", callback_data=f"fw:del:do:{fw_id}")
    builder.button(text="✖ Cancel", callback_data=f"fw:view:{fw_id}")
    builder.adjust(1)
    await safe_edit(
        callback.message,
        f"⚠️ <b>Delete Firewall?</b>\n\n"
        f"Firewall <code>{escape(fw_id)}</code> will be permanently removed and detached from any servers.",
        reply_markup=builder.as_markup(),
    )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("fw:del:do:"))
async def fw_del_do(
    callback: CallbackQuery, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    fw_id = callback.data.split(":", 3)[3]
    try:
        await cloud.delete_firewall(_parse_id(fw_id))
        await repository.log_action(callback.from_user.id, cloud.provider_key, "firewall_delete", fw_id)
        await safe_answer(callback, "🗑 Firewall deleted.")
        await _show_firewalls(callback, cloud)
    except LinodeError as exc:
        await safe_answer(callback, exc.message, show_alert=True)
