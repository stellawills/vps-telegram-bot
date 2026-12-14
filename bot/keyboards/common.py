from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder


def nav_keyboard(back: str = "menu", cancel: str = "cancel") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="← Back", callback_data=back),
        InlineKeyboardButton(text="✖ Cancel", callback_data=cancel),
    )
    return builder.as_markup()


def menu_keyboard(
    server_count: int | None = None,
    switch_button: tuple[str, str] | None = None,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="＋ Create VPS", callback_data="create"))
    servers_label = f"🖥 My Servers ({server_count})" if server_count is not None else "🖥 My Servers"
    builder.row(InlineKeyboardButton(text=servers_label, callback_data="servers:1"))
    builder.row(
        InlineKeyboardButton(text="🛡 Firewalls", callback_data="firewalls"),
        InlineKeyboardButton(text="⚡ Templates", callback_data="templates"),
    )
    builder.row(
        InlineKeyboardButton(text="💳 Billing", callback_data="billing"),
        InlineKeyboardButton(text="📜 History", callback_data="history"),
    )
    if switch_button:
        builder.row(InlineKeyboardButton(text=switch_button[0], callback_data=switch_button[1]))
    builder.row(InlineKeyboardButton(text="⚙️ Settings", callback_data="settings"))
    return builder.as_markup()


def yes_no_keyboard(prefix: str, back: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Yes", callback_data=f"{prefix}:yes")
    builder.button(text="❌ No", callback_data=f"{prefix}:no")
    builder.adjust(2)
    builder.row(
        InlineKeyboardButton(text="← Back", callback_data=back),
        InlineKeyboardButton(text="✖ Cancel", callback_data="cancel"),
    )
    return builder.as_markup()
