"""The whole graph with a scripted model, a real MCP server and a real (temporary) database."""

import asyncio
from contextlib import closing
from datetime import date

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from restaurant import service
from helpers import checkpoint_location, new_location
from restaurant.checkpointer import open_checkpointer
from restaurant.db import connect
from restaurant.graph import build_graph, stream_week, week_status
from restaurant.mcp_session import McpSession, McpToolError
from helpers import ScriptedModels
from restaurant.models import Estimate
from restaurant.seed import DISH_CAKE, DISH_POTATO, seed

WEEK = "2026-12-28"


@pytest.fixture
def db_file(tmp_path, monkeypatch):
    path = new_location(tmp_path)
    with closing(connect(path)) as c:
        seed(c, today=date(2026, 12, 21))
    monkeypatch.setenv("RESTAURANT_DB", str(path))
    return path


def db_status(db_file):
    with closing(connect(db_file)) as c:
        return [dict(r) for r in c.execute("SELECT id, status FROM order_batches")]


async def collect(graph, resume=None):
    updates = [u async for u in stream_week(graph, WEEK, resume)]
    return updates


def merged(updates):
    out = {}
    for u in updates:
        for node, value in u.items():
            if node != "__interrupt__" and value:
                out.update(value)
    return out


def logs(updates):
    return [line for u in updates for node, v in u.items() if node != "__interrupt__" and v for line in v.get("log", [])]


def interrupted(updates):
    return next((u["__interrupt__"][0].value for u in updates if "__interrupt__" in u), None)


def run(coro):
    return asyncio.run(coro)


def scenario(models, steps, saver=None):
    """Open MCP, build the graph, run the async function `steps(graph)`."""
    async def go():
        async with McpSession() as mcp:
            graph = build_graph(saver or InMemorySaver(), mcp, models)
            return await steps(graph)
    return run(go())


# ------------------------------------------------------------ the happy path

def test_from_start_to_a_sent_order_with_the_chef_in_the_middle(db_file):
    models = ScriptedModels()

    async def steps(graph):
        first = await collect(graph)
        waiting = await week_status(graph, WEEK)
        second = await collect(graph, resume={"decision": "approve"})
        return first, waiting, second

    first, waiting, second = scenario(models, steps)
    payload = interrupted(first)
    assert waiting == "waiting" and payload["batch"]["status"] == "draft"
    assert payload["error"] is None and len(payload["batch"]["lines"]) == 21
    assert payload["batch"]["chef_notes"], "the chef is told where fewer packs would do"
    assert [e["dish"] for e in payload["estimates"]] == [DISH_CAKE]            # the estimate is shown to the chef
    assert payload["estimates"][0]["analog"] == DISH_POTATO and payload["estimates"][0]["basis"] == "estimate"
    # nothing was sent while the chef had not decided
    assert db_status(db_file) == [{"id": 1, "status": "sent"}] and merged(second)["outcome"]["status"] == "sent"
    assert any("approved" in line for line in logs(second)) and "(simulated)" in merged(second)["outcome"]["message"]
    # the model was asked once for the estimate and once for the purchase, and got documents with citations
    assert len(models.estimate_calls) == 1 and len(models.purchase_calls) == 1
    assert models.purchase_calls[0]["passages"][0]["citation"].startswith("docs/")
    assert models.estimate_calls[0]["passages"][0]["citation"].startswith("docs/")


def test_the_state_of_the_run_before_the_chef_decides_is_a_draft(db_file):
    async def steps(graph):
        await collect(graph)
        return await week_status(graph, WEEK)

    assert scenario(ScriptedModels(), steps) == "waiting"
    assert db_status(db_file) == [{"id": 1, "status": "draft"}]


# ------------------------------------------------------------ the model's estimate is checked

def test_an_absurd_estimate_is_limited_and_flagged(db_file):
    models = ScriptedModels(estimates=[Estimate(analog_dish=DISH_POTATO, portions=5000, reason="hodně")])
    first = scenario(models, lambda g: collect(g))
    note = interrupted(first)["estimates"][0]
    assert note["clamped"] is True and note["proposed"] == 5000 and note["portions"] < 200


def test_a_bad_estimate_goes_back_to_the_model_with_the_problem(db_file):
    good = Estimate(analog_dish=DISH_POTATO, portions=40, reason="ok")
    models = ScriptedModels(estimates=[Estimate(analog_dish="Neexistující jídlo", portions=40, reason="x"), good])
    first = scenario(models, lambda g: collect(g))
    assert "has no sales history" in models.estimate_calls[1]["problems"][0]
    assert interrupted(first)["estimates"][0]["basis"] == "estimate"


def test_three_bad_estimates_end_in_a_flagged_fallback(db_file):
    bad = Estimate(analog_dish="Neexistující jídlo", portions=40, reason="x")
    models = ScriptedModels(estimates=[bad, bad, bad])
    first = scenario(models, lambda g: collect(g))
    note = interrupted(first)["estimates"][0]
    assert note["basis"] == "fallback" and note["analog"] is None and "3 tries" in note["reason"]
    assert len(models.estimate_calls) == 3 and len(models.estimate_calls[2]["problems"]) == 2


# ------------------------------------------------------------ the model's purchase is checked

def test_a_purchase_that_skips_an_ingredient_is_sent_back_and_then_accepted(db_file):
    models = ScriptedModels(purchase_mistakes=1)
    first = scenario(models, lambda g: collect(g))
    assert "No supplier chosen for" in models.purchase_calls[1]["problems"][0]
    assert interrupted(first) is not None and len(db_status(db_file)) == 1


