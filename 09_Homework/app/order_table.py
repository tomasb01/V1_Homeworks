"""Bonus: structured output. One week's order as DATA (a table in the page), not as prose.

The agent is still `order-agent` from .claude/agents/order-agent.md and still takes its numbers only from the MCP tools.
The only thing added here is `output_format`: the SDK makes the final answer a JSON object that fits ORDER_SCHEMA.
"""

import contextlib
import re
from collections.abc import Callable
from dataclasses import replace

from claude_agent_sdk import ResultMessage, SystemMessage, query

from app import runner

WEEK = re.compile(r"^\d{4}-\d{2}-\d{2}$")

ORDER_SCHEMA = {
    "type": "object",
    "properties": {
        "found": {"type": "boolean", "description": "false when there is no order for that week"},
        "week_start": {"type": "string"},
        "status": {"type": "string", "description": "draft, approved, sent or rejected"},
        "note": {"type": "string"},
        "total_czk": {"type": "number"},
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "supplier": {"type": "string"}, "ingredient": {"type": "string"},
                    "qty": {"type": "number"}, "unit": {"type": "string"}, "price_czk": {"type": "number"},
                },
                "required": ["supplier", "ingredient", "qty", "unit", "price_czk"],
            },
        },
        "message": {"type": "string", "description": "a short sentence when the order was not found"},
    },
    "required": ["found", "week_start"],
}


async def fetch_order(week_start: str, query_fn: Callable = query) -> dict:
    """Returns {"order": {...}, "cost_usd": x, "seconds": y} or {"error": "..."}; never raises."""
    week_start = (week_start or "").strip()
    if not WEEK.match(week_start):
        return {"error": "Zadejte pondělí týdne ve tvaru RRRR-MM-DD, například 2026-12-28."}
    options = replace(runner.build_options("order-agent"), output_format={"type": "json_schema", "schema": ORDER_SCHEMA},
                      include_partial_messages=False)
    prompt = (f"Zjisti objednávku na týden začínající {week_start}: zavolej get_order a vrať její údaje přesně tak, "
              "jak je nástroj vrátil. Když objednávka neexistuje, vrať found=false a nic nedoplňuj.")
    try:
        async with contextlib.aclosing(query_fn(prompt=prompt, options=options)) as stream:
            async for message in stream:
                if isinstance(message, SystemMessage) and message.subtype == "init":
                    servers = {s.get("name"): s.get("status") for s in (message.data.get("mcp_servers") or [])}
                    if servers.get("restaurant-data") != "connected":
                        return {"error": ("MCP server 'restaurant-data' neběží, takže nemám odkud vzít objednávky. "
                                          "Zkontrolujte .mcp.json a příkaz 'uv run python -m mcp_server.server' (viz README).")}
                elif isinstance(message, ResultMessage):
                    if message.is_error:
                        return {"error": runner.RESULT_PROBLEMS.get(message.subtype) or message.result or "Agent skončil chybou."}
                    order = message.structured_output
                    if not isinstance(order, dict) or "found" not in order:
                        return {"error": "Agent nevrátil objednávku ve strukturované podobě. Zkuste to znovu."}
                    return {"order": order, "cost_usd": message.total_cost_usd or 0.0,
                            "seconds": round((message.duration_ms or 0) / 1000, 1)}
    except Exception as error:  # noqa: BLE001 - the page must get a message
        return {"error": runner.explain_failure(error)}
    return {"error": "Agent neodpověděl."}
