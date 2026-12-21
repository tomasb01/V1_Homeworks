"""The graph's connection to the MCP server (the restaurant's data and rules).

    async with McpSession() as mcp:
        menu = await mcp.call("get_menu", week_start="2026-12-28")     # parsed JSON
        tools = mcp.langchain_tools(["search_catalog"])                # for an agent

One connection for a whole run. A tool that fails raises McpToolError with the server's own
message (the model-readable text from service.py): the graph turns it into something the model can
fix, or into a clear failure. It never passes for data.

Where the server is: MCP_URL (a running server over HTTP, as in the cluster), otherwise this
process starts it over stdio with the same database and settings.
"""

import json
import os
import sys
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PASS_TO_SERVER = ("RESTAURANT_DB", "RESTAURANT_DOCS", "RESTAURANT_SEARCH", "LITELLM_BASE_URL", "LITELLM_API_KEY",
                  "EMBED_ALIAS", "PGPASSWORD", "PATH", "HOME")


class McpToolError(Exception):
    """The MCP server refused or failed a call. The message is the server's."""


def default_config() -> dict:
    if os.environ.get("MCP_URL"):
        return {"mcpServers": {"restaurant": {"url": os.environ["MCP_URL"]}}}
    env = {k: os.environ[k] for k in PASS_TO_SERVER if k in os.environ}
    env.setdefault("FASTMCP_LOG_LEVEL", os.environ.get("FASTMCP_LOG_LEVEL", "WARNING"))  # no banner noise in the chef's terminal
    return {"mcpServers": {"restaurant": {"command": sys.executable, "args": ["-m", "restaurant.mcp_server"],
                                          "cwd": str(ROOT), "env": env}}}


class McpSession:
    def __init__(self, config: dict | None = None):
        self.config = config or default_config()
        self._adapter, self._tools = None, {}

    async def __aenter__(self) -> "McpSession":
        from langchain.mcp import MCPAdapter

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")   # the adapter is in beta and says so on every import
            self._adapter = MCPAdapter(self.config)
            await self._adapter.__aenter__()
            try:
                self._tools = {t.name: t for t in await self._adapter.list_tools()}
            except BaseException:
                await self._adapter.__aexit__(None, None, None)
                raise
        return self

    async def __aexit__(self, *exc) -> None:
        await self._adapter.__aexit__(*exc)

    def langchain_tools(self, names: list[str] | None = None) -> list:
        return [t for n, t in self._tools.items() if names is None or n in names]

    async def call(self, name: str, **args):
        tool = self._tools.get(name)
        if tool is None:
            raise McpToolError(f"The MCP server has no tool {name!r}. It has: {', '.join(sorted(self._tools))}")
        message = await tool.ainvoke({"type": "tool_call", "name": name, "args": args, "id": f"call-{name}"})
        content = message.content
        text = content if isinstance(content, str) else "".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
        if message.status == "error":
            raise McpToolError(text)
        try:
            return json.loads(text)
        except ValueError:
            raise McpToolError(f"{name} returned something that is not JSON: {text[:200]}") from None
