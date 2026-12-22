from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Everything comes from the environment. See .env.example."""

    model_config = SettingsConfigDict(env_prefix="MUEVETE_", env_file=".env")

    environment: Literal["local", "dev", "prod"] = "local"
    database_url: SecretStr
    # Salts the daily hash that stands for a phone. Without it, whoever reads the
    # database could test guesses, so there is no default.
    contributor_secret: SecretStr = Field(min_length=32)
    pool_size: int = 5
    # Origins of the web client. The mobile app does not need CORS.
    web_origins: list[str] = []
    # Writes accepted per address and hour. High on purpose: mobile carriers put
    # thousands of phones behind one address.
    writes_per_hour: int = 240
