"""Application configuration loaded from the environment."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    telegram_bot_token: SecretStr
    linode_api_token: SecretStr | None = None  # Legacy — users now set keys in Settings
    database_path: Path = Path("database/linode_bot.sqlite3")
    log_level: str = "INFO"
    allowed_user_ids: set[int] = Field(default_factory=set)
    linode_base_url: str = "https://api.linode.com/v4"
    request_timeout_seconds: float = 30.0
    host: str = "0.0.0.0"
    port: int = Field(default=8080, validation_alias="PORT")
    webhook_url: str | None = None
    webhook_secret: SecretStr | None = None
    rate_limit_per_second: float = 3.0

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True
    )

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def parse_user_ids(cls, value: object) -> set[int]:
        if value in (None, ""):
            return set()
        if isinstance(value, int):
            return {value}
        if isinstance(value, str):
            return {int(part.strip()) for part in value.split(",") if part.strip()}
        return set(value)  # type: ignore[arg-type]


@lru_cache
def get_settings() -> Settings:
    return Settings()
