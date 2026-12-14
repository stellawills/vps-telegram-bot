from bot.services.errors import friendly_api_error


def test_known_error_is_safe() -> None:
    error = friendly_api_error(401, "do not expose raw backend details")
    assert "authentication failed" in error.message.lower()
    assert "raw" not in error.message
