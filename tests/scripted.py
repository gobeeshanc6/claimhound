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


class LabelledModel(BaseChatModel):
    """A stand-in that decides each claim as its label says. It keeps no script, so many claim agents
    can share it at once; it also records how many of them were calling it at the same moment."""

    labels: dict[str, Any] = Field(default_factory=dict)
    delay: float = 0.0
    in_flight: int = 0
    peak: int = 0

    @property
    def _llm_type(self) -> str:
        return "labelled"

    def bind_tools(self, tools: Any, **kwargs: Any) -> LabelledModel:  # type: ignore[override]
        return self

    def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:  # type: ignore[override]
        return RunnableLambda(self._decide)

    def _generate(
        self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any
    ) -> ChatResult:
        import time

        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            time.sleep(self.delay)
            label = self._label(messages)
            quoted = any(isinstance(m, ToolMessage) for m in messages)
            if label["decision"] == "approve" and not quoted:
                lines = [{"line_no": int(n), "category": c} for n, c in label["categories"].items()]
                reply = tool_call("quote_payout", "q1", lines=lines)
            else:
                reply = AIMessage("I have what I need.")
            return ChatResult(generations=[ChatGeneration(message=reply)])
        finally:
            self.in_flight -= 1

    def _decide(self, messages: list[BaseMessage]) -> Any:
        from claimhound.agent.graph import ClaimDecision

        label = self._label(messages)
        return ClaimDecision(
            rationale=label["reason"],
            decision=label["decision"],
            reason_code=label["reason_code"],
            clause=label["clause"],
            quote_id=last_quote_id(messages) if label["decision"] == "approve" else None,
        )

    def _label(self, messages: list[BaseMessage]) -> dict[str, Any]:
        claim = next(
            str(m.content) for m in messages if "Here is the claim to assess" in str(m.content)
        )
        claim_id = json.loads(claim.split("\n\n", 1)[1])["id"]
        return self.labels[claim_id.split("-", 1)[1] if claim_id.startswith("EV") else claim_id]
