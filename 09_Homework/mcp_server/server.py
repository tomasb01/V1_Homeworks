"""MCP server "restaurant-data": the kitchen stock and the weekly orders of Vinohradské dobroty.

It is the ONLY way agent 2 (order-agent) reaches the data. Four tools only READ the stock and the weekly orders.
Three tools keep the "order list" (what is still missing and has to be ordered); that is the ONLY thing this server writes.
Claude Code starts it from .mcp.json (stdio), so nothing has to be started by hand.

    uv run python -m mcp_server.server        # stdio, what Claude Code does
"""

import os
import sqlite3
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "restaurant.db"
UNITS = ("kg", "l", "ks")
MAX_QTY = 100000
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

WRITE_LIST = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
REMOVE_FROM_LIST = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False}

mcp = FastMCP("restaurant-data", instructions=(
    "Live data of the restaurant Vinohradské dobroty: kitchen stock and weekly ingredient orders. "
    "Every tool returns found=false when a record does not exist. Report that as it is: never guess a quantity. "
    "The order list is the only thing you may change, and only when the user asks for it."))


def connect() -> sqlite3.Connection:
    path = Path(os.environ.get("RESTAURANT_DB") or DEFAULT_DB)
    if not path.exists():
        raise ToolError(f"The database {path.name} does not exist. Create it with: uv run python -m mcp_server.seed")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)        # read-only: this server cannot change anything
    conn.row_factory = sqlite3.Row
    return conn


ORDER_LIST_TABLE = """CREATE TABLE IF NOT EXISTS order_list (
    key TEXT PRIMARY KEY, ingredient TEXT NOT NULL, qty REAL NOT NULL CHECK (qty > 0),
    unit TEXT NOT NULL CHECK (unit IN ('kg', 'l', 'ks')), added_at TEXT NOT NULL)"""


def connect_for_order_list() -> sqlite3.Connection:
    """The one writable connection. Every statement that uses it touches the table order_list and nothing else."""
    path = Path(os.environ.get("RESTAURANT_DB") or DEFAULT_DB)
    if not path.exists():
        raise ToolError(f"The database {path.name} does not exist. Create it with: uv run python -m mcp_server.seed")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(ORDER_LIST_TABLE)                    # an older database file simply gets the table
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


@mcp.tool(annotations=WRITE_LIST)
def set_order_list_item(ingredient: str, qty: float, unit: str) -> dict:
    """Put an ingredient on the order list (what is missing and has to be ordered), or change its quantity there.

    Call it only when the user asks to write something on the order list. It does NOT change the stock and does
    NOT touch the weekly orders. Calling it again for the same ingredient replaces the quantity (it never adds up).
    ingredient: any name, also one that is not in stock at all (for example 'kaviár').
    qty: how much to order, more than 0. unit: 'kg', 'l' or 'ks'; for an ingredient that is in stock it must be its unit.
    Returns ok=false with a reason when the input is refused; nothing is written then.
    """
    name = " ".join((ingredient or "").split())
    if not name or len(name) > 60:
        return {"ok": False, "message": "The ingredient name must have 1 to 60 characters."}
    if unit not in UNITS:
        return {"ok": False, "message": f"The unit must be one of {', '.join(UNITS)}."}
    if not isinstance(qty, (int, float)) or isinstance(qty, bool) or not 0 < qty <= MAX_QTY:
        return {"ok": False, "message": f"The quantity must be more than 0 and at most {MAX_QTY}."}
    with connect() as ro:
        rows = ro.execute("SELECT ingredient, qty, unit FROM stock").fetchall()
    in_stock = next((r for r in rows if plain(r["ingredient"]) == plain(name)), None)
    if in_stock is not None and in_stock["unit"] != unit:
        return {"ok": False, "message": f"'{in_stock['ingredient']}' is kept in {in_stock['unit']} in the stock, not in {unit}."}
    with connect_for_order_list() as conn:
        conn.execute(
            "INSERT INTO order_list (key, ingredient, qty, unit, added_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET ingredient = excluded.ingredient, qty = excluded.qty, unit = excluded.unit",
            (plain(name), name, float(qty), unit, datetime.now().strftime("%Y-%m-%d %H:%M")))
    return {"ok": True, "ingredient": name, "qty": float(qty), "unit": unit,
            "stock_now": None if in_stock is None else {"qty": in_stock["qty"], "unit": in_stock["unit"]}}


@mcp.tool(annotations=REMOVE_FROM_LIST)
def remove_order_list_item(ingredient: str) -> dict:
    """Take an ingredient off the order list again. Only for the order list; stock and orders stay as they are.

    Returns found=false when the ingredient is not on the list.
    """
    with connect_for_order_list() as conn:
        deleted = conn.execute("DELETE FROM order_list WHERE key = ?", (plain(ingredient or ""),)).rowcount
    if not deleted:
        return {"found": False, "ingredient": ingredient, "message": f"'{ingredient}' is not on the order list."}
    return {"found": True, "removed": ingredient}


@mcp.tool(annotations=READ_ONLY)
def list_order_list() -> dict:
    """Everything that is on the order list now (what the kitchen still has to order), one line per ingredient."""
    with connect() as conn:
        try:
            rows = conn.execute("SELECT ingredient, qty, unit, added_at FROM order_list ORDER BY ingredient").fetchall()
        except sqlite3.OperationalError:              # a database made before the list existed
            rows = []
    return {"count": len(rows), "items": [dict(r) for r in rows]}


if __name__ == "__main__":
    if os.environ.get("RESTAURANT_MCP_BROKEN"):
        # Test switch for scenario 6 (README): the server "does not run", exactly as if it had crashed on start.
        sys.exit("restaurant-data: simulated outage (RESTAURANT_MCP_BROKEN is set)")
    mcp.run(transport="stdio", show_banner=False)       # stdout IS the connection: never print() here
