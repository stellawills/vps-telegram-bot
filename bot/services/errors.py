"""Safe, user-facing errors raised by the Linode service layer."""

from dataclasses import dataclass


@dataclass(slots=True)
class LinodeError(Exception):
    message: str
    status_code: int | None = None

    def __str__(self) -> str:
        return self.message


def friendly_api_error(status: int, detail: str = "") -> LinodeError:
    messages = {
        401: "Linode authentication failed. Please check your API token in Settings.",
        403: "This Linode token does not have permission for that action.",
        404: "That Linode resource was not found. It may have been removed already.",
        429: "Linode is receiving too many requests. Please try again shortly.",
    }
    if status in messages:
        return LinodeError(messages[status], status)
    if status in {400, 422} and detail:
        return LinodeError(detail, status)
    return LinodeError("Linode could not complete that request. Please try again.", status)
