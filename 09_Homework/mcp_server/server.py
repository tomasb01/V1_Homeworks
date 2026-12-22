"""MCP server "restaurant-data": the kitchen stock and the weekly orders of Vinohradské dobroty.

It is the ONLY way agent 2 (order-agent) reaches the data. All four tools only READ.
Claude Code starts it from .mcp.json (stdio), so nothing has to be started by hand.

    uv run python -m mcp_server.server        # stdio, what Claude Code does
"""

import os
import sqlite3
import sys
import unicodedata
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "restaurant.db"
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

mcp = FastMCP("restaurant-data", instructions=(
    "Live data of the restaurant Vinohradské dobroty: kitchen stock and weekly ingredient orders. "
    "Every tool returns found=false when a record does not exist. Report that as it is: never guess a quantity."))


def connect() -> sqlite3.Connection:
    path = Path(os.environ.get("RESTAURANT_DB") or DEFAULT_DB)
    if not path.exists():
        raise ToolError(f"The database {path.name} does not exist. Create it with: uv run python -m mcp_server.seed")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)        # read-only: this server cannot change anything
    conn.row_factory = sqlite3.Row
    return conn


def plain(text: str) -> str:
    """Lower case without diacritics, so 'Vejce' and 'vejce' and 'zampiony' find the same row."""
    return "".join(c for c in unicodedata.normalize("NFD", text.lower().strip()) if not unicodedata.combining(c))


@mcp.tool(annotations=READ_ONLY)
def get_stock(ingredient: str) -> dict:
    """Quantity of ONE ingredient in the kitchen stock now, for example 'vejce' or 'kachní stehno'.

    Returns found=false (with similar names, if any) when the ingredient is not in stock records.
    Use list_stock to browse. The quantity is in the unit given in the result.
    """
    with connect() as conn:
        rows = conn.execute("SELECT ingredient, qty, unit FROM stock").fetchall()
    wanted = plain(ingredient)
    for r in rows:
        if plain(r["ingredient"]) == wanted:
            return {"found": True, "ingredient": r["ingredient"], "qty": r["qty"], "unit": r["unit"]}
    similar = sorted(r["ingredient"] for r in rows if wanted and (wanted in plain(r["ingredient"]) or plain(r["ingredient"]) in wanted))
    return {"found": False, "ingredient": ingredient, "similar": similar,
            "message": f"'{ingredient}' is not in the stock records."}


@mcp.tool(annotations=READ_ONLY)
def list_stock(max_qty: float | None = None) -> dict:
    """The whole kitchen stock, or only what is running low.

    max_qty: when given, list only ingredients with a quantity at or below it (in their own unit).
    Leave it empty for everything.
    """
    with connect() as conn:
        rows = conn.execute("SELECT ingredient, qty, unit FROM stock ORDER BY ingredient").fetchall()
    items = [dict(r) for r in rows if max_qty is None or r["qty"] <= max_qty]
    return {"count": len(items), "items": items}


@mcp.tool(annotations=READ_ONLY)
def get_order(week_start: str) -> dict:
    """The ingredient order of one week: its status (draft, approved, sent, rejected), lines and total price.

    week_start: the Monday of the week, as YYYY-MM-DD, for example 2026-12-28.
    Returns found=false when there is no order for that week.
    """
    with connect() as conn:
        order = conn.execute("SELECT * FROM orders WHERE week_start = ?", (week_start.strip(),)).fetchone()
        if order is None:
            known = [r["week_start"] for r in conn.execute("SELECT week_start FROM orders ORDER BY week_start")]
            return {"found": False, "week_start": week_start, "weeks_with_an_order": known,
                    "message": f"There is no order for the week starting {week_start}."}
        lines = [dict(r) for r in conn.execute(
            "SELECT supplier, ingredient, qty, unit, price_czk FROM order_lines WHERE order_id = ? ORDER BY supplier, ingredient",
            (order["id"],))]
    return {"found": True, "order_id": order["id"], "week_start": order["week_start"], "status": order["status"],
            "created_at": order["created_at"], "note": order["note"], "lines": lines,
            "total_czk": round(sum(l["price_czk"] for l in lines), 2)}


@mcp.tool(annotations=READ_ONLY)
def list_orders() -> dict:
    """All known orders, one line each: id, week, status and total price. Use get_order for the details."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT o.id, o.week_start, o.status, COALESCE(SUM(l.price_czk), 0) AS total_czk FROM orders o "
            "LEFT JOIN order_lines l ON l.order_id = o.id GROUP BY o.id ORDER BY o.week_start").fetchall()
    return {"count": len(rows), "orders": [dict(r) for r in rows]}


if __name__ == "__main__":
    if os.environ.get("RESTAURANT_MCP_BROKEN"):
        # Test switch for scenario 6 (README): the server "does not run", exactly as if it had crashed on start.
        sys.exit("restaurant-data: simulated outage (RESTAURANT_MCP_BROKEN is set)")
    mcp.run(transport="stdio", show_banner=False)       # stdout IS the connection: never print() here
