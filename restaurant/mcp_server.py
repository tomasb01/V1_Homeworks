"""MCP server: the only door the agent has to the restaurant's data.

    uv run python -m restaurant.mcp_server            # stdio: a client starts it
    uv run python -m restaurant.mcp_server --http     # Streamable HTTP on :8010/mcp

Each tool is a thin wrapper: it opens the database, calls a function from
service.py and turns a ServiceError into a ToolError, which the model reads
and can react to. The server holds NO business rules of its own.

Not here on purpose: approving or rejecting an order. Only the chef does that,
outside the agent (see service.approve_order). The agent can create a draft;
send_order refuses anything the chef has not approved.
"""

import os
import sys
from contextlib import closing

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field

from restaurant import rag, service
from restaurant.db import connect

mcp = FastMCP("vinohradske-dobroty")

READ_ONLY = {"readOnlyHint": True}


def _call(fn, *args, **kwargs):
    """Run a service function on a fresh connection; show its errors to the model."""
    try:
        with closing(connect()) as conn:
            return fn(conn, *args, **kwargs)
    except service.ServiceError as e:
        raise ToolError(str(e)) from None


class OrderLine(BaseModel):
    """One line of a draft order."""

    supplier: str = Field(description="Supplier name exactly as returned by search_catalog, e.g. 'Řeznictví Dvořák'")
    ingredient: str = Field(description="Ingredient name, e.g. 'kachní stehno'")
    qty: float = Field(gt=0, description="Quantity in the ingredient's unit (kg, l or ks). "
                                         "Must be a whole number of the supplier's packs (see pack_size).")
    replaces: str | None = Field(default=None, description="Set ONLY when you buy this ingredient INSTEAD of the one "
                                 "a recipe calls for: the name of the original ingredient. The server refuses a "
                                 "replacement that adds an allergen.")
    needed_qty: float | None = Field(default=None, ge=0, description="Filled in by the planner, leave empty.")
    min_qty: float | None = Field(default=None, ge=0, description="Filled in by the planner, leave empty.")
    reason: str = Field(min_length=1, description="Why this quantity: expected portions, stock, supplier choice. "
                                                  "The chef reads it. Say which numbers are estimates.")


@mcp.tool(annotations=READ_ONLY)
def get_stock(ingredients: list[str] | None = None) -> list[dict]:
    """Current stock in the kitchen (quantity and unit per ingredient).

    Pass ingredient names to get only those, or leave empty for all ingredients.
    """
    return _call(service.get_stock, ingredients)


@mcp.tool(annotations=READ_ONLY)
def get_menu(week_start: str) -> dict:
    """The dishes cooked in one week, each with its recipe (quantity of every ingredient per portion).

    week_start is the Monday of the week as YYYY-MM-DD. Use it for the week you are ordering for.
    """
    return _call(service.get_menu, week_start)


@mcp.tool(annotations=READ_ONLY)
def get_sales(weeks: int = 4) -> dict:
    """Portions sold per dish in the last N weeks (default 4, max 12).

    The menu changes every week. A week in which a dish was not cooked is null (not 0)
    and is NOT part of the average. `never_sold` lists dishes with no history at all,
    for which you must estimate demand from similar dishes.
    """
    return _call(service.get_sales, weeks)


@mcp.tool(annotations=READ_ONLY)
def search_catalog(ingredient: str) -> dict:
    """Which suppliers sell an ingredient: price per unit, pack size, minimum order, delivery days and lead time.

    Also lists replacement ingredients and whether each is allowed. A replacement is NOT allowed
    when it would add an allergen the original does not have.
    """
    return _call(service.search_catalog, ingredient)


@mcp.tool(annotations=READ_ONLY)
def get_week_order(week_start: str) -> dict:
    """The order that already exists for a week (draft, approved or sent), or batch=null if none.

    Check this BEFORE drafting: only one order per week is allowed.
    """
    return _call(service.get_week_order, week_start)


@mcp.tool(annotations=READ_ONLY)
def search_documents(query: str, k: int = 3) -> list[dict]:
    """Search the restaurant's documents: recipes, allergen rules and allowed replacements,
    supplier terms (delivery days, minimum order, lead time) and the internal ordering directive.

    Ask in plain Czech, e.g. 'kdy vozí řezník' or 'čím nahradit smetanu'. Returns the k best passages
    (default 3, max 8), each with `text` and `citation` (file > section). When you rely on a document,
    quote its `citation` in your reasoning so the chef can check it. An empty list means nothing matched:
    rephrase the question, do not guess.
    """
    try:
        return rag.search_documents(query, k)
    except ValueError as e:
        raise ToolError(str(e)) from None


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False})
def draft_order(week_start: str, lines: list[OrderLine]) -> dict:
    """Save a DRAFT order for a week. Nothing is sent to suppliers.

    The chef reviews and approves the draft later. Only one order per week is allowed:
    a second call for the same week fails. Quantities must be whole packs. The total for each
    supplier must reach that supplier's minimum order, otherwise the whole draft is refused.
    Returns the draft with prices and the total per supplier (`meets_minimum` says whether
    the supplier's minimum order is reached).
    """
    return _call(service.draft_order, week_start, [l.model_dump() for l in lines])


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True})
def send_order(batch_id: int) -> dict:
    """Send an order to the suppliers. Works ONLY for an order the chef has approved.

    A draft is refused with an error: wait for the chef, do not retry. An order is never sent twice.
    """
    return _call(service.send_order, batch_id)


if __name__ == "__main__":
    if "--http" in sys.argv:
        mcp.run(transport="http", host=os.environ.get("MCP_HOST", "127.0.0.1"),
                port=int(os.environ.get("MCP_PORT", "8010")), show_banner=False)
    else:
        # stdin/stdout ARE the connection: never print() to stdout here.
        mcp.run(transport="stdio", show_banner=False)
