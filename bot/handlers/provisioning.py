"""Guided instance provisioning. Each screen has a single focused choice."""

from collections import defaultdict
from html import escape
from math import ceil

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.keyboards.common import menu_keyboard, nav_keyboard, yes_no_keyboard
from bot.keyboards.selection import optional_keyboard, paginated_keyboard
from bot.models import LinodeType
from bot.repositories import SQLiteRepository
from bot.services.background import monitor_vps_boot, start_background_task
from bot.services.base import CloudService
from bot.services.errors import LinodeError
from bot.states import Provisioning
from bot.utils.telegram import safe_answer, safe_clear, safe_edit, update_prompt
from bot.utils.text import country_display, country_flag, plan_label, valid_hostname

router = Router(name="provisioning")
PAGE_SIZE = 6

_STEP_BAR = "━━━━━━━━━━━━━━━━"
_IN_FLIGHT_PROVISIONS: set[int] = set()


def _step(n: int, total: int, emoji: str, title: str, hint: str = "") -> str:
    body = f"☁️ <b>Create VPS</b>  {_STEP_BAR}\nStep {n} of {total} — {emoji} {title}"
    if hint:
        body += f"\n\n<i>{hint}</i>"
    return body


def _page(items: list[object], page: int) -> tuple[list[object], int, int]:
    pages = max(1, ceil(len(items) / PAGE_SIZE))
    page = min(max(1, page), pages)
    return items[(page - 1) * PAGE_SIZE : page * PAGE_SIZE], page, pages


# ── Country step ──────────────────────────────────────────────────────────────

async def _show_countries(
    callback: CallbackQuery,
    state: FSMContext,
    cloud: CloudService,
    repository: SQLiteRepository,
) -> None:
    regions = await cloud.list_regions()
    available = [r for r in regions if r.status == "ok"]
    await state.update_data(regions={r.id: r.model_dump() for r in available})

    # Group by country code
    by_country: dict[str, list] = defaultdict(list)
    for r in available:
        by_country[r.country or "unknown"].append(r)

    # Sort by number of locations desc
    sorted_countries = sorted(by_country.items(), key=lambda x: -len(x[1]))

    # Build button list: "🇺🇸 United States (8)"
    items = [
        (f"{country_display(code)}  ({len(regs)} location{'s' if len(regs) != 1 else ''})", code)
        for code, regs in sorted_countries
    ]
    await state.update_data(by_country={code: [r.id for r in regs] for code, regs in by_country.items()})

    # ⭐ Smart default: bypass country + region entirely
    pinned = []
    if callback.from_user:
        prefs = await repository.get_preferences(callback.from_user.id)
        last = prefs.get("last_region")
        if last and any(r.id == last for r in available):
            pinned = [(f"⭐ Use last: {last}", f"__last__{last}")]

    # Use a simple inline keyboard for countries (no pagination needed — ≤ 20 countries)
    kb = InlineKeyboardBuilder()
    if pinned:
        for label, value in pinned:
            kb.button(text=label[:60], callback_data=f"countrypick:{value}")
    for label, code in items:
        kb.button(text=label[:60], callback_data=f"countrypick:country:{code}")
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text="✖ Cancel", callback_data="cancel"))

    await safe_edit(callback.message, 
        _step(1, 10, "🌍", "Country", "Choose the country where your server will be hosted."),
        reply_markup=kb.as_markup(),
    )


