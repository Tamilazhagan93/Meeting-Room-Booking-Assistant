"""MCP client: connects to the server over stdio, lists tools, converts them to
tool definitions (name, description, input_schema), calls them, and closes cleanly."""
import os
import re
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_PATH = Path(__file__).resolve().parent / "server.py"


@dataclass
class ToolOutcome:
    text: str
    is_error: bool


class MCPClient:
    def __init__(self, server_script=SERVER_PATH, env=None):
        self._params = StdioServerParameters(
            command=sys.executable,
            args=[str(server_script)],
            env={**os.environ, **(env or {})},   # passes TODAY etc. to the server
        )
        self._stack = AsyncExitStack()
        self.session = None

    async def connect(self):
        read, write = await self._stack.enter_async_context(stdio_client(self._params))
        self.session = await self._stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()

    async def list_claude_tools(self):
        """MCP tool  ->  generic tool dict (the agent wraps it for its LLM): {name, description, input_schema}."""
        result = await self.session.list_tools()
        return [{"name": t.name,
                 "description": t.description or "",
                 "input_schema": t.inputSchema} for t in result.tools]

    async def call_tool(self, name, arguments):
        result = await self.session.call_tool(name, arguments)
        text = "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")
        if result.isError:   # drop the SDK's "Error executing tool x:" prefix -> clean reason
            text = re.sub(r"^Error executing tool \w+:\s*", "", text)
        return ToolOutcome(text=text, is_error=bool(result.isError))

    async def close(self):
        await self._stack.aclose()          # closes session, then stops the server process

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *exc):
        await self.close()