def test_three_invalid_purchases_end_as_failed_and_nothing_is_saved(db_file):
    models = ScriptedModels(purchase_mistakes=99, mistake="duplicate")
    first = scenario(models, lambda g: collect(g))
    outcome = merged(first)["outcome"]
    assert outcome["status"] == "failed" and "3 proposals" in outcome["reason"] and "already covered" in outcome["problems"][0]
    assert len(models.purchase_calls) == 3 and db_status(db_file) == []
    assert interrupted(first) is None


# ------------------------------------------------------------ the chef decides (outside the agent)

def test_the_chef_orders_fewer_packs_and_approves(db_file):
    async def steps(graph):
        first = await collect(graph)
        baguettes = next(l for l in interrupted(first)["batch"]["lines"] if l["ingredient"] == "bageta")
        second = await collect(graph, resume={"decision": "approve", "adjust": {str(baguettes["line_id"]): 20}})
        return baguettes, second

    baguettes, second = scenario(ScriptedModels(), steps)
    assert baguettes["qty"] == 40.0 and baguettes["min_qty"] == 20.0
    with closing(connect(db_file)) as c:
        assert c.execute("SELECT qty FROM order_lines WHERE id = ?", (baguettes["line_id"],)).fetchone()[0] == 20.0
    assert merged(second)["outcome"]["status"] == "sent"


def test_an_approval_below_the_suppliers_minimum_is_refused_and_asked_again(db_file):
    async def steps(graph):
        first = await collect(graph)
        lines = interrupted(first)["batch"]["lines"]
        butcher = [l for l in lines if l["supplier"] == "Řeznictví Dvořák"]
        cut = {str(l["line_id"]): 0 for l in butcher[:-1]}            # leaves one cheap line: below the 3000 CZK minimum
        second = await collect(graph, resume={"decision": "approve", "adjust": cut})
        refused = interrupted(second)
        third = await collect(graph, resume={"decision": "reject"})
        return refused, third

    refused, third = scenario(ScriptedModels(), steps)
    assert "minimum order not reached" in refused["error"] and "Řeznictví Dvořák" in refused["error"]
    assert merged(third)["outcome"]["status"] == "rejected"
    assert db_status(db_file) == [{"id": 1, "status": "rejected"}]


def test_a_rejected_week_can_be_planned_again(db_file):
    async def steps(graph):
        await collect(graph)
        await collect(graph, resume={"decision": "reject"})
        return await week_status(graph, WEEK)

    assert scenario(ScriptedModels(), steps) == "finished"      # this run is over; the database allows a new one
    with closing(connect(db_file)) as c:
        assert service.draft_order(c, WEEK, [{"supplier": "Řeznictví Dvořák", "ingredient": "kachní stehno", "qty": 20,
                                              "reason": "ruční"}])["status"] == "draft"


# ------------------------------------------------------------ running it twice is harmless

def test_a_second_run_while_waiting_or_after_sending_does_nothing(db_file):
    models = ScriptedModels()

    async def steps(graph):
        await collect(graph)
        while_waiting = await collect(graph)
        await collect(graph, resume={"decision": "approve"})
        after_sent = await collect(graph)
        return while_waiting, after_sent

    while_waiting, after_sent = scenario(models, steps)
    assert while_waiting == [] and after_sent == []
    assert len(models.purchase_calls) == 1 and len(db_status(db_file)) == 1


def test_a_new_thread_finds_the_existing_order_and_does_not_ask_the_model(db_file):
    with closing(connect(db_file)) as c:
        service.draft_order(c, WEEK, [{"supplier": "Řeznictví Dvořák", "ingredient": "kachní stehno", "qty": 20, "reason": "ruční"}])
    models = ScriptedModels()
    updates = scenario(models, lambda g: collect(g))
    assert merged(updates)["outcome"] == {"status": "already_exists", "batch_id": 1, "order_status": "draft"}
    assert models.estimate_calls == [] and models.purchase_calls == [] and len(db_status(db_file)) == 1


# ------------------------------------------------------------ the state survives a restart

def test_the_run_waiting_for_the_chef_survives_a_restart(db_file, tmp_path):
    checkpoints = checkpoint_location(tmp_path, str(db_file))

    async def before_restart():
        async with open_checkpointer(checkpoints) as saver, McpSession() as mcp:
            return await collect(build_graph(saver, mcp, ScriptedModels()))

    async def after_restart():
        # a new process: new saver connection, new MCP connection, a model that must not be asked again
        async with open_checkpointer(checkpoints) as saver, McpSession() as mcp:
            graph = build_graph(saver, mcp, ScriptedModels(estimates=[], purchase_mistakes=0))
            status = await week_status(graph, WEEK)
            return status, await collect(graph, resume={"decision": "approve"})

    first = run(before_restart())
    assert interrupted(first) is not None
    status, second = run(after_restart())
    assert status == "waiting" and merged(second)["outcome"]["status"] == "sent"
    assert db_status(db_file) == [{"id": 1, "status": "sent"}]


# ------------------------------------------------------------ the MCP server is not there

def test_an_unreachable_mcp_server_is_a_clear_error_and_nothing_is_saved(db_file):
    broken = {"mcpServers": {"restaurant": {"command": "/nonexistent/python", "args": ["-m", "x"]}}}

    async def go():
        async with McpSession(broken):
            pass

    with pytest.raises(RuntimeError, match="Client failed to connect"):
        run(go())
    assert db_status(db_file) == []


def test_a_failing_tool_raises_with_the_servers_message(db_file):
    async def go():
        async with McpSession() as mcp:
            await mcp.call("get_stock", ingredients=["jednorožec"])

    with pytest.raises(McpToolError, match="Unknown ingredient"):
        run(go())
