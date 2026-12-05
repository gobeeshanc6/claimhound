"""The agent service on Amazon Bedrock AgentCore Runtime.

AgentCore Runtime calls one entrypoint, `/invocations`, with a JSON payload naming the action (see
`AgentOperations.handle`). Long work runs on a background thread registered as an async task, so the
Runtime reports the session as busy and keeps it alive until the work is done.

    uv run python -m claimhound.agent.runtime     # serves /invocations and /ping on port 8080
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from contextlib import ExitStack
from typing import Any

from claimhound.secrets import load_secrets

load_secrets()  # before anything reads the settings

from bedrock_agentcore.runtime import BedrockAgentCoreApp  # noqa: E402

from claimhound.agent.operations import AgentOperations, open_operations  # noqa: E402
from claimhound.config import settings  # noqa: E402

log = logging.getLogger(__name__)
app = BedrockAgentCoreApp()

_services = ExitStack()
_ops: AgentOperations | None = None
_lock = threading.Lock()


def operations() -> AgentOperations:
    """The service's graphs, built on the first request and kept for the life of the session."""
    global _ops
    with _lock:
        if _ops is None:
            _ops = _services.enter_context(open_operations(settings()))
        return _ops


def spawn(work: Callable[..., Any], *args: Any) -> None:
    """Run work on a thread that AgentCore knows about, so the session stays alive until it ends."""
    task_id = app.add_async_task(getattr(work, "__name__", "work"))

    def run() -> None:
        try:
            work(*args)
        except Exception:
            log.exception("Background work failed")
        finally:
            app.complete_async_task(task_id)

    threading.Thread(target=run, daemon=True).start()


@app.entrypoint
def invoke(payload: dict[str, Any]) -> dict[str, Any]:
    return operations().handle(payload, spawn)


if __name__ == "__main__":
    app.run()
