from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder


def paginated_keyboard(
    items: Sequence[tuple[str, str]],
    prefix: str,
    page: int,
    pages: int,
    back: str,
    pinned: list[tuple[str, str]] | None = None,
) -> InlineKeyboardMarkup:
    """Paginated list with optional pinned shortcut buttons at the top."""
    builder = InlineKeyboardBuilder()
    if pinned:
        for label, value in pinned:
            builder.button(text=label[:60], callback_data=f"{prefix}:pick:{value}")
    for label, value in items:
        builder.button(text=label[:60], callback_data=f"{prefix}:pick:{value}")
    builder.adjust(1)
    navigation: list[InlineKeyboardButton] = []
    if page > 1:
        navigation.append(InlineKeyboardButton(text="‹", callback_data=f"{prefix}:page:{page - 1}"))
    navigation.append(InlineKeyboardButton(text=f"{page}/{pages}", callback_data="noop"))
    if page < pages:
        navigation.append(InlineKeyboardButton(text="›", callback_data=f"{prefix}:page:{page + 1}"))
    builder.row(*navigation)
    builder.row(
        InlineKeyboardButton(text="← Back", callback_data=back),
        InlineKeyboardButton(text="✖ Cancel", callback_data="cancel"),
    )
    return builder.as_markup()


def optional_keyboard(prefix: str, items: Sequence[tuple[str, str]], back: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⏭ Skip (optional)", callback_data=f"{prefix}:pick:skip")
    for label, value in items:
        builder.button(text=label[:60], callback_data=f"{prefix}:pick:{value}")
    builder.adjust(1)
    builder.row(
        InlineKeyboardButton(text="← Back", callback_data=back),
        InlineKeyboardButton(text="✖ Cancel", callback_data="cancel"),
    )
    return builder.as_markup()
