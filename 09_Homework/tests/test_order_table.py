"""Bonus structured output: the order as data. The model is replaced by a script of SDK messages."""

import pytest
from claude_agent_sdk import ResultMessage, SystemMessage
from starlette.testclient import TestClient

from app import order_table
from app.server import create_app

ORDER = {"found": True, "week_start": "2026-12-28", "status": "draft", "total_czk": 10.0,
         "lines": [{"supplier": "A", "ingredient": "vejce", "qty": 2, "unit": "ks", "price_czk": 10}]}


def init(status="connected"):
    return SystemMessage(subtype="init", data={"mcp_servers": [{"name": "restaurant-data", "status": status}]})


def result(**kw):
    base = dict(subtype="success", duration_ms=2000, duration_api_ms=1500, is_error=False, num_turns=2, session_id="s",
                total_cost_usd=0.001, structured_output=ORDER)
    return ResultMessage(**{**base, **kw})


def script(*messages):
    calls = []

    async def fake(prompt, options):
        calls.append((prompt, options))
        for m in messages:
            yield m
    fake.calls = calls
    return fake


async def test_the_order_comes_back_as_data_and_the_agent_is_the_order_agent():
    fake = script(init(), result())
    out = await order_table.fetch_order("2026-12-28", fake)
    assert out["order"] == ORDER and out["cost_usd"] == 0.001
    [(prompt, options)] = fake.calls
    assert options.extra_args == {"agent": "order-agent"} and options.setting_sources == ["project"]
    assert options.output_format["type"] == "json_schema" and "2026-12-28" in prompt


@pytest.mark.parametrize("week", ["", "zítra", "2026-12-28; rm -rf /", "28.12.2026"])
async def test_a_bad_date_is_refused_before_any_agent_runs(week):
    fake = script(init(), result())
    out = await order_table.fetch_order(week, fake)
    assert "error" in out and not fake.calls


async def test_an_unknown_week_is_shown_as_not_found():
    missing = {"found": False, "week_start": "2030-01-07", "message": "neexistuje"}
    out = await order_table.fetch_order("2030-01-07", script(init(), result(structured_output=missing)))
    assert out["order"]["found"] is False


async def test_mcp_down_gives_a_clear_error():
    out = await order_table.fetch_order("2026-12-28", script(init("failed"), result()))
    assert "restaurant-data" in out["error"] and "order" not in out


async def test_an_answer_that_is_not_structured_is_an_error_not_a_made_up_table():
    out = await order_table.fetch_order("2026-12-28", script(init(), result(structured_output=None)))
    assert "error" in out and "order" not in out


async def test_a_crash_in_the_sdk_becomes_a_message():
    async def boom(prompt, options):
        raise RuntimeError("kaboom")
        yield
    out = await order_table.fetch_order("2026-12-28", boom)
    assert "error" in out


def test_the_endpoint_returns_what_fetch_order_returns():
    async def fake_fetch(week):
        return {"order": ORDER, "cost_usd": 0, "seconds": 1, "asked": week}
    response = TestClient(create_app(fetch_order=fake_fetch)).post("/api/order", json={"week_start": "2026-12-28"})
    assert response.json()["asked"] == "2026-12-28"
    assert TestClient(create_app(fetch_order=fake_fetch)).post("/api/order", content="not json").status_code == 400
