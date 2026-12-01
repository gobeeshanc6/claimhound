"""Settings, read from the environment and `.env`."""

from functools import cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = Field(
        default="sqlite:///claimhound.db", validation_alias=AliasChoices("DATABASE_URL")
    )
    api_url: str = Field(
        default="http://127.0.0.1:8000", validation_alias=AliasChoices("CLAIMHOUND_API_URL")
    )
    # The claim agent's key for the backend's agent routes (sent as X-API-Key).
    api_key: str = Field(default="", validation_alias=AliasChoices("CLAIMHOUND_API_KEY"))
    openrouter_api_key: str = Field(default="", validation_alias=AliasChoices("OPENROUTER_API_KEY"))
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    agent_model: str = Field(
        default="anthropic/claude-haiku-5.5",
        validation_alias=AliasChoices("CLAIMHOUND_AGENT_MODEL"),
    )
    agent_max_steps: int = 24


@cache
def settings() -> Settings:
    return Settings()
