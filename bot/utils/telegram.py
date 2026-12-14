"""Telegram message edit and callback helpers that swallow benign API errors."""

from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message


async def safe_edit(
    message: Message,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    **kwargs: Any,
) -> None:
    """Edit a message, silently ignoring 'message is not modified' errors.

    Telegram raises a 400 Bad Request if the new content is identical to the
    current content. This happens legitimately when a user retries an action
    after a transient network failure and the error message is already shown.
    """
    try:
        await message.edit_text(text, reply_markup=reply_markup, **kwargs)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return  # content already matches — no-op is correct behaviour
        raise


async def safe_answer(
    callback: CallbackQuery,
    text: str | None = None,
    show_alert: bool = False,
    **kwargs: Any,
) -> None:
    """Answer a callback query, silently ignoring 'query is too old' errors.

    Telegram requires callback queries to be answered within ~10 seconds.
    When the Linode API is slow (e.g. during a DNS outage) the handler can
    exceed this window, making callback.answer() raise TelegramBadRequest with
    'query is too old and response timeout expired or query ID is invalid'.
    """
    try:
        await callback.answer(text, show_alert=show_alert, **kwargs)
    except TelegramBadRequest as exc:
        if "query is too old" in str(exc).lower() or "query id is invalid" in str(exc).lower():
            return  # callback already expired — nothing useful we can do
        raise


async def update_prompt(
    message: Message,
    state: Any,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Delete the user's text message and update the original inline prompt."""
    try:
        await message.delete()
    except Exception:
        pass

    data = await state.get_data()
    prompt_msg_id = data.get("prompt_msg_id")
    if prompt_msg_id:
        try:
            await message.bot.edit_message_text(
                text,
                chat_id=message.chat.id,
                message_id=prompt_msg_id,
                reply_markup=reply_markup,
            )
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            # If the message was deleted or can't be edited, fallback to send

    # Fallback if prompt_msg_id is missing or edit fails
    sent = await message.answer(text, reply_markup=reply_markup)
    await state.update_data(prompt_msg_id=sent.message_id)


# Keys that must survive state.clear() — the user's API credentials
_PERSISTENT_KEYS = ("linode_token", "do_token", "hetzner_token", "vultr_token", "active_provider")


async def safe_clear(state: Any) -> None:
    """Clear FSM state while keeping the user's stored API credentials."""
    data = await state.get_data()
    preserved = {k: data[k] for k in _PERSISTENT_KEYS if k in data and data[k]}
    await state.clear()
    if preserved:
        await state.update_data(**preserved)

