from __future__ import annotations

from functools import lru_cache
from typing import Annotated, List

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    bot_token: str
    admin_ids: Annotated[List[int], NoDecode] = []
    database_url: str = "sqlite+aiosqlite:///./data/bot.db"
    redis_url: str = ""
    yookassa_provider_token: str = ""
    yookassa_shop_id: str = ""
    yookassa_secret_key: str = ""
    privacy_policy_url: str = "https://example.com/privacy"
    support_contact: str = "@admin"
    webapp_url: str = ""
    bot_username: str = ""
    allow_insecure_dev_auth: bool = False
    allow_demo_payment: bool = False
    enable_docs: bool = False

    @field_validator("admin_ids", mode="before")
    @classmethod
    def parse_admin_ids(cls, v: object) -> List[int]:
        if isinstance(v, list):
            return [int(x) for x in v]
        if isinstance(v, int):
            return [v]
        if isinstance(v, str):
            return [int(x.strip()) for x in v.split(",") if x.strip()]
        return []

    @property
    def online_payment_enabled(self) -> bool:
        return bool(self.yookassa_provider_token.strip())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
