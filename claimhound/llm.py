"""Chat models, reached through OpenRouter so any provider's model can be swapped in by name."""

from __future__ import annotations

from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI

from claimhound.config import Settings


def chat_model(
    settings: Settings, model: str | None = None, max_tokens: int = 4096
) -> BaseChatModel:
    """A chat model on OpenRouter. `max_tokens` caps each reply, so a call never reserves credit
    for the model's full output length."""
    if not settings.openrouter_api_key:
        raise RuntimeError("Set OPENROUTER_API_KEY in .env to run the agent against a real model.")
    return ChatOpenAI(
        model=model or settings.agent_model,
        api_key=settings.openrouter_api_key,  # type: ignore[arg-type]
        base_url=settings.openrouter_base_url,
        max_completion_tokens=max_tokens,
        timeout=120,
        max_retries=2,
    )
