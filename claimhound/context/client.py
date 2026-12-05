"""A synchronous handle on the context layer's MCP server, and LangChain tools built from it.

The claim graph is synchronous and runs on many threads at once; the MCP client is async. This keeps
one MCP session open on a background event loop and lets any thread call the server's tools through
it. The agent's document tools are whatever the server offers, described as the server describes them.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable
from functools import cache
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool, ToolException
from mcp.client.client import Client
from mcp.server.mcpserver import MCPServer

from claimhound.config import settings


class ContextClient:
    """A synchronous handle on an MCP server: the context layer, or the AgentCore Gateway."""

    def __init__(self, server: str | MCPServer | Callable[[], Any], timeout: float = 60.0) -> None:
        """`server` is a Streamable HTTP URL, an MCPServer to connect to in-process, or a function
        returning a transport (to sign requests to a Gateway, for example)."""
        self.timeout = timeout
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self._ready = threading.Event()
        self._closing: asyncio.Event | None = None
        self._client: Client | None = None
        self._session = asyncio.run_coroutine_threadsafe(self._hold(server), self._loop)
        if not self._ready.wait(timeout):
            raise TimeoutError(f"Could not connect to the context layer at {server!r}.")
        if self._session.done():  # it connected and failed, or failed to connect
            self._session.result()
        self.tools = self._run(self._connected().list_tools()).tools

    async def _hold(self, server: str | MCPServer | Callable[[], Any]) -> None:
        """Keep the session open in one task, as the MCP client's task groups require."""
        self._closing = asyncio.Event()
        target = server if isinstance(server, str | MCPServer) else server()
        try:
            async with Client(target) as client:
                self._client = client
                self._ready.set()
                await self._closing.wait()
        finally:
            self._ready.set()

    def call(self, name: str, arguments: dict[str, Any]) -> str:
        result = self._run(self._connected().call_tool(name, arguments))
        parts = [getattr(part, "text", "") for part in result.content]
        if result.is_error:
            raise ToolException("\n".join(parts))
        structured = result.structured_content
        if structured is not None:  # lists arrive wrapped as {"result": [...]}
            payload = (
                structured.get("result", structured)
                if set(structured) == {"result"}
                else structured
            )
            return json.dumps(payload, indent=1)
        return "\n".join(parts)

    def langchain_tools(self) -> list[BaseTool]:
        return [
            self._as_tool(tool.name, tool.description or "", tool.input_schema)
            for tool in self.tools
        ]

    def close(self) -> None:
        if self._closing is not None:
            self._loop.call_soon_threadsafe(self._closing.set)
            self._session.result(self.timeout)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(self.timeout)

    def _as_tool(self, name: str, description: str, schema: dict[str, Any]) -> BaseTool:
        def call(**arguments: Any) -> str:
            return self.call(name, arguments)

        return StructuredTool.from_function(
            func=call, name=name, description=description, args_schema=schema
        )

    def _connected(self) -> Client:
        if self._client is None:
            raise RuntimeError("The context layer is not connected.")
        return self._client

    def _run(self, coroutine: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result(self.timeout)


def parse(text: str) -> Any:
    """Tool results arrive as JSON text."""
    return json.loads(text)


@cache
def default_context() -> ContextClient:
    """The context layer at CLAIMHOUND_CONTEXT_URL, or the server itself in-process when that's unset.

    Either way the agent talks MCP to it; in-process just skips the network.
    """
    if settings().context_url:
        return ContextClient(settings().context_url)
    from claimhound.context.server import server

    return ContextClient(server)
