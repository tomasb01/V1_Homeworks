"""The MCP server through a real MCP client, the way the agent will use it."""

import asyncio
import os
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from restaurant import service
from helpers import new_location
from restaurant.db import connect
from restaurant.mcp_server import mcp
from restaurant.seed import seed

WEEK = "2026-12-28"
ROOT = Path(__file__).resolve().parent.parent
LINE = {"supplier": "Řeznictví Dvořák", "ingredient": "kachní stehno", "qty": 20, "reason": "test"}


@pytest.fixture
def db_file(tmp_path, monkeypatch):
    path = new_location(tmp_path)
    with closing(connect(path)) as c:
        seed(c, today=date(2026, 12, 21))
    monkeypatch.setenv("RESTAURANT_DB", str(path))
    return path


def run(coro):
    return asyncio.run(coro)


def test_agent_sees_exactly_these_tools_and_no_approval_tool(db_file):
    async def go():
        async with Client(mcp) as c:
            return {t.name: t for t in await c.list_tools()}

    tools = run(go())
    assert set(tools) == {"get_stock", "get_menu", "get_sales", "search_catalog",
                          "get_week_order", "search_documents", "draft_order", "send_order"}
    assert not {"approve_order", "reject_order"} & set(tools)
    for t in tools.values():
        assert t.description and len(t.description) > 40, t.name


def test_read_only_tools_are_marked_read_only(db_file):
    async def go():
        async with Client(mcp) as c:
            return {t.name: t.annotations.read_only_hint for t in await c.list_tools()}

    hints = run(go())
    assert [n for n, ro in hints.items() if not ro] == ["draft_order", "send_order"]


def test_schema_of_draft_order_describes_the_line_fields(db_file):
    async def go():
        async with Client(mcp) as c:
            return next(t for t in await c.list_tools() if t.name == "draft_order")

    tool = run(go())
    text = str(tool.input_schema)
    for field in ("supplier", "ingredient", "qty", "reason", "week_start"):
        assert field in text
    assert "whole number of the supplier's packs" in text


def test_reading_tools_return_data(db_file):
    async def go():
        async with Client(mcp) as c:
            stock = await c.call_tool("get_stock", {"ingredients": ["kachní stehno"]})
            menu = await c.call_tool("get_menu", {"week_start": WEEK})
            return stock.data, menu.data

    stock, menu = run(go())
    assert stock[0]["qty"] == 3.0
    assert len(menu["dishes"]) == 5


def test_error_reaches_the_model_as_a_readable_tool_error(db_file):
    async def go():
        async with Client(mcp) as c:
            return await c.call_tool("get_stock", {"ingredients": ["jednorožec"]}, raise_on_error=False)

    result = run(go())
    assert result.is_error and "Unknown ingredient" in result.content[0].text


def test_full_flow_draft_blocked_then_chef_approves_then_sent(db_file):
    async def go():
        async with Client(mcp) as c:
            draft = (await c.call_tool("draft_order", {"week_start": WEEK, "lines": [LINE]})).data
            again = await c.call_tool("draft_order", {"week_start": WEEK, "lines": [LINE]}, raise_on_error=False)
            early = await c.call_tool("send_order", {"batch_id": draft["batch_id"]}, raise_on_error=False)
            # the chef approves OUTSIDE the agent
            with closing(connect()) as conn:
                service.approve_order(conn, draft["batch_id"])
            sent = (await c.call_tool("send_order", {"batch_id": draft["batch_id"]})).data
            twice = await c.call_tool("send_order", {"batch_id": draft["batch_id"]}, raise_on_error=False)
            return draft, again, early, sent, twice

    draft, again, early, sent, twice = run(go())
    assert draft["status"] == "draft"
    assert again.is_error and "already has an order" in again.content[0].text
    assert early.is_error and "still a draft" in early.content[0].text
    assert sent["status"] == "sent"
    assert twice.is_error and "already sent" in twice.content[0].text


def test_invalid_arguments_are_rejected_by_the_schema(db_file):
    async def go():
        async with Client(mcp) as c:
            bad = dict(LINE, qty=-1)
            return await c.call_tool("draft_order", {"week_start": WEEK, "lines": [bad]}, raise_on_error=False)

    assert run(go()).is_error


def test_server_works_over_stdio_as_a_separate_process(db_file):
    """The agent starts the server as a subprocess; the database path travels in its environment."""
    transport = StdioTransport(command=sys.executable, args=["-m", "restaurant.mcp_server"],
                               env={"RESTAURANT_DB": str(db_file), **({"PGPASSWORD": os.environ["PGPASSWORD"]} if "PGPASSWORD" in os.environ else {})}, cwd=str(ROOT))

    async def go():
        async with Client(transport) as c:
            return (await c.call_tool("get_stock", {"ingredients": ["tvaroh"]})).data

    assert run(go())[0]["ingredient"] == "tvaroh"


def test_allergen_rule_reaches_the_model_through_mcp(db_file):
    bad = {"supplier": "Velkoobchod Mléko & Sucho", "ingredient": "ovesný nápoj", "qty": 48,
           "reason": "levnější", "replaces": "smetana ke šlehání"}

    async def go():
        async with Client(mcp) as c:
            return await c.call_tool("draft_order", {"week_start": WEEK, "lines": [bad]}, raise_on_error=False)

    result = run(go())
    assert result.is_error and "would add the allergen gluten" in result.content[0].text


def test_search_documents_returns_cited_passages(db_file):
    async def go():
        async with Client(mcp) as c:
            hits = (await c.call_tool("search_documents", {"query": "minimální objednávka u řezníka"})).data
            none = (await c.call_tool("search_documents", {"query": "xyzzy plugh"})).data
            empty = await c.call_tool("search_documents", {"query": "  "}, raise_on_error=False)
            return hits, none, empty

    hits, none, empty = run(go())
    assert hits[0]["citation"] == "docs/dodavatele/reznictvi-dvorak.md > Základní podmínky"
    assert "3000" in hits[0]["text"]
    assert hits[0]["method"] == "bm25"   # the tests run without the AI gateway
    assert none == []
    assert empty.is_error and "query is empty" in empty.content[0].text
