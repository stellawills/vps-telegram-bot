"""Instance inventory, search/filter, cost summary, safe actions, password reset, rebuild, rename & snapshots."""

from html import escape
from math import ceil

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.keyboards.common import menu_keyboard, nav_keyboard
from bot.keyboards.selection import paginated_keyboard
from bot.models import Instance
from bot.repositories import SQLiteRepository
from bot.services.background import monitor_vps_rebuild, start_background_task
from bot.services.base import CloudService
from bot.services.errors import LinodeError
from bot.states import Rebuild, RenameState, ResetPasswordState, ServerSearchState, SnapshotState
from bot.utils.cost import estimate_monthly_cost
from bot.utils.telegram import safe_answer, safe_clear, safe_edit, update_prompt
from bot.utils.text import country_flag, instance_text, plan_label, status_emoji, valid_hostname

router = Router(name="servers")
PAGE_SIZE = 7
_IN_FLIGHT_REBUILDS: set[tuple[int, str]] = set()


def _parse_id(raw: str) -> int | str:
    """Parse numeric cloud instance IDs as int, preserving UUID strings (e.g. Vultr)."""
    return int(raw) if raw.isdigit() else raw


def _filter_instances(
    instances: list[Instance], status_filter: str = "all", query: str = ""
) -> list[Instance]:
    result = instances
    if status_filter == "running":
        result = [i for i in result if i.status == "running"]
    elif status_filter == "offline":
        result = [i for i in result if i.status in {"offline", "stopped"}]
    q = query.strip().lower()
    if q:
        result = [
            i
            for i in result
            if q in i.label.lower()
            or q in i.region.lower()
            or any(q in t.lower() for t in (i.tags or []))
            or any(q in ip for ip in (i.ipv4 or []))
        ]
    return result


async def _render_server_list(
    target: CallbackQuery | Message,
    state: FSMContext,
    cloud: CloudService,
    page: int = 1,
) -> None:
    fsm = await state.get_data()
    status_filter = fsm.get("server_filter", "all")
    search_query = fsm.get("server_search", "")

    instances = await cloud.list_instances()
    cost = await estimate_monthly_cost(cloud, instances)
    filtered = _filter_instances(instances, status_filter, search_query)

    cost_line = ""
    if cost and cost.instance_count > 0:
        cost_line = f"💸 Est. <code>${cost.total_monthly:.2f}/mo</code> · {cost.running_count}/{cost.instance_count} running\n"

    filter_note = ""
    if status_filter != "all" or search_query:
        parts = []
        if status_filter != "all":
            parts.append(f"status: <b>{status_filter}</b>")
        if search_query:
            parts.append(f"search: <code>{escape(search_query)}</code>")
        filter_note = f"🔍 Filter: {', '.join(parts)} ({len(filtered)}/{len(instances)})\n"

    builder = InlineKeyboardBuilder()

    # Filter & search bar (only show when user has servers)
    if instances:
        all_lbl = "• All •" if status_filter == "all" else "All"
        run_lbl = "• 🟢 On •" if status_filter == "running" else "🟢 On"
        off_lbl = "• 🔴 Off •" if status_filter == "offline" else "🔴 Off"
        search_lbl = "✖ Clear" if search_query else "🔍 Search"
        search_cb = "serverfilter:clearsearch" if search_query else "serverfilter:search"
        builder.row(
            InlineKeyboardButton(text=all_lbl, callback_data="serverfilter:status:all"),
            InlineKeyboardButton(text=run_lbl, callback_data="serverfilter:status:running"),
            InlineKeyboardButton(text=off_lbl, callback_data="serverfilter:status:offline"),
            InlineKeyboardButton(text=search_lbl, callback_data=search_cb),
        )

    if filtered:
        regions = await cloud.list_regions()
        region_countries = {r.id: r.country for r in regions}

        pages = max(1, ceil(len(filtered) / PAGE_SIZE))
        page = min(max(1, page), pages)
        chunk = filtered[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]

        title = (
            f"🖥 <b>My Servers</b>  ·  {cloud.provider_badge}\n"
            f"{cost_line}{filter_note}\n"
            "Choose a server to manage."
        )
        for item in chunk:
            lbl = f"{status_emoji(item.status)} {country_flag(region_countries.get(item.region, ''))} {item.label}"
            builder.row(InlineKeyboardButton(text=lbl[:60], callback_data=f"server:pick:{item.id}"))

        if pages > 1:
            nav = []
            if page > 1:
                nav.append(InlineKeyboardButton(text="‹", callback_data=f"server:page:{page - 1}"))
            nav.append(InlineKeyboardButton(text=f"{page}/{pages}", callback_data="noop"))
            if page < pages:
                nav.append(InlineKeyboardButton(text="›", callback_data=f"server:page:{page + 1}"))
            builder.row(*nav)
    else:
        if instances:
            title = (
                f"🖥 <b>My Servers</b>  ·  {cloud.provider_badge}\n"
                f"{cost_line}{filter_note}\n"
                "<i>No servers match your current filter.</i>"
            )
        else:
            title = (
                f"🖥 <b>My Servers</b>  ·  {cloud.provider_badge}\n\n"
                "No servers found. Create one to get started!"
            )

    builder.row(
        InlineKeyboardButton(text="← Menu", callback_data="menu"),
        InlineKeyboardButton(text="↻ Refresh", callback_data="servers:1"),
    )

    if isinstance(target, CallbackQuery):
        await safe_edit(target.message, title, reply_markup=builder.as_markup())
    else:
        await target.answer(title, reply_markup=builder.as_markup())


