"""Account and billing information screen."""

from html import escape

from aiogram import F, Router
from aiogram.types import CallbackQuery

from bot.keyboards.common import menu_keyboard
from bot.services.base import CloudService
from bot.services.errors import LinodeError
from bot.utils.cost import estimate_monthly_cost
from bot.utils.telegram import safe_answer, safe_edit

router = Router(name="account")


def _fmt_bytes(b: int) -> str:
    """Convert bytes to a human-readable TB/GB/MB string."""
    if b >= 1_000_000_000_000:
        return f"{b / 1_000_000_000_000:.2f} TB"
    if b >= 1_000_000_000:
        return f"{b / 1_000_000_000:.1f} GB"
    if b >= 1_000_000:
        return f"{b / 1_000_000:.0f} MB"
    return f"{b} B"


def _fmt_gb(gb: int) -> str:
    if gb >= 1000 and gb % 1000 == 0:
        return f"{gb // 1000} TB"
    if gb >= 1000:
        return f"{gb / 1000:.2f} TB"
    return f"{gb} GB"


@router.callback_query(F.data == "billing")
async def billing(callback: CallbackQuery, cloud: CloudService | None) -> None:
    await safe_answer(callback)
    if cloud is None:
        await safe_edit(
            callback.message,
            "⚙️ <b>No API key set.</b>\n\nGo to <b>⚙️ Settings</b> to add your API key first.",
            reply_markup=menu_keyboard(),
        )
        return
    try:
        import asyncio
        account, transfer, cost = await asyncio.gather(
            cloud.get_account(),
            cloud.get_transfer(),
            estimate_monthly_cost(cloud),
        )
    except LinodeError as exc:
        await safe_edit(
            callback.message,
            f"⚠️ <b>Could not load billing info</b>\n\n{exc.message}",
            reply_markup=menu_keyboard(),
        )
        return

    # Balance line
    if account.balance < 0:
        balance_line = f"💚 Credit          <code>${abs(account.balance):.2f}</code>"
    elif account.balance > 0:
        balance_line = f"🔴 Balance owed    <code>${account.balance:.2f}</code>"
    else:
        balance_line = "💰 Balance         <code>$0.00</code>"

    uninv_sign = "" if account.balance_uninvoiced >= 0 else "-"
    company_line = f"\n🏢 {escape(account.company)}" if account.company else ""

    text = (
        f"💳 <b>Account &amp; Billing</b>  ·  {cloud.provider_badge}\n\n"
        f"📧 {escape(account.email)}{company_line}\n\n"
        f"{balance_line}\n"
        f"📅 Uninvoiced      <code>{uninv_sign}${abs(account.balance_uninvoiced):.2f}</code>  "
        f"<i>← running this month</i>\n"
    )

    if cost is not None:
        text += (
            f"💸 Est. Monthly    <code>${cost.total_monthly:.2f}/mo</code>  "
            f"<i>({cost.running_count}/{cost.instance_count} servers running)</i>\n"
        )

    # Show Linode promotions (free credits) if present
    if account.active_promotions:
        text += "\n🎁 <b>Promotions / Free Credit</b>\n"
        for promo in account.active_promotions:
            remaining = escape(str(promo.get("credit_remaining", "0.00")))
            monthly_cap_raw = promo.get("credit_monthly_cap", "0.00")
            summary = escape(str(promo.get("summary") or promo.get("description", "Promotion")))
            description = escape(str(promo.get("description", "")))
            expire = str(promo.get("expire_dt", ""))
            expire_str = f"  <i>expires {escape(expire[:10])}</i>" if expire else ""

            text += f"\n   🏷 <b>{summary}</b>\n   💵 <b>${remaining}</b> remaining"
            try:
                if monthly_cap_raw and float(monthly_cap_raw) > 0:
                    text += f"  (up to ${escape(str(monthly_cap_raw))}/mo)"
            except (TypeError, ValueError):
                pass
            text += f"{expire_str}\n"
            if description:
                text += f"   <i>{description}</i>\n"

    # Transfer section (only meaningful for Linode; DO returns zeros)
    if transfer.quota > 0:
        used_pct = round(transfer.used / transfer.quota * 100) if transfer.quota else 0
        remaining_tb = max(0, transfer.quota - transfer.used)
        text += (
            f"\n📡 Transfer quota  <code>{_fmt_gb(transfer.quota)}</code>\n"
            f"   Used           <code>{_fmt_gb(transfer.used)}</code>  ({used_pct}%)\n"
            f"   Remaining      <code>{_fmt_gb(remaining_tb)}</code>\n\n"
            f"⬆️ Out  {_fmt_bytes(transfer.bytes_out)}   "
            f"⬇️ In  {_fmt_bytes(transfer.bytes_in)}"
        )

    await safe_edit(callback.message, text, reply_markup=menu_keyboard())
