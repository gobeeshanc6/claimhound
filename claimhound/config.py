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
        default="http://127.0.0.1:8010", validation_alias=AliasChoices("CLAIMHOUND_API_URL")
    )
    # The claim agent's key for the backend's agent routes (sent as X-API-Key).
    api_key: str = Field(default="", validation_alias=AliasChoices("CLAIMHOUND_API_KEY"))
    # Signs handlers' sign-in tokens. Set it in production; without one each process makes its own.
    secret_key: str = Field(default="", validation_alias=AliasChoices("CLAIMHOUND_SECRET"))
    # The password the seed gives each claims handler (local and demo use only).
    handler_password: str = Field(
        default="kibble-handler", validation_alias=AliasChoices("CLAIMHOUND_HANDLER_PASSWORD")
    )
    openrouter_api_key: str = Field(default="", validation_alias=AliasChoices("OPENROUTER_API_KEY"))
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    agent_model: str = Field(
        default="anthropic/claude-haiku-5.5",
        validation_alias=AliasChoices("CLAIMHOUND_AGENT_MODEL"),
    )
    agent_max_steps: int = 24
    # The context layer's MCP server; unset, the agent runs it in-process.
    context_url: str = Field(default="", validation_alias=AliasChoices("CLAIMHOUND_CONTEXT_URL"))
    screen_model: str = Field(
        default="anthropic/claude-haiku-5.5",
        validation_alias=AliasChoices("CLAIMHOUND_SCREEN_MODEL"),
    )
    copilot_model: str = Field(
        default="anthropic/claude-haiku-5.5",
        validation_alias=AliasChoices("CLAIMHOUND_COPILOT_MODEL"),
    )
    improver_model: str = Field(
        default="anthropic/claude-sonnet-5.5",
        validation_alias=AliasChoices("CLAIMHOUND_IMPROVER_MODEL"),
    )
    # The models the improver may move the claim agent to.
    improver_models: list[str] = [
        "anthropic/claude-haiku-5.5",
        "openai/gpt-6-luna",
        "deepseek/deepseek-v4.1-flash",
        "google/gemini-3.5-flash-lite",
    ]
    # The most an improvement round may spend on model calls, evaluations included.
    improver_budget_usd: float = Field(
        default=2.0, validation_alias=AliasChoices("CLAIMHOUND_IMPROVER_BUDGET")
    )
    judge_model: str = Field(
        default="anthropic/claude-sonnet-5.5",
        validation_alias=AliasChoices("CLAIMHOUND_JUDGE_MODEL"),
    )
    # Whether opening the Postgres checkpointer creates its tables. Deployed, migrations run once
    # as a deploy step instead: many agent sessions starting at once would contend on them.
    checkpoint_setup: bool = Field(
        default=True, validation_alias=AliasChoices("CLAIMHOUND_CHECKPOINT_SETUP")
    )
    # Local checkpoints for the claim graph when DATABASE_URL is SQLite.
    checkpoint_path: str = Field(
        default="checkpoints.db", validation_alias=AliasChoices("CLAIMHOUND_CHECKPOINTS")
    )
    # On AWS: the agent service's AgentCore Runtime, which the backend invokes instead of a URL.
    agent_runtime_arn: str = Field(
        default="", validation_alias=AliasChoices("CLAIMHOUND_AGENT_RUNTIME_ARN")
    )
    # On AWS: the AgentCore Gateway the claim agent reaches the backend through, its target's name
    # (the prefix of its tools' names) and the region to sign requests for.
    gateway_url: str = Field(default="", validation_alias=AliasChoices("CLAIMHOUND_GATEWAY_URL"))
    gateway_target: str = Field(
        default="claimhound-api", validation_alias=AliasChoices("CLAIMHOUND_GATEWAY_TARGET")
    )
    aws_region: str = Field(default="us-east-1", validation_alias=AliasChoices("AWS_REGION"))
    # The agent service, which the backend tells when a handler reviews a paused claim.
    agent_service_url: str = Field(
        default="", validation_alias=AliasChoices("CLAIMHOUND_AGENT_URL")
    )


@cache
def settings() -> Settings:
    return Settings()