@router.message(Command("servers"))
async def servers_cmd(message: Message, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await message.answer("⚙️ Please add your API key in /settings first.")
        return
    await safe_clear(state)
    try:
        await _render_server_list(message, state, cloud, page=1)
    except LinodeError as exc:
        await message.answer(f"⚠️ <b>Could not load servers</b>\n\n{exc.message}", reply_markup=menu_keyboard())


@router.callback_query(F.data.startswith("servers:"))
async def servers(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    try:
        await _render_server_list(callback, state, cloud, int(callback.data.rsplit(":", 1)[1]))
    except LinodeError as exc:
        await safe_edit(
            callback.message,
            f"⚠️ <b>Could not load servers</b>\n\n{exc.message}",
            reply_markup=menu_keyboard(),
        )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("serverfilter:"))
async def server_filter(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    parts = callback.data.split(":")
    action = parts[1]
    if action == "status" and len(parts) >= 3:
        await state.update_data(server_filter=parts[2])
        await _render_server_list(callback, state, cloud, page=1)
    elif action == "clearsearch":
        await state.update_data(server_search="")
        await _render_server_list(callback, state, cloud, page=1)
    elif action == "search":
        await state.set_state(ServerSearchState.query)
        await state.update_data(prompt_msg_id=callback.message.message_id)
        kb = InlineKeyboardBuilder()
        kb.button(text="✖ Cancel", callback_data="servers:1")
        await safe_edit(
            callback.message,
            "🔍 <b>Search Servers</b>\n\n"
            "Type a keyword to filter by hostname, region, tag, or IP address:",
            reply_markup=kb.as_markup(),
        )
    await safe_answer(callback)


@router.message(ServerSearchState.query, F.text)
async def server_search_input(message: Message, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await message.answer("⚙️ Please add your API key in Settings first.")
        return
    query = message.text.strip()[:64]
    data = await state.get_data()
    prompt_msg_id = data.get("prompt_msg_id")
    await state.set_state(None)
    await state.update_data(server_search=query)
    try:
        await message.delete()
    except Exception:
        pass

    # Render filtered list cleanly into the original prompt if possible
    try:
        instances = await cloud.list_instances()
        cost = await estimate_monthly_cost(cloud, instances)
        status_filter = data.get("server_filter", "all")
        filtered = _filter_instances(instances, status_filter, query)

        cost_line = (
            f"💸 Est. <code>${cost.total_monthly:.2f}/mo</code> · {cost.running_count}/{cost.instance_count} running\n"
            if cost and cost.instance_count > 0
            else ""
        )
        builder = InlineKeyboardBuilder()
        all_lbl = "• All •" if status_filter == "all" else "All"
        run_lbl = "• 🟢 On •" if status_filter == "running" else "🟢 On"
        off_lbl = "• 🔴 Off •" if status_filter == "offline" else "🔴 Off"
        builder.row(
            InlineKeyboardButton(text=all_lbl, callback_data="serverfilter:status:all"),
            InlineKeyboardButton(text=run_lbl, callback_data="serverfilter:status:running"),
            InlineKeyboardButton(text=off_lbl, callback_data="serverfilter:status:offline"),
            InlineKeyboardButton(text="✖ Clear", callback_data="serverfilter:clearsearch"),
        )
        if filtered:
            regions = await cloud.list_regions()
            region_countries = {r.id: r.country for r in regions}
            for item in filtered[:PAGE_SIZE]:
                lbl = f"{status_emoji(item.status)} {country_flag(region_countries.get(item.region, ''))} {item.label}"
                builder.row(InlineKeyboardButton(text=lbl[:60], callback_data=f"server:pick:{item.id}"))
            title = (
                f"🖥 <b>My Servers</b>  ·  {cloud.provider_badge}\n"
                f"{cost_line}🔍 Search: <code>{escape(query)}</code> ({len(filtered)}/{len(instances)})\n\n"
                "Choose a server to manage."
            )
        else:
            title = (
                f"🖥 <b>My Servers</b>  ·  {cloud.provider_badge}\n"
                f"{cost_line}🔍 Search: <code>{escape(query)}</code> (0/{len(instances)})\n\n"
                "<i>No servers matched that query.</i>"
            )
        builder.row(
            InlineKeyboardButton(text="← Menu", callback_data="menu"),
            InlineKeyboardButton(text="↻ Refresh", callback_data="servers:1"),
        )
        if prompt_msg_id:
            try:
                await message.bot.edit_message_text(
                    text=title,
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=builder.as_markup(),
                )
                return
            except Exception:
                pass
        await message.answer(title, reply_markup=builder.as_markup())
    except LinodeError as exc:
        await message.answer(f"⚠️ Could not search servers: {exc.message}", reply_markup=menu_keyboard())


def _actions(instance_id: int | str, status: str) -> InlineKeyboardBuilder:
    builder = InlineKeyboardBuilder()
    if status == "running":
        builder.button(text="🔄 Reboot", callback_data=f"action:reboot:{instance_id}")
        builder.button(text="⏻ Power Off", callback_data=f"action:shutdown:{instance_id}")
    else:
        builder.button(text="▶️ Power On", callback_data=f"action:boot:{instance_id}")
    builder.button(text="📊 Metrics", callback_data=f"stats:{instance_id}")
    builder.button(text="📸 Snapshots", callback_data=f"snapshots:list:{instance_id}")
    builder.button(text="✏️ Rename", callback_data=f"rename:ask:{instance_id}")
    builder.button(text="🔑 Reset Pass", callback_data=f"resetpass:ask:{instance_id}")
    builder.button(text="⚙️ Resize", callback_data=f"resize:{instance_id}:1")
    builder.button(text="🔁 Rebuild", callback_data=f"rebuild:start:{instance_id}")
    builder.button(text="↻ Refresh", callback_data=f"server:pick:{instance_id}")
    builder.button(text="🗑 Delete", callback_data=f"delete:ask:{instance_id}")
    builder.button(text="← Servers", callback_data="servers:1")
    if status == "running":
        builder.adjust(2, 2, 2, 2, 2, 1)
    else:
        builder.adjust(1, 2, 2, 2, 2, 1)
    return builder


async def _details(callback: CallbackQuery, cloud: CloudService, instance_id: int | str) -> None:
    instance = await cloud.get_instance(instance_id)
    await safe_edit(
        callback.message,
        instance_text(instance),
        reply_markup=_actions(instance.id, instance.status).as_markup(),
    )


@router.callback_query(F.data.startswith("server:"))
async def server(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    _, action, value = callback.data.split(":", 2)
    try:
        if action == "page":
            await _render_server_list(callback, state, cloud, int(value))
        elif action == "pick":
            # Preserve filter/search when leaving input states
            await state.set_state(None)
            await _details(callback, cloud, _parse_id(value))
    except (LinodeError, ValueError) as exc:
        message = exc.message if isinstance(exc, LinodeError) else "That server reference is invalid."
        await safe_edit(
            callback.message,
            f"⚠️ <b>Could not load server</b>\n\n{message}",
            reply_markup=menu_keyboard(),
        )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("action:"))
async def action(
    callback: CallbackQuery, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    _, operation, raw_id = callback.data.split(":", 2)
    if operation in {"reboot", "shutdown"}:
        labels = {"reboot": ("🔄 Reboot", "reboot this server"), "shutdown": ("⏻ Power Off", "power off this server")}
        btn_label, action_desc = labels[operation]
        builder = InlineKeyboardBuilder()
        builder.button(text=f"{btn_label}", callback_data=f"action_confirmed:{operation}:{raw_id}")
        builder.button(text="✖ Cancel", callback_data=f"server:pick:{raw_id}")
        builder.adjust(1)
        await safe_edit(
            callback.message,
            f"⚠️ <b>Are you sure?</b>\n\nThis will {action_desc}. Any active connections will be dropped.",
            reply_markup=builder.as_markup(),
        )
        await safe_answer(callback)
        return
    try:
        instance_id = _parse_id(raw_id)
        await cloud.power_on_instance(instance_id)
        await repository.log_action(callback.from_user.id, cloud.provider_key, "power_on", str(instance_id))
        await safe_answer(callback, "✅ Power on requested.")
        await _details(callback, cloud, instance_id)
    except (LinodeError, ValueError) as exc:
        await safe_answer(
            callback,
            exc.message if isinstance(exc, LinodeError) else "Invalid action.",
            show_alert=True,
        )


@router.callback_query(F.data.startswith("action_confirmed:"))
async def action_confirmed(
    callback: CallbackQuery, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    _, operation, raw_id = callback.data.split(":", 2)
    try:
        instance_id = _parse_id(raw_id)
        actions = {
            "reboot": (cloud.reboot_instance, "🔄 Reboot requested."),
            "shutdown": (cloud.power_off_instance, "⏻ Power off requested."),
        }
        if operation not in actions:
            raise ValueError
        fn, toast = actions[operation]
        await fn(instance_id)
        await repository.log_action(callback.from_user.id, cloud.provider_key, operation, str(instance_id))
        await safe_answer(callback, f"✅ {toast}")
        await _details(callback, cloud, instance_id)
    except (LinodeError, ValueError) as exc:
        await safe_answer(
            callback,
            exc.message if isinstance(exc, LinodeError) else "Invalid action.",
            show_alert=True,
        )


@router.callback_query(F.data.startswith("delete:"))
async def delete(
    callback: CallbackQuery, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    _, phase, raw_id = callback.data.split(":", 2)
    try:
        instance_id = _parse_id(raw_id)
        if phase == "ask":
            builder = InlineKeyboardBuilder()
            builder.button(text="🗑 Yes, delete permanently", callback_data=f"delete:confirm:{instance_id}")
            builder.button(text="✖ Cancel", callback_data=f"server:pick:{instance_id}")
            builder.adjust(1)
            await safe_edit(
                callback.message,
                "⚠️ <b>Delete server?</b>\n\n"
                "This permanently deletes the server and all its local disks.\n"
                "<b>This action cannot be undone.</b>",
                reply_markup=builder.as_markup(),
            )
        elif phase == "confirm":
            await cloud.delete_instance(instance_id)
            await repository.log_action(callback.from_user.id, cloud.provider_key, "delete_vps", str(instance_id))
            await safe_edit(
                callback.message,
                "🗑 <b>Server deleted.</b>\n\nThe server has been permanently removed.",
                reply_markup=menu_keyboard(),
            )
        else:
            raise ValueError
        await safe_answer(callback)
    except (LinodeError, ValueError) as exc:
        await safe_answer(
            callback,
            exc.message if isinstance(exc, LinodeError) else "Invalid server reference.",
            show_alert=True,
        )


# ── Reset Root Password flow ──────────────────────────────────────────────────


@router.callback_query(F.data.startswith("resetpass:ask:"))
async def reset_pass_ask(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    raw_id = callback.data.rsplit(":", 1)[1]
    instance_id = _parse_id(raw_id)

    if cloud.supports_custom_password_reset:
        await safe_clear(state)
        await state.set_state(ResetPasswordState.password)
        await state.update_data(reset_instance_id=instance_id, prompt_msg_id=callback.message.message_id)
        kb = InlineKeyboardBuilder()
        kb.button(text="✖ Cancel", callback_data=f"server:pick:{instance_id}")
        await safe_edit(
            callback.message,
            "🔑 <b>Reset Root Password</b>\n\n"
            "Enter the new root password (at least 12 characters).\n"
            "<i>Note: The server must be powered off on Linode before resetting the root password. "
            "Your password message will be deleted immediately.</i>",
            reply_markup=kb.as_markup(),
        )
    else:
        kb = InlineKeyboardBuilder()
        kb.button(text="🔑 Yes, Reset Password", callback_data=f"resetpass:do:{instance_id}")
        kb.button(text="✖ Cancel", callback_data=f"server:pick:{instance_id}")
        kb.adjust(1)
        await safe_edit(
            callback.message,
            f"🔑 <b>Reset Root Password?</b>\n\n"
            f"{escape(cloud.provider_name)} will generate a new root password for server <code>{escape(str(instance_id))}</code>.",
            reply_markup=kb.as_markup(),
        )
    await safe_answer(callback)


@router.message(ResetPasswordState.password, F.text)
async def reset_pass_input(
    message: Message, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await message.answer("⚙️ Please add your API key in Settings first.")
        return
    data = await state.get_data()
    instance_id = data.get("reset_instance_id")
    if instance_id is None:
        await safe_clear(state)
        return

    new_pass = message.text
    kb = InlineKeyboardBuilder()
    kb.button(text="🖥 Back to Server", callback_data=f"server:pick:{instance_id}")
    kb.adjust(1)

    if len(new_pass) < 12:
        cancel_kb = InlineKeyboardBuilder()
        cancel_kb.button(text="✖ Cancel", callback_data=f"server:pick:{instance_id}")
        await update_prompt(
            message,
            state,
            "⚠️ Use at least 12 characters for the new root password.",
            reply_markup=cancel_kb.as_markup(),
        )
        return

    try:
        notice = await cloud.reset_root_password(instance_id, new_pass)
        await repository.log_action(message.from_user.id, cloud.provider_key, "reset_password", str(instance_id))
        await update_prompt(
            message,
            state,
            f"🔑 <b>Password Reset Complete</b>\n\n{notice}",
            reply_markup=kb.as_markup(),
        )
    except LinodeError as exc:
        await update_prompt(
            message,
            state,
            f"❌ <b>Password reset failed</b>\n\n{escape(exc.message)}",
            reply_markup=kb.as_markup(),
        )
    finally:
        await safe_clear(state)


@router.callback_query(F.data.startswith("resetpass:do:"))
async def reset_pass_do(
    callback: CallbackQuery, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    instance_id = _parse_id(callback.data.rsplit(":", 1)[1])
    kb = InlineKeyboardBuilder()
    kb.button(text="🖥 Back to Server", callback_data=f"server:pick:{instance_id}")
    try:
        notice = await cloud.reset_root_password(instance_id)
        await repository.log_action(callback.from_user.id, cloud.provider_key, "reset_password", str(instance_id))
        await safe_edit(
            callback.message,
            f"🔑 <b>Password Reset Requested</b>\n\n{notice}",
            reply_markup=kb.as_markup(),
        )
    except LinodeError as exc:
        await safe_edit(
            callback.message,
            f"❌ <b>Password reset failed</b>\n\n{escape(exc.message)}",
            reply_markup=kb.as_markup(),
        )
    await safe_answer(callback)


# ── Resize flow ───────────────────────────────────────────────────────────────


@router.callback_query(F.data.startswith("resize:"))
async def resize(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    _, raw_id, raw_page = callback.data.split(":", 2)
    try:
        instance_id, page = _parse_id(raw_id), int(raw_page)
        plans = await cloud.list_types()
        usable = [plan for plan in plans if plan.class_ in {"standard", "nanode", ""}]
        pages = max(1, ceil(len(usable) / PAGE_SIZE))
        page = min(max(1, page), pages)
        chunk = usable[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
        # Store mapping in FSM so callback_data stays well under Telegram's 64-byte limit (e.g. Vultr UUIDs)
        await state.update_data(
            resize_instance_id=str(instance_id),
            resize_plan_ids=[plan.id for plan in chunk],
        )
        builder = InlineKeyboardBuilder()
        for idx, plan in enumerate(chunk):
            builder.button(text=plan_label(plan)[:60], callback_data=f"resizepick:{idx}")
        builder.adjust(1)
        nav = []
        if page > 1:
            nav.append(("‹", page - 1))
        nav.append((f"{page}/{pages}", page))
        if page < pages:
            nav.append(("›", page + 1))
        builder.row(*[
            InlineKeyboardButton(text=label, callback_data=f"resize:{instance_id}:{target}")
            for label, target in nav
        ])
        builder.button(text="← Server", callback_data=f"server:pick:{instance_id}")
        await safe_edit(
            callback.message,
            "⚙️ <b>Resize server</b>\n\nChoose a new plan. Resizing may require the server to be powered off.",
            reply_markup=builder.as_markup(),
        )
        await safe_answer(callback)
    except (LinodeError, ValueError) as exc:
        await safe_answer(
            callback,
            exc.message if isinstance(exc, LinodeError) else "Invalid resize request.",
            show_alert=True,
        )


@router.callback_query(F.data.startswith("resizepick:"))
async def resize_pick(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    try:
        idx = int(callback.data.rsplit(":", 1)[1])
        data = await state.get_data()
        raw_id = data.get("resize_instance_id")
        plan_ids = data.get("resize_plan_ids", [])
        if not raw_id or idx < 0 or idx >= len(plan_ids):
            await safe_answer(callback, "Resize options expired. Please open Resize again.", show_alert=True)
            return
        instance_id = _parse_id(str(raw_id))
        type_id = plan_ids[idx]
        await cloud.resize_instance(instance_id, type_id)
        await repository.log_action(callback.from_user.id, cloud.provider_key, "resize", str(instance_id), type_id)
        await safe_answer(callback, "⚙️ Resize requested.")
        await _details(callback, cloud, instance_id)
    except (LinodeError, ValueError) as exc:
        await safe_answer(
            callback,
            exc.message if isinstance(exc, LinodeError) else "Invalid resize request.",
            show_alert=True,
        )


# ── Rebuild flow ──────────────────────────────────────────────────────────────

PAGE_SIZE_IMAGES = 6


@router.callback_query(F.data.startswith("rebuild:start:"))
async def rebuild_start(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    instance_id = _parse_id(callback.data.rsplit(":", 1)[1])
    await safe_clear(state)
    await state.update_data(rebuild_instance_id=instance_id, prompt_msg_id=callback.message.message_id)
    await state.set_state(Rebuild.image)
    try:
        instance = await cloud.get_instance(instance_id)
        images = await cloud.list_images()
        await state.update_data(
            rebuild_instance_label=instance.label,
            rebuild_images={img.id: img.model_dump() for img in images},
        )
        pages = max(1, ceil(len(images) / PAGE_SIZE_IMAGES))
        chunk = images[:PAGE_SIZE_IMAGES]
        await safe_edit(
            callback.message,
            "🔁 <b>Rebuild server</b>\n\n"
            "Step 1 of 3 — 🖼 Choose a new operating system\n\n"
            "<i>All existing data on the disk will be wiped.</i>",
            reply_markup=paginated_keyboard(
                [(img.label, img.id) for img in chunk],
                "rebuildimg",
                1,
                pages,
                f"server:pick:{instance_id}",
            ),
        )
        await safe_answer(callback)
    except (LinodeError, ValueError) as exc:
        await safe_answer(
            callback,
            exc.message if isinstance(exc, LinodeError) else "Invalid server.",
            show_alert=True,
        )


@router.callback_query(Rebuild.image, F.data.startswith("rebuildimg:"))
async def rebuild_image(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    _, action, value = callback.data.split(":", 2)
    data = await state.get_data()
    instance_id = data.get("rebuild_instance_id")
    if action == "page":
        images = await cloud.list_images()
        page = int(value)
        pages = max(1, ceil(len(images) / PAGE_SIZE_IMAGES))
        page = min(max(1, page), pages)
        chunk = images[(page - 1) * PAGE_SIZE_IMAGES : page * PAGE_SIZE_IMAGES]
        await safe_edit(
            callback.message,
            "🔁 <b>Rebuild server</b>\n\n"
            "Step 1 of 3 — 🖼 Choose a new operating system\n\n"
            "<i>All existing data on the disk will be wiped.</i>",
            reply_markup=paginated_keyboard(
                [(img.label, img.id) for img in chunk],
                "rebuildimg",
                page,
                pages,
                f"server:pick:{instance_id}",
            ),
        )
    elif action == "pick":
        if value not in data.get("rebuild_images", {}):
            await safe_answer(callback, "That image has expired. Please restart.", show_alert=True)
            return
        await state.update_data(rebuild_image=value)
        await state.set_state(Rebuild.password)
        await safe_edit(
            callback.message,
            "🔁 <b>Rebuild server</b>\n\n"
            "Step 2 of 3 — 🔑 Set a new root password\n\n"
            "Use at least 12 characters. <i>It will not be stored or logged.</i>",
            reply_markup=nav_keyboard(f"rebuild:start:{instance_id}"),
        )
    await safe_answer(callback)


@router.message(Rebuild.password, F.text)
async def rebuild_password(message: Message, state: FSMContext) -> None:
    if len(message.text) < 12:
        await update_prompt(message, state, "⚠️ Use at least 12 characters for the root password.")
        return
    data = await state.get_data()
    await state.update_data(rebuild_password=message.text)
    await state.set_state(Rebuild.confirm)
    instance_id = data.get("rebuild_instance_id")
    image_id = data.get("rebuild_image", "")
    builder = InlineKeyboardBuilder()
    builder.button(text="🔁 Yes, rebuild now", callback_data="rebuild:confirm")
    builder.button(text="✖ Cancel", callback_data=f"server:pick:{instance_id}")
    builder.adjust(1)
    await update_prompt(
        message,
        state,
        f"🔒 <b>Password received.</b>\n\n"
        f"⚠️ <b>Rebuild server?</b>\n\n"
        f"Image: <b>{escape(image_id)}</b>\n\n"
        f"This will wipe all data on the disk and reinstall the OS.\n"
        f"<b>This action cannot be undone.</b>",
        reply_markup=builder.as_markup(),
    )


@router.callback_query(Rebuild.confirm, F.data == "rebuild:confirm")
async def rebuild_confirm(
    callback: CallbackQuery,
    state: FSMContext,
    cloud: CloudService | None,
    repository: SQLiteRepository,
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    data = await state.get_data()
    instance_id = data.get("rebuild_instance_id")
    if instance_id is None:
        await safe_answer(callback, "Rebuild session expired. Please start again.", show_alert=True)
        return

    lock_key = (callback.from_user.id, str(instance_id))
    if lock_key in _IN_FLIGHT_REBUILDS:
        await safe_answer(callback, "⏳ Rebuild already in progress…")
        return
    _IN_FLIGHT_REBUILDS.add(lock_key)

    image_id = data["rebuild_image"]
    root_pass = data["rebuild_password"]
    instance_label = data.get("rebuild_instance_label") or str(instance_id)
    await safe_clear(state)

    def _progress(step: int) -> str:
        steps = [
            ("Validating", 1),
            ("Sending rebuild request", 2),
            ("Rebuilding OS", 3),
            ("Done", 4),
        ]
        lines = []
        for label, n in steps:
            if n < step:
                lines.append(f"✅ {label}")
            elif n == step:
                lines.append(f"⏳ {label}…")
            else:
                lines.append(f"⬜ {label}")
        return "🔁 <b>Rebuilding server…</b>\n\n" + "\n".join(lines)

    await safe_edit(callback.message, _progress(1))
    await safe_answer(callback)

    try:
        await safe_edit(callback.message, _progress(2))
        await cloud.rebuild_instance(instance_id, image_id, root_pass)
        await repository.log_action(callback.from_user.id, cloud.provider_key, "rebuild", instance_label, image_id)
        await safe_edit(callback.message, _progress(3))

        nav_kb = InlineKeyboardBuilder()
        nav_kb.row(
            InlineKeyboardButton(text="🖥 Server Details", callback_data=f"server:pick:{instance_id}"),
            InlineKeyboardButton(text="🏠 Menu", callback_data="menu"),
        )
        await safe_edit(
            callback.message,
            f"🔁 <b>Rebuild initiated!</b>\n\n"
            f"🏷 Server: <b>{escape(instance_label)}</b>\n"
            f"🖼 Image: <b>{escape(image_id)}</b>\n"
            f"⏳ Status: <b>Rebuilding OS in background…</b>\n\n"
            f"<i>Your server is reinstalling its operating system in the background.\n"
            f"We'll notify you here the second it's back online and ready for SSH.</i>",
            reply_markup=nav_kb.as_markup(),
        )

        start_background_task(
            monitor_vps_rebuild(
                bot=callback.bot,
                chat_id=callback.message.chat.id,
                message_id=callback.message.message_id,
                cloud=cloud,
                instance_id=instance_id,
                label=instance_label,
                image_id=image_id,
            )
        )
    except LinodeError as exc:
        await safe_edit(
            callback.message,
            f"❌ <b>Rebuild failed</b>\n\n{exc.message}",
            reply_markup=menu_keyboard(),
        )
    finally:
        _IN_FLIGHT_REBUILDS.discard(lock_key)


# ── Rename flow ───────────────────────────────────────────────────────────────


@router.callback_query(F.data.startswith("rename:ask:"))
async def rename_ask(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    instance_id = _parse_id(callback.data.rsplit(":", 1)[1])
    await safe_clear(state)
    await state.set_state(RenameState.label)
    await state.update_data(rename_instance_id=instance_id, prompt_msg_id=callback.message.message_id)

    builder = InlineKeyboardBuilder()
    builder.button(text="✖ Cancel", callback_data=f"server:pick:{instance_id}")
    builder.adjust(1)

    await safe_edit(
        callback.message,
        "✏️ <b>Rename Server</b>\n\n"
        "Enter the new hostname (letters, numbers, and hyphens only, up to 63 characters):",
        reply_markup=builder.as_markup(),
    )
    await safe_answer(callback)


@router.message(RenameState.label, F.text)
async def rename_input(
    message: Message, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await message.answer("⚙️ Please add your API key in Settings first.")
        return
    data = await state.get_data()
    instance_id = data.get("rename_instance_id")
    if instance_id is None:
        await safe_clear(state)
        return

    new_label = message.text.strip().lower()
    cancel_kb = InlineKeyboardBuilder()
    cancel_kb.button(text="✖ Cancel", callback_data=f"server:pick:{instance_id}")
    cancel_kb.adjust(1)

    if not valid_hostname(new_label):
        await update_prompt(
            message,
            state,
            "⚠️ <b>Invalid hostname</b>\n\nUse letters, numbers, and hyphens only (up to 63 characters).",
            reply_markup=cancel_kb.as_markup(),
        )
        return

    try:
        updated = await cloud.rename_instance(instance_id, new_label)
        await repository.log_action(message.from_user.id, cloud.provider_key, "rename", str(instance_id), new_label)
        await update_prompt(
            message,
            state,
            f"✅ <b>Server renamed!</b>\n\n{instance_text(updated)}",
            reply_markup=_actions(updated.id, updated.status).as_markup(),
        )
    except LinodeError as exc:
        await update_prompt(
            message,
            state,
            f"❌ <b>Rename failed</b>\n\n{exc.message}",
            reply_markup=cancel_kb.as_markup(),
        )
    finally:
        await safe_clear(state)


# ── Live Metrics ──────────────────────────────────────────────────────────────


def _gauge_bar(percent: float) -> str:
    filled = min(10, max(0, round(percent / 10)))
    return "▰" * filled + "▱" * (10 - filled)


@router.callback_query(F.data.startswith("stats:"))
async def server_stats(callback: CallbackQuery, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    instance_id = _parse_id(callback.data.split(":", 1)[1])
    try:
        instance = await cloud.get_instance(instance_id)
        stats = await cloud.get_instance_stats(instance_id)

        lines = [
            "📊 <b>Live Server Metrics</b>",
            f"🏷 <b>{escape(instance.label)}</b> · ID <code>{instance.id}</code>",
            f"🌍 {escape(instance.region)} · 🟢 {escape(instance.status.title())}\n",
        ]
        if stats.has_metrics:
            lines.extend([
                "⚡ <b>CPU Utilization:</b>",
                f"<code>[{_gauge_bar(stats.cpu_percent)}] {stats.cpu_percent:.1f}%</code>\n",
                f"💾 <b>Disk I/O:</b> <code>{stats.disk_io_mbs:.1f} MB/s</code>",
                f"📥 <b>Network In:</b> <code>{stats.net_in_mbit:.2f} Mbit/s</code>",
                f"📤 <b>Network Out:</b> <code>{stats.net_out_mbit:.2f} Mbit/s</code>",
            ])
        else:
            lines.append(f"ℹ️ <i>{escape(stats.note or 'Live metrics are not currently available.')}</i>")

        builder = InlineKeyboardBuilder()
        builder.button(text="↻ Refresh Metrics", callback_data=f"stats:{instance_id}")
        builder.button(text="← Back to Server", callback_data=f"server:pick:{instance_id}")
        builder.adjust(1, 1)

        await safe_edit(callback.message, "\n".join(lines), reply_markup=builder.as_markup())
    except (LinodeError, ValueError) as exc:
        msg = exc.message if isinstance(exc, LinodeError) else "Could not load metrics."
        await safe_answer(callback, msg, show_alert=True)
    await safe_answer(callback)


# ── Snapshots & Backups ───────────────────────────────────────────────────────


@router.callback_query(F.data.startswith("snapshots:list:"))
async def snapshots_list(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    await state.set_state(None)
    instance_id = _parse_id(callback.data.rsplit(":", 1)[1])
    try:
        instance = await cloud.get_instance(instance_id)
        snaps = await cloud.list_snapshots(instance_id)

        lines = [
            "📸 <b>Snapshots & Backups</b>",
            f"🏷 <b>{escape(instance.label)}</b> · ID <code>{instance.id}</code>\n",
        ]
        builder = InlineKeyboardBuilder()
        builder.button(text="➕ Take New Snapshot", callback_data=f"snapshot:create:ask:{instance_id}")

        if snaps:
            await state.update_data(
                snap_instance_id=str(instance_id),
                snap_items=[{"id": str(s.id), "label": s.label} for s in snaps[:15]],
            )
            lines.append(f"Found {len(snaps)} available backup(s):\n")
            for idx, s in enumerate(snaps[:15]):
                created_str = f" · <i>{escape(s.created[:10])}</i>" if s.created else ""
                lines.append(f"• <b>{escape(s.label)}</b> ({escape(s.status)}){created_str}")
                builder.button(text=f"🔄 Restore: {s.label[:20]}", callback_data=f"snaprest:ask:{idx}")
        else:
            lines.append("<i>No snapshots found for this server. You can capture a manual snapshot below.</i>")

        builder.button(text="← Back to Server", callback_data=f"server:pick:{instance_id}")
        builder.adjust(1)

        await safe_edit(callback.message, "\n".join(lines), reply_markup=builder.as_markup())
    except (LinodeError, ValueError) as exc:
        msg = exc.message if isinstance(exc, LinodeError) else "Could not load snapshots."
        await safe_answer(callback, msg, show_alert=True)
    await safe_answer(callback)


@router.callback_query(F.data.startswith("snapshot:create:ask:"))
async def snapshot_create_ask(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    instance_id = _parse_id(callback.data.rsplit(":", 1)[1])
    await state.set_state(SnapshotState.label)
    await state.update_data(snapshot_instance_id=instance_id, prompt_msg_id=callback.message.message_id)

    builder = InlineKeyboardBuilder()
    builder.button(text="✖ Cancel", callback_data=f"snapshots:list:{instance_id}")
    builder.adjust(1)

    await safe_edit(
        callback.message,
        "📸 <b>Create Snapshot</b>\n\n"
        "Please type a short name or label for this snapshot (e.g. <code>pre-upgrade</code> or <code>weekly-backup</code>):",
        reply_markup=builder.as_markup(),
    )
    await safe_answer(callback)


@router.message(SnapshotState.label)
async def snapshot_label_input(
    message: Message, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await message.answer("⚙️ Please add your API key in Settings first.")
        return
    data = await state.get_data()
    instance_id = data.get("snapshot_instance_id")
    prompt_msg_id = data.get("prompt_msg_id")

    label = (message.text or "").strip()[:32]
    if not label:
        await message.answer("Please enter a valid snapshot name.")
        return

    try:
        await message.delete()
    except Exception:
        pass

    try:
        snap = await cloud.create_snapshot(instance_id, label)
        await repository.log_action(message.from_user.id, cloud.provider_key, "snapshot_create", str(instance_id), label)
        builder = InlineKeyboardBuilder()
        builder.button(text="📸 View Snapshots", callback_data=f"snapshots:list:{instance_id}")
        builder.button(text="🖥 Back to Server", callback_data=f"server:pick:{instance_id}")
        builder.adjust(1, 1)

        text = (
            f"✅ <b>Snapshot initiated!</b>\n\n"
            f"🏷 Label: <b>{escape(snap.label)}</b>\n"
            f"⏳ Status: <b>{escape(snap.status.title())}</b>\n\n"
            f"<i>Your cloud provider is capturing the disk image in the background.</i>"
        )
        if prompt_msg_id:
            try:
                await message.bot.edit_message_text(
                    text=text,
                    chat_id=message.chat.id,
                    message_id=prompt_msg_id,
                    reply_markup=builder.as_markup(),
                )
            except Exception:
                await message.answer(text, reply_markup=builder.as_markup())
        else:
            await message.answer(text, reply_markup=builder.as_markup())
    except LinodeError as exc:
        await message.answer(f"❌ Could not create snapshot: {exc.message}", reply_markup=menu_keyboard())
    finally:
        await safe_clear(state)


@router.callback_query(F.data.startswith("snaprest:ask:"))
async def snapshot_restore_ask(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    idx = int(callback.data.rsplit(":", 1)[1])
    data = await state.get_data()
    raw_iid = data.get("snap_instance_id")
    items = data.get("snap_items", [])
    if not raw_iid or idx < 0 or idx >= len(items):
        await safe_answer(callback, "Snapshot list expired. Please refresh.", show_alert=True)
        return
    snap = items[idx]
    instance_id = _parse_id(str(raw_iid))

    builder = InlineKeyboardBuilder()
    builder.button(text="⚠️ Yes, Restore Snapshot", callback_data=f"snaprest:do:{idx}")
    builder.button(text="✖ Cancel", callback_data=f"snapshots:list:{instance_id}")
    builder.adjust(1, 1)

    await safe_edit(
        callback.message,
        f"⚠️ <b>Restore Snapshot?</b>\n\n"
        f"Restoring <b>{escape(snap['label'])}</b> (<code>{escape(snap['id'])}</code>) will <b>overwrite all disks</b> on this server.\n"
        f"<b>This action cannot be undone.</b> Any data created after this snapshot will be lost.",
        reply_markup=builder.as_markup(),
    )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("snaprest:do:"))
async def snapshot_restore_do(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    idx = int(callback.data.rsplit(":", 1)[1])
    data = await state.get_data()
    raw_iid = data.get("snap_instance_id")
    items = data.get("snap_items", [])
    if not raw_iid or idx < 0 or idx >= len(items):
        await safe_answer(callback, "Snapshot list expired. Please refresh.", show_alert=True)
        return
    snap = items[idx]
    instance_id = _parse_id(str(raw_iid))

    try:
        await cloud.restore_snapshot(instance_id, snap["id"])
        await repository.log_action(callback.from_user.id, cloud.provider_key, "snapshot_restore", str(instance_id), snap["label"])
        builder = InlineKeyboardBuilder()
        builder.button(text="🖥 Back to Server", callback_data=f"server:pick:{instance_id}")
        builder.button(text="🏠 Menu", callback_data="menu")
        builder.adjust(1, 1)

        await safe_edit(
            callback.message,
            "🔄 <b>Snapshot restore in progress!</b>\n\n"
            "Your server is being restored to the selected snapshot. It will reboot automatically once finished.",
            reply_markup=builder.as_markup(),
        )
    except LinodeError as exc:
        await safe_answer(callback, f"Restore failed: {exc.message}", show_alert=True)
    await safe_answer(callback)
