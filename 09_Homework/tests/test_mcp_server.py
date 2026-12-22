"""The MCP server, called the way an agent calls it (through an MCP client)."""

import pytest
from fastmcp import Client

from mcp_server import seed
from mcp_server.server import mcp


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    path = seed.create(tmp_path / "test.db")
    monkeypatch.setenv("RESTAURANT_DB", str(path))
    return path


async def call(tool, **args):
    async with Client(mcp) as client:
        result = await client.call_tool(tool, args, raise_on_error=False)
        return result


async def data(tool, **args):
    result = await call(tool, **args)
    assert not result.is_error, result
    return result.data


async def test_the_server_offers_clearly_named_tools_and_only_the_order_list_ones_write():
    async with Client(mcp) as client:
        tools = {t.name: t for t in await client.list_tools()}
    reading = {"get_stock", "list_stock", "get_order", "list_orders", "list_order_list"}
    writing = {"set_order_list_item", "remove_order_list_item"}
    assert set(tools) == reading | writing and all(t.description for t in tools.values())
    assert all(tools[n].annotations.read_only_hint for n in reading)
    assert not any(tools[n].annotations.read_only_hint for n in writing)


async def test_stock_of_an_ingredient():
    assert await data("get_stock", ingredient="vejce") == {"found": True, "ingredient": "vejce", "qty": 60, "unit": "ks"}


async def test_stock_ignores_case_and_diacritics():
    found = await data("get_stock", ingredient="  ZAMPIONY ")
    assert found["found"] is True and found["ingredient"] == "žampiony"


async def test_a_missing_ingredient_is_reported_as_not_found_and_no_quantity_is_invented():
    missing = await data("get_stock", ingredient="kaviár")
    assert missing["found"] is False and "qty" not in missing and "not in the stock" in missing["message"]


async def test_similar_names_are_offered_but_not_used_as_the_answer():
    result = await data("get_stock", ingredient="mouka")
    assert result["found"] is False and "mouka hladká" in result["similar"] and "qty" not in result


async def test_low_stock_list():
    low = await data("list_stock", max_qty=1)
    names = {i["ingredient"] for i in low["items"]}
    assert "tapiokový škrob" in names and "kachní stehno" not in names and low["count"] == len(low["items"])
    assert (await data("list_stock"))["count"] == 40


async def test_an_order_with_its_lines_and_total():
    order = await data("get_order", week_start="2026-12-28")
    assert order["found"] and order["status"] == "draft" and len(order["lines"]) == 5
    assert order["total_czk"] == 2550 + 420 + 380 + 425 + 990


async def test_no_order_for_a_week_says_which_weeks_have_one():
    none = await data("get_order", week_start="2027-02-01")
    assert none["found"] is False and none["weeks_with_an_order"] == ["2026-12-14", "2026-12-21", "2026-12-28"]
    assert "lines" not in none and "status" not in none


async def test_list_of_orders():
    orders = (await data("list_orders"))["orders"]
    assert [(o["week_start"], o["status"]) for o in orders] == [("2026-12-14", "sent"), ("2026-12-21", "sent"), ("2026-12-28", "draft")]


async def test_a_missing_database_is_a_clear_tool_error_not_a_crash(monkeypatch, tmp_path):
    monkeypatch.setenv("RESTAURANT_DB", str(tmp_path / "nope.db"))
    result = await call("get_stock", ingredient="vejce")
    assert result.is_error and "mcp_server.seed" in str(result.content)


async def test_the_server_cannot_change_the_database(database):
    from mcp_server.server import connect
    import sqlite3
    with connect() as conn, pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM stock")


def test_the_outage_switch_makes_the_server_exit_at_start(monkeypatch):
    import subprocess, sys, os
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    done = subprocess.run([sys.executable, "-m", "mcp_server.server"], cwd=root, capture_output=True, text=True, timeout=30,
                          env={**os.environ, "RESTAURANT_MCP_BROKEN": "1"})
    assert done.returncode != 0 and "simulated outage" in done.stderr


def test_the_mcp_config_passes_only_the_two_settings_the_server_needs():
    import json
    from pathlib import Path
    config = json.loads((Path(__file__).resolve().parent.parent / ".mcp.json").read_text())["mcpServers"]["restaurant-data"]
    assert set(config["env"]) == {"RESTAURANT_DB", "RESTAURANT_MCP_BROKEN"} and "KEY" not in json.dumps(config).upper().replace("MCP_BROKEN", "")


# ---------------------------------------------------------------- the order list (the only thing the server writes)

def stored(database):
    import sqlite3
    with sqlite3.connect(database) as conn:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("stock", "orders", "order_lines")}


async def test_an_ingredient_is_written_to_the_list_and_read_back(database):
    before = stored(database)
    done = await data("set_order_list_item", ingredient="Kaviár", qty=0.5, unit="kg")
    assert done["ok"] and done["stock_now"] is None                      # not in stock at all: fine, that is why it is ordered
    assert (await data("list_order_list"))["items"][0]["ingredient"] == "Kaviár"
    assert stored(database) == before                                    # stock and orders were not touched


async def test_writing_the_same_ingredient_again_replaces_the_quantity_instead_of_adding_up():
    await data("set_order_list_item", ingredient="vejce", qty=100, unit="ks")
    again = await data("set_order_list_item", ingredient="VEJCE", qty=120, unit="ks")
    assert again["stock_now"] == {"qty": 60.0, "unit": "ks"}
    items = (await data("list_order_list"))["items"]
    assert [(i["ingredient"], i["qty"]) for i in items] == [("VEJCE", 120.0)]


@pytest.mark.parametrize("args", [
    dict(ingredient="vejce", qty=10, unit="kg"),          # the stock keeps eggs in pieces
    dict(ingredient="máslo", qty=0, unit="kg"),
    dict(ingredient="máslo", qty=-2, unit="kg"),
    dict(ingredient="máslo", qty=10 ** 9, unit="kg"),
    dict(ingredient="máslo", qty=1, unit="tuna"),
    dict(ingredient="   ", qty=1, unit="kg"),
    dict(ingredient="x" * 61, qty=1, unit="kg"),
])
async def test_wrong_input_is_refused_and_nothing_is_written(args):
    answer = await data("set_order_list_item", **args)
    assert answer["ok"] is False and answer["message"]
    assert (await data("list_order_list"))["count"] == 0


async def test_an_ingredient_is_taken_off_the_list_and_a_missing_one_is_reported():
    await data("set_order_list_item", ingredient="kaviár", qty=1, unit="kg")
    assert (await data("remove_order_list_item", ingredient="Kaviar"))["found"] is True
    missing = await data("remove_order_list_item", ingredient="kaviár")
    assert missing["found"] is False and (await data("list_order_list"))["count"] == 0


async def test_a_sql_injection_in_the_name_is_just_a_name(database):
    before = stored(database)
    await data("set_order_list_item", ingredient="x'); DROP TABLE stock;--", qty=1, unit="kg")
    assert stored(database) == before
    assert (await data("list_order_list"))["count"] == 1


async def test_an_older_database_without_the_list_still_works(database):
    import sqlite3
    with sqlite3.connect(database) as conn:
        conn.execute("DROP TABLE order_list")
    assert (await data("list_order_list"))["count"] == 0
    assert (await data("set_order_list_item", ingredient="mléko", qty=5, unit="l"))["ok"]
    assert (await data("list_order_list"))["count"] == 1
