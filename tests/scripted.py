"""A stand-in chat model that plays back scripted replies, so tests never call a real model."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from pydantic import Field

Reply = AIMessage | Callable[[list[BaseMessage]], AIMessage]


class ScriptedModel(BaseChatModel):
    replies: list[Any] = Field(default_factory=list)
    decisions: list[Any] = Field(default_factory=list)
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedModel:  # type: ignore[override]
        return self

    def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:  # type: ignore[override]
        return RunnableLambda(lambda messages: self._next(self.decisions, messages))

    def _generate(
        self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any
    ) -> ChatResult:
        self.calls += 1
        return ChatResult(generations=[ChatGeneration(message=self._next(self.replies, messages))])

    @staticmethod
    def _next(queue: list[Any], messages: Any) -> Any:
        if not queue:
            raise AssertionError("The scripted model ran out of replies.")
        item = queue.pop(0)
        return item(messages) if callable(item) else item


def tool_call(name: str, call_id: str, **args: Any) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def last_quote_id(messages: list[BaseMessage]) -> str:
    for message in reversed(messages):
        if (
            isinstance(message, ToolMessage)
            and message.name == "quote_payout"
            and message.status != "error"
        ):
            return json.loads(str(message.content))["quote_id"]
    raise AssertionError("No quote in the conversation.")