@router.callback_query(F.data == "create")
async def create(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    await safe_clear(state)
    await state.update_data(prompt_msg_id=callback.message.message_id)
    await state.set_state(Provisioning.country)
    try:
        await _show_countries(callback, state, cloud, repository)
    except LinodeError as exc:
        await safe_edit(callback.message,
            f"⚠️ <b>Could not load regions</b>\n\n{exc.message}", reply_markup=menu_keyboard()
        )
    await safe_answer(callback)


@router.callback_query(Provisioning.country, F.data.startswith("countrypick:"))
async def choose_country(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    value = callback.data[len("countrypick:"):]

    # ⭐ Smart default — skip straight to image picker
    if value.startswith("__last__"):
        region_id = value[len("__last__"):]
        data = await state.get_data()
        regions = data.get("regions", {})
        if region_id in regions:
            await state.update_data(region=region_id)
            await state.set_state(Provisioning.image)
            try:
                await _show_images(callback, state, cloud, repository)
            except LinodeError as exc:
                await safe_edit(
                    callback.message,
                    f"⚠️ <b>Could not load operating systems</b>\n\n{exc.message}",
                    reply_markup=menu_keyboard(),
                )
            await safe_answer(callback)
            return
        # fallback — region expired, reload
        await _show_countries(callback, state, cloud, repository)
        await safe_answer(callback)
        return

    # Normal country pick
    _, code = value.split(":", 1)
    data = await state.get_data()
    by_country = data.get("by_country", {})
    region_ids = by_country.get(code, [])
    regions_map = data.get("regions", {})
    country_regions = [r for r in regions_map.values() if r["id"] in region_ids]

    await state.update_data(selected_country=code)
    await state.set_state(Provisioning.region)

    kb = InlineKeyboardBuilder()
    for r in country_regions:
        kb.button(text=f"{r['label']} ({r['id']})"[:60], callback_data=f"region:pick:{r['id']}")
    kb.adjust(1)
    kb.row(
        InlineKeyboardButton(text="← Countries", callback_data="create"),
        InlineKeyboardButton(text="✖ Cancel", callback_data="cancel"),
    )

    await safe_edit(callback.message, 
        _step(1, 10, "🌍", country_display(code), "Select the specific data centre."),
        reply_markup=kb.as_markup(),
    )
    await safe_answer(callback)


# ── Region step ───────────────────────────────────────────────────────────────

@router.callback_query(Provisioning.region, F.data.startswith("region:"))
async def choose_region(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    _, action, value = callback.data.split(":", 2)
    if action == "pick":
        regions = (await state.get_data()).get("regions", {})
        if value not in regions:
            await safe_answer(callback, "That option has expired. Reloading choices.", show_alert=True)
            await _show_countries(callback, state, cloud, repository)
            return
        await state.update_data(region=value)
        await state.set_state(Provisioning.image)
        try:
            await _show_images(callback, state, cloud, repository)
        except LinodeError as exc:
            await safe_edit(
                callback.message,
                f"⚠️ <b>Could not load operating systems</b>\n\n{exc.message}",
                reply_markup=menu_keyboard(),
            )
    await safe_answer(callback)


# ── Image step ────────────────────────────────────────────────────────────────

async def _show_images(
    callback: CallbackQuery,
    state: FSMContext,
    cloud: CloudService,
    repository: SQLiteRepository,
    page: int = 1,
) -> None:
    images = await cloud.list_images()
    await state.update_data(images={image.id: image.model_dump() for image in images})
    chunk, page, pages = _page(images, page)

    # ⭐ Smart default: show last-used image as a pinned shortcut
    pinned = []
    if callback.from_user:
        prefs = await repository.get_preferences(callback.from_user.id)
        last = prefs.get("last_image")
        if last and any(img.id == last for img in images):
            pinned = [(f"⭐ Use last: {last}", last)]

    await safe_edit(callback.message, 
        _step(2, 10, "🖼", "Operating system", "Choose the OS to install on your server."),
        reply_markup=paginated_keyboard(
            [(image.label, image.id) for image in chunk], "image", page, pages, "create", pinned=pinned
        ),
    )


@router.callback_query(Provisioning.image, F.data.startswith("image:"))
async def choose_image(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService | None, repository: SQLiteRepository
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    _, action, value = callback.data.split(":", 2)
    try:
        if action == "page":
            await _show_images(callback, state, cloud, repository, int(value))
        elif action == "pick":
            if value not in (await state.get_data()).get("images", {}):
                await safe_answer(callback, "That option has expired.", show_alert=True)
                return
            await state.update_data(image=value)
            await state.set_state(Provisioning.plan)
            await _show_plans(callback, state, cloud)
    except LinodeError as exc:
        await safe_edit(
            callback.message,
            f"⚠️ <b>Could not load provisioning options</b>\n\n{exc.message}",
            reply_markup=menu_keyboard(),
        )
    await safe_answer(callback)


# ── Plan step ─────────────────────────────────────────────────────────────────

async def _show_plans(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService, page: int = 1
) -> None:
    plans = await cloud.list_types()
    usable = [plan for plan in plans if plan.class_ in {"standard", "nanode", ""}]
    await state.update_data(plans={plan.id: plan.model_dump(by_alias=True) for plan in usable})
    chunk, page, pages = _page(usable, page)
    await safe_edit(callback.message, 
        _step(3, 10, "🗂", "Plan", "Choose the hardware plan for your server."),
        reply_markup=paginated_keyboard(
            [(plan_label(plan), plan.id) for plan in chunk], "plan", page, pages, "provback:image"
        ),
    )


@router.callback_query(Provisioning.plan, F.data.startswith("plan:"))
async def choose_plan(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    _, action, value = callback.data.split(":", 2)
    if action == "page":
        await _show_plans(callback, state, cloud, int(value))
    elif action == "pick":
        if value not in (await state.get_data()).get("plans", {}):
            await safe_answer(callback, "That option has expired.", show_alert=True)
            return
        await state.update_data(plan=value)
        await state.set_state(Provisioning.hostname)
        await safe_edit(callback.message,
            _step(4, 10, "🏷", "Hostname", "Letters, numbers, and hyphens only (up to 63 characters)."),
            reply_markup=nav_keyboard("provback:plan"),
        )
    await safe_answer(callback)


# ── Text input steps ──────────────────────────────────────────────────────────

@router.message(Provisioning.hostname, F.text)
async def hostname(message: Message, state: FSMContext) -> None:
    value = message.text.strip().lower()
    if not valid_hostname(value):
        await update_prompt(
            message,
            state,
            "⚠️ That hostname is invalid. Use letters, numbers and hyphens only.",
            reply_markup=nav_keyboard("provback:plan"),
        )
        return
    await state.update_data(hostname=value)
    await state.set_state(Provisioning.password)
    await update_prompt(message, state, 
        _step(5, 10, "🔑", "Root password", "At least 12 characters. It is never stored or logged."),
        reply_markup=nav_keyboard("provback:hostname"),
    )


@router.message(Provisioning.password, F.text)
async def password(message: Message, state: FSMContext, cloud: CloudService | None) -> None:
    value = message.text
    if len(value) < 12:
        await update_prompt(
            message,
            state,
            "⚠️ Use at least 12 characters for the root password.",
            reply_markup=nav_keyboard("provback:hostname"),
        )
        return
    provider_name = cloud.provider_name if cloud else "Your provider"
    await state.update_data(password=value)
    await state.set_state(Provisioning.backups)
    await update_prompt(message, state, 
        "🔒 <b>Password received.</b>\n\n" +
        _step(6, 10, "💾", "Automatic backups", f"{provider_name} will take automatic backups of your server."),
        reply_markup=yes_no_keyboard("backups", "provback:password"),
    )


# ── Toggle steps ──────────────────────────────────────────────────────────────

@router.callback_query(Provisioning.backups, F.data.startswith("backups:"))
async def backups(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    value = callback.data.rsplit(":", 1)[1] == "yes"
    provider_name = cloud.provider_name if cloud else "cloud"
    await state.update_data(backups_enabled=value)
    await state.set_state(Provisioning.private_ip)
    await safe_edit(callback.message, 
        _step(7, 10, "🔒", "Private IP", f"Adds a private IP for communication between {provider_name} servers in the same region."),
        reply_markup=yes_no_keyboard("private", "provback:backups"),
    )
    await safe_answer(callback)


@router.callback_query(Provisioning.private_ip, F.data.startswith("private:"))
async def private_ip(
    callback: CallbackQuery, state: FSMContext, cloud: CloudService | None
) -> None:
    await state.update_data(private_ip=callback.data.endswith("yes"))
    await state.set_state(Provisioning.firewall)
    firewalls = await cloud.list_firewalls() if cloud else []
    await state.update_data(firewalls={str(item.id): item.model_dump() for item in firewalls})
    await safe_edit(callback.message, 
        _step(8, 10, "🛡", "Firewall", "Attach an existing firewall, or skip to use none."),
        reply_markup=optional_keyboard(
            "firewall", [(item.label, str(item.id)) for item in firewalls[:15]], "provback:private"
        ),
    )
    await safe_answer(callback)


@router.callback_query(Provisioning.firewall, F.data.startswith("firewall:pick:"))
async def firewall(callback: CallbackQuery, state: FSMContext, cloud: CloudService | None) -> None:
    value = callback.data.rsplit(":", 1)[1]
    choices = (await state.get_data()).get("firewalls", {})
    if value != "skip" and value not in choices:
        await safe_answer(callback, "That firewall is no longer available.", show_alert=True)
        return
    fw_id: int | str | None = None if value == "skip" else (int(value) if value.isdigit() else value)
    await state.update_data(firewall_id=fw_id)
    await state.set_state(Provisioning.ssh_key)
    keys = await cloud.list_ssh_keys() if cloud else []
    await state.update_data(ssh_keys={str(item.id): item.model_dump() for item in keys})
    await safe_edit(callback.message, 
        _step(9, 10, "🗝", "SSH key", "Add an SSH key for passwordless login, or skip."),
        reply_markup=optional_keyboard(
            "ssh", [(item.label, str(item.id)) for item in keys[:15]], "provback:firewall"
        ),
    )
    await safe_answer(callback)


@router.callback_query(Provisioning.ssh_key, F.data.startswith("ssh:pick:"))
async def ssh_key(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.rsplit(":", 1)[1]
    choices = (await state.get_data()).get("ssh_keys", {})
    if value != "skip" and value not in choices:
        await safe_answer(callback, "That SSH key is no longer available.", show_alert=True)
        return
    key_id: int | str | None = None if value == "skip" else (int(value) if value.isdigit() else value)
    await state.update_data(ssh_key_id=key_id)
    await state.set_state(Provisioning.tags)
    await safe_edit(callback.message, 
        _step(10, 10, "🏷", "Tags", "Enter comma-separated tags (e.g. prod, web), or skip."),
        reply_markup=optional_keyboard("tags", [], "provback:ssh"),
    )
    await safe_answer(callback)


@router.callback_query(Provisioning.tags, F.data == "tags:pick:skip")
async def skip_tags(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(tags=[])
    await _review(callback, state)
    await safe_answer(callback)


@router.message(Provisioning.tags, F.text)
async def tags(message: Message, state: FSMContext) -> None:
    values = [tag.strip() for tag in message.text.split(",") if tag.strip()]
    if len(values) > 10 or any(len(tag) > 50 for tag in values):
        await update_prompt(
            message,
            state,
            "⚠️ Use up to 10 tags, each 50 characters or fewer.",
            reply_markup=optional_keyboard("tags", [], "provback:ssh"),
        )
        return
    await state.update_data(tags=values)
    await _review_message(message, state)


# ── Step-by-step Back navigation ──────────────────────────────────────────────

@router.callback_query(F.data.startswith("provback:"))
async def prov_back(
    callback: CallbackQuery,
    state: FSMContext,
    cloud: CloudService | None,
    repository: SQLiteRepository,
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return
    target = callback.data.split(":", 1)[1]
    data = await state.get_data()
    provider_name = cloud.provider_name

    try:
        if target == "image":
            await state.set_state(Provisioning.image)
            await _show_images(callback, state, cloud, repository)
        elif target == "plan":
            await state.set_state(Provisioning.plan)
            await _show_plans(callback, state, cloud)
        elif target == "hostname":
            await state.set_state(Provisioning.hostname)
            await safe_edit(
                callback.message,
                _step(4, 10, "🏷", "Hostname", "Letters, numbers, and hyphens only (up to 63 characters)."),
                reply_markup=nav_keyboard("provback:plan"),
            )
        elif target == "password":
            await state.set_state(Provisioning.password)
            await safe_edit(
                callback.message,
                _step(5, 10, "🔑", "Root password", "At least 12 characters. It is never stored or logged."),
                reply_markup=nav_keyboard("provback:hostname"),
            )
        elif target == "backups":
            await state.set_state(Provisioning.backups)
            await safe_edit(
                callback.message,
                _step(6, 10, "💾", "Automatic backups", f"{provider_name} will take automatic backups of your server."),
                reply_markup=yes_no_keyboard("backups", "provback:password"),
            )
        elif target == "private":
            await state.set_state(Provisioning.private_ip)
            await safe_edit(
                callback.message,
                _step(7, 10, "🔒", "Private IP", f"Adds a private IP for communication between {provider_name} servers in the same region."),
                reply_markup=yes_no_keyboard("private", "provback:backups"),
            )
        elif target == "firewall":
            await state.set_state(Provisioning.firewall)
            firewalls = data.get("firewalls", {})
            items = [(fw.get("label", fid), fid) for fid, fw in list(firewalls.items())[:15]]
            await safe_edit(
                callback.message,
                _step(8, 10, "🛡", "Firewall", "Attach an existing firewall, or skip to use none."),
                reply_markup=optional_keyboard("firewall", items, "provback:private"),
            )
        elif target == "ssh":
            await state.set_state(Provisioning.ssh_key)
            keys = data.get("ssh_keys", {})
            items = [(k.get("label", kid), kid) for kid, k in list(keys.items())[:15]]
            await safe_edit(
                callback.message,
                _step(9, 10, "🗝", "SSH key", "Add an SSH key for passwordless login, or skip."),
                reply_markup=optional_keyboard("ssh", items, "provback:firewall"),
            )
        elif target == "tags":
            await state.set_state(Provisioning.tags)
            await safe_edit(
                callback.message,
                _step(10, 10, "🏷", "Tags", "Enter comma-separated tags (e.g. prod, web), or skip."),
                reply_markup=optional_keyboard("tags", [], "provback:ssh"),
            )
        elif target == "review":
            await _review(callback, state)
    except LinodeError as exc:
        await safe_edit(
            callback.message,
            f"⚠️ <b>Could not load step</b>\n\n{exc.message}",
            reply_markup=menu_keyboard(),
        )
    await safe_answer(callback)


# ── Review & provision ────────────────────────────────────────────────────────

def _summary(data: dict) -> str:
    tags = ", ".join(escape(tag) for tag in data.get("tags", [])) or "None"
    backups = "✅ Enabled" if data.get("backups_enabled") else "❌ Disabled"
    private = "✅ Yes" if data.get("private_ip") else "❌ No"

    region_id = data.get("region", "")
    region_info = data.get("regions", {}).get(region_id)
    if region_info:
        flag = country_flag(region_info.get("country", ""))
        region_str = f"{flag} {escape(region_info.get('label', region_id))} ({escape(region_id)})"
    else:
        region_str = escape(region_id)

    image_id = data.get("image", "")
    image_info = data.get("images", {}).get(image_id)
    image_str = escape(image_info.get("label", image_id)) if image_info else escape(image_id)

    plan_id = data.get("plan", "")
    plan_info = data.get("plans", {}).get(plan_id)
    if plan_info:
        try:
            plan_str = escape(plan_label(LinodeType.model_validate(plan_info)))
        except Exception:
            plan_str = escape(plan_info.get("label", plan_id))
    else:
        plan_str = escape(plan_id)

    fw_id = data.get("firewall_id")
    if fw_id is not None:
        fw_info = data.get("firewalls", {}).get(str(fw_id))
        fw_str = escape(fw_info.get("label", str(fw_id))) if fw_info else escape(str(fw_id))
    else:
        fw_str = "None"

    key_id = data.get("ssh_key_id")
    if key_id is not None:
        key_info = data.get("ssh_keys", {}).get(str(key_id))
        key_str = escape(key_info.get("label", str(key_id))) if key_info else escape(str(key_id))
    else:
        key_str = "None"

    return (
        f"📋 <b>Review your VPS</b>\n\n"
        f"🏷 Hostname:   <b>{escape(data['hostname'])}</b>\n"
        f"🌍 Region:     {region_str}\n"
        f"🖼 Image:      {image_str}\n"
        f"🗂 Plan:       {plan_str}\n"
        f"💾 Backups:    {backups}\n"
        f"🔒 Private IP: {private}\n"
        f"🛡 Firewall:   {fw_str}\n"
        f"🗝 SSH key:    {key_str}\n"
        f"🏷 Tags:       {tags}"
    )


def _review_keyboard() -> InlineKeyboardBuilder:
    builder = InlineKeyboardBuilder()
    builder.button(text="🚀 Confirm & Create", callback_data="provision:confirm")
    builder.button(text="⭐ Save as Template", callback_data="provision:savetpl")
    builder.adjust(1)
    builder.row(
        InlineKeyboardButton(text="← Back", callback_data="provback:tags"),
        InlineKeyboardButton(text="✖ Cancel", callback_data="cancel"),
    )
    return builder


async def _review(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Provisioning.review)
    await safe_edit(callback.message, _summary(await state.get_data()), reply_markup=_review_keyboard().as_markup())


async def _review_message(message: Message, state: FSMContext) -> None:
    await state.set_state(Provisioning.review)
    await update_prompt(message, state, _summary(await state.get_data()), reply_markup=_review_keyboard().as_markup())


def _creation_progress(step: int, firewall: bool, provider_name: str = "provider") -> str:
    base_steps = [
        "Validating",
        "Sending request",
        "Instance created" if step >= 3 else f"Waiting for {provider_name}",
    ]
    if firewall:
        base_steps.append("Attaching firewall")
    base_steps += ["Booting", "Done"]

    lines = []
    for i, label in enumerate(base_steps, start=1):
        if i < step:
            lines.append(f"✅ {label}")
        elif i == step:
            lines.append(f"⏳ {label}…")
        else:
            lines.append(f"⬜ {label}")
    return "📡 <b>Creating VPS…</b>\n\n" + "\n".join(lines)


@router.callback_query(Provisioning.review, F.data == "provision:confirm")
async def provision(
    callback: CallbackQuery,
    state: FSMContext,
    cloud: CloudService | None,
    repository: SQLiteRepository,
) -> None:
    if cloud is None:
        await safe_answer(callback, "⚙️ Please add your API key in Settings first.", show_alert=True)
        return

    user_id = callback.from_user.id
    if user_id in _IN_FLIGHT_PROVISIONS:
        await safe_answer(callback, "⏳ Provisioning already in progress…")
        return

    data = await state.get_data()
    if "region" not in data or "hostname" not in data:
        await safe_answer(callback, "Provisioning session expired. Please start again.", show_alert=True)
        return

    _IN_FLIGHT_PROVISIONS.add(user_id)
    # Clear wizard state immediately so a double-click cannot re-enter Provisioning.review
    await safe_clear(state)

    has_firewall = bool(data.get("firewall_id"))
    provider_name = cloud.provider_name
    payload: dict = {
        "region": data["region"],
        "image": data["image"],
        "type": data["plan"],
        "label": data["hostname"],
        "root_pass": data["password"],
        "backups_enabled": data["backups_enabled"],
        "private_ip": data["private_ip"],
        "tags": data["tags"],
    }
    if data.get("ssh_key_id") is not None:
        key_id = data["ssh_key_id"]
        payload["authorized_keys"] = [data["ssh_keys"][str(key_id)]["ssh_key"]]
        payload["ssh_key_ids"] = [key_id]

    await safe_edit(callback.message, _creation_progress(1, has_firewall, provider_name))
    await safe_answer(callback)

    try:
        await safe_edit(callback.message, _creation_progress(2, has_firewall, provider_name))
        instance = await cloud.create_instance(payload)
        await safe_edit(callback.message, _creation_progress(3, has_firewall, provider_name))

        step = 4
        fw_warning = ""
        fw_attached = False
        if has_firewall:
            try:
                await cloud.attach_firewall(data["firewall_id"], instance.id)
                fw_attached = True
            except LinodeError as fw_exc:
                fw_warning = f"⚠️ Firewall not attached ({escape(fw_exc.message)})\n"
            await safe_edit(callback.message, _creation_progress(step, has_firewall, provider_name))
            step += 1

        await repository.record_server(user_id, instance.id, instance.label)
        await repository.save_last_choices(user_id, data["region"], data["image"])
        await repository.log_action(
            user_id, cloud.provider_key, "create_vps", instance.label, f"{data['region']} · {data['plan']}"
        )

        public_ip = instance.ipv4[0] if instance.ipv4 else "Pending"
        fw_status = "✅ Firewall attached\n" if fw_attached else fw_warning

        nav_kb = InlineKeyboardBuilder()
        nav_kb.row(
            InlineKeyboardButton(text="🖥 My Servers", callback_data="servers:1"),
            InlineKeyboardButton(text="🏠 Menu", callback_data="menu"),
        )

        await safe_edit(
            callback.message,
            f"🚀 <b>VPS created & booting!</b>\n\n"
            f"✅ Validated\n✅ Request sent\n✅ Instance created\n"
            f"{fw_status}"
            f"⏳ Booting in background…\n\n"
            f"🏷 <b>{escape(instance.label)}</b>  ·  ID <code>{instance.id}</code>\n"
            f"🌍 {escape(instance.region)}\n"
            f"🌐 IPv4: <code>{escape(public_ip)}</code>\n\n"
            f"<i>Your server is completing its initial boot sequence in the background.\n"
            f"We'll notify you here the second it's fully online and ready for SSH.</i>",
            reply_markup=nav_kb.as_markup(),
        )

        # Offload boot monitoring to background worker task
        start_background_task(
            monitor_vps_boot(
                bot=callback.bot,
                chat_id=callback.message.chat.id,
                message_id=callback.message.message_id,
                cloud=cloud,
                instance_id=instance.id,
                label=instance.label,
                region=instance.region,
                has_firewall=has_firewall,
            )
        )
    except LinodeError as exc:
        await safe_edit(callback.message,
            f"❌ <b>VPS was not created</b>\n\n{exc.message}", reply_markup=menu_keyboard()
        )
    finally:
        payload["root_pass"] = None
        _IN_FLIGHT_PROVISIONS.discard(user_id)
