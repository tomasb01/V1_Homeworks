"""The weekly order as a LangGraph graph. The model proposes, code checks, a person decides.

    load ─┬─ forecast ─ estimate ⟲ ─ needs ─ purchase ─ check ⟲ ─ approval ⟲ ─ send ─ END
          └─ (the week already has an order) ─ END

    node        who          what
    load        code (MCP)   is there already an order for the week? (a re-run must not make a second one)
                             menu, sales and stock
    forecast    code         portions per dish from the sales history
    estimate    MODEL        only for a dish WITHOUT history: names a similar dish and proposes portions.
                             Code limits the number. Loops back with the problem (3 tries), then a fallback
    needs       code (MCP)   portions x recipe + 10 % reserve - stock; offers of every supplier; documents
    purchase    MODEL        for every ingredient: which supplier (or an allowed replacement) and why.
                             It never computes a quantity
    check       code (MCP)   quantities as whole packs, then draft_order: the server checks the minimum order,
                             the allergens of replacements and one order per week. A problem goes back to
                             `purchase` (3 tries), then the run ends as failed
    approval    PERSON       interrupt(): the run is saved and waits (hours or days). The chef may change the
                             number of packs, then approves or rejects. Not an MCP tool: the agent cannot do it
    send        code (MCP)   send_order: refused by the server unless approved

One week = one thread (thread_id "order-<Monday>"). The state is in the checkpoint store, outside any process.
"""

import math
import operator
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from restaurant import planning, service
from restaurant.db import connect
from restaurant.mcp_session import McpSession, McpToolError
from restaurant.models import Models

MAX_ESTIMATE_TRIES = 3
MAX_PURCHASE_TRIES = 3
RECURSION_LIMIT = 80


class OrderState(TypedDict, total=False):
    week_start: str
    existing: dict            # the order that already exists for the week
    menu: dict
    sales: dict
    stock: list
    forecast: dict            # portions per dish (history / estimate / fallback), the bounds
    estimate_problems: list[str]
    needs: list[dict]
    offers: dict              # ingredient -> search_catalog result (also for allowed replacements)
    shopping: list[dict]      # what the buying model sees
    passages: list[dict]      # documents the model may rely on
    choices: list[dict]
    purchase_problems: list[str]
    purchase_tries: int
    batch: dict               # the draft, as the chef sees it
    approval_error: str
    log: Annotated[list[str], operator.add]   # what happened, in order (for the CLI and the README)
    outcome: dict


def _estimate_notes(forecast: dict) -> list[dict]:
    return [r for r in forecast["portions"].values() if r["basis"] != "history"]


def build_graph(checkpointer, mcp: McpSession, models: Models):

    async def load(state: OrderState) -> dict:
        week = state["week_start"]
        existing = (await mcp.call("get_week_order", week_start=week))["batch"]
        if existing:
            return {"existing": existing, "log": [f"week {week} already has order {existing['batch_id']} ({existing['status']})"],
                    "outcome": {"status": "already_exists", "batch_id": existing["batch_id"], "order_status": existing["status"]}}
        return {"menu": await mcp.call("get_menu", week_start=week), "sales": await mcp.call("get_sales", weeks=4),
                "stock": await mcp.call("get_stock"), "log": [f"loaded the menu, sales and stock for {week}"]}

    def forecast(state: OrderState) -> dict:
        fc = planning.forecast(state["menu"], state["sales"])
        return {"forecast": fc, "estimate_problems": [],
                "log": [f"forecast from history: {len(fc['portions'])} dishes, {len(fc['needs_estimate'])} need an estimate"]}

    async def estimate(state: OrderState) -> dict:
        fc, problems = state["forecast"], state.get("estimate_problems", [])
        dish_name = fc["needs_estimate"][0]
        dish = next(d for d in state["menu"]["dishes"] if d["dish"] == dish_name)
        passages = await mcp.call("search_documents", query="odhad prodeje nového jídla bez historie podobné jídlo", k=3)
        candidates = [{"dish": d, "average": a} for d, a in sorted(fc["averages"].items())]
        answer = await models.estimate(dish, candidates, passages, problems)
        try:
            record = planning.apply_estimate(fc, dish_name, answer.analog_dish, answer.portions, answer.reason)
        except planning.PlanError as e:
            return {"estimate_problems": problems + [str(e)], "log": [f"estimate for {dish_name} rejected: {e}"]}
        note = " (limited by the safety bounds)" if record["clamped"] else ""
        return {"forecast": fc, "estimate_problems": [],
                "log": [f"estimate: {dish_name} = {record['portions']} portions like {record['analog']}{note}"]}

    def fallback(state: OrderState) -> dict:
        fc, log = state["forecast"], []
        for dish in list(fc["needs_estimate"]):
            planning.fallback_estimate(fc, dish, f"The model gave no valid estimate in {MAX_ESTIMATE_TRIES} tries "
                                                 f"({'; '.join(state.get('estimate_problems', []))}). 70 % of the average dish.")
            log.append(f"fallback estimate for {dish}: {fc['portions'][dish]['portions']} portions")
        return {"forecast": fc, "estimate_problems": [], "log": log}

    async def needs(state: OrderState) -> dict:
        portions = {d: r["portions"] for d, r in state["forecast"]["portions"].items()}
        shopping_list = planning.compute_needs(state["menu"], portions, state["stock"])
        offers: dict[str, dict] = {}
        for n in shopping_list:
            offers[n["ingredient"]] = await mcp.call("search_catalog", ingredient=n["ingredient"])
            for sub in offers[n["ingredient"]]["substitutes"]:
                if sub["allowed"] and sub["ingredient"] not in offers:
                    offers[sub["ingredient"]] = await mcp.call("search_catalog", ingredient=sub["ingredient"])
        passages = await mcp.call("search_documents", query="výběr dodavatele minimální objednávka dodací lhůta závoz", k=4)
        shopping = []
        for n in shopping_list:
            info = offers[n["ingredient"]]
            shopping.append({
                "ingredient": n["ingredient"], "to_buy": n["to_buy"], "unit": n["unit"],
                "allergens": info["allergens"],
                "offers": [{**{k: o[k] for k in ("supplier", "pack_size", "unit_price_czk", "min_order_czk", "delivery_days", "lead_days")},
                            "cost_if_bought": round(planning.round_up_to_packs(n["to_buy"], o["pack_size"]) * o["unit_price_czk"], 2)}
                           for o in info["offers"]],
                "replacements": [{"ingredient": s["ingredient"], "offers": [
                    {"supplier": o["supplier"], "cost_if_bought": round(planning.round_up_to_packs(n["to_buy"], o["pack_size"]) * o["unit_price_czk"], 2)}
                    for o in offers[s["ingredient"]]["offers"]]} for s in info["substitutes"] if s["allowed"]],
            })
        return {"needs": shopping_list, "offers": offers, "shopping": shopping, "passages": passages,
                "purchase_problems": [], "purchase_tries": 0,
                "log": [f"{len(shopping_list)} ingredients to buy, {len(offers)} catalog lookups"]}

    async def purchase(state: OrderState) -> dict:
        plan = await models.purchase(state["shopping"], state["passages"], state.get("purchase_problems", []))
        return {"choices": [c.model_dump() for c in plan.choices],
                "log": [f"purchase proposal #{state.get('purchase_tries', 0) + 1}: {len(plan.choices)} choices"]}

    async def check(state: OrderState) -> dict:
        tries = state.get("purchase_tries", 0) + 1
        try:
            lines = planning.build_order_lines(state["needs"], state["choices"], state["offers"])
            batch = await mcp.call("draft_order", week_start=state["week_start"], lines=lines)
        except (planning.PlanError, McpToolError) as e:
            return {"purchase_problems": [str(e)], "purchase_tries": tries, "log": [f"check #{tries} failed: {e}"]}
        return {"batch": batch, "purchase_problems": [], "purchase_tries": tries,
                "log": [f"draft order {batch['batch_id']} saved: {len(batch['lines'])} lines, {len(batch['chef_notes'])} notes for the chef"]}

    def fail(state: OrderState) -> dict:
        return {"outcome": {"status": "failed", "problems": state.get("purchase_problems", []),
                            "reason": f"No valid order after {MAX_PURCHASE_TRIES} proposals. A person has to place this order."},
                "log": ["gave up after 3 invalid proposals"]}

    def approval(state: OrderState) -> dict:
        # nothing with side effects BEFORE interrupt(): on resume this function runs again from its first line
        answer = interrupt({"batch": state["batch"], "estimates": _estimate_notes(state["forecast"]),
                            "error": state.get("approval_error")})
        conn = connect()
        try:
            for line_id, qty in (answer.get("adjust") or {}).items():
                service.adjust_line(conn, int(line_id), qty)
            batch_id = state["batch"]["batch_id"]
            if answer["decision"] == "approve":
                service.approve_order(conn, batch_id)
                return {"batch": service.get_week_order(conn, state["week_start"])["batch"], "approval_error": "",
                        "log": [f"the chef approved order {batch_id}"]}
            service.reject_order(conn, batch_id)
            return {"outcome": {"status": "rejected", "batch_id": batch_id}, "approval_error": "",
                    "log": [f"the chef rejected order {batch_id}"]}
        except service.ServiceError as e:
            fresh = service.get_week_order(conn, state["week_start"])["batch"]
            return {"batch": fresh or state["batch"], "approval_error": str(e), "log": [f"approval not possible: {e}"]}
        finally:
            conn.close()

    async def send(state: OrderState) -> dict:
        try:
            sent = await mcp.call("send_order", batch_id=state["batch"]["batch_id"])
        except McpToolError as e:
            return {"outcome": {"status": "send_failed", "problem": str(e)}, "log": [f"send failed: {e}"]}
        return {"outcome": {"status": "sent", "batch_id": sent["batch_id"], "sent_at": sent["sent_at"],
                            "message": sent["message"]}, "log": [sent["message"]]}

    # ------------------------------------------------------------ edges
    def after_load(state):
        return END if state.get("existing") else "forecast"

    def after_forecast(state):
        return "estimate" if state["forecast"]["needs_estimate"] else "needs"

    def after_estimate(state):
        if not state["forecast"]["needs_estimate"]:
            return "needs"
        return "fallback" if len(state.get("estimate_problems", [])) >= MAX_ESTIMATE_TRIES else "estimate"

    def after_check(state):
        if state.get("batch") and not state.get("purchase_problems"):
            return "approval"
        return "fail" if state.get("purchase_tries", 0) >= MAX_PURCHASE_TRIES else "purchase"

    def after_approval(state):
        if state.get("outcome"):
            return END
        return "approval" if state.get("approval_error") else "send"

    g = StateGraph(OrderState)
    for name, fn in (("load", load), ("forecast", forecast), ("estimate", estimate), ("fallback", fallback),
                     ("needs", needs), ("purchase", purchase), ("check", check), ("fail", fail),
                     ("approval", approval), ("send", send)):
        g.add_node(name, fn)
    g.add_edge(START, "load")
    g.add_conditional_edges("load", after_load, ["forecast", END])
    g.add_conditional_edges("forecast", after_forecast, ["estimate", "needs"])
    g.add_conditional_edges("estimate", after_estimate, ["estimate", "fallback", "needs"])
    g.add_edge("fallback", "needs")
    g.add_edge("needs", "purchase")
    g.add_edge("purchase", "check")
    g.add_conditional_edges("check", after_check, ["approval", "purchase", "fail"])
    g.add_edge("fail", END)
    g.add_conditional_edges("approval", after_approval, [END, "approval", "send"])
    g.add_edge("send", END)
    return g.compile(checkpointer=checkpointer)


def thread_config(week_start: str) -> dict:
    return {"configurable": {"thread_id": f"order-{week_start}"}, "recursion_limit": RECURSION_LIMIT}


async def week_status(graph, week_start: str) -> str:
    """'new', 'waiting' (for the chef), or 'finished'. Decides whether a run may START."""
    state = await graph.aget_state(thread_config(week_start))
    if state.interrupts:
        return "waiting"
    return "finished" if state.values.get("outcome") else "new"


async def stream_week(graph, week_start: str, resume: dict | None = None):
    """Run or continue the order of a week and yield each node's update.

    A week that waits for the chef or is finished is NOT started again: the same Sunday job can
    run twice and nothing happens the second time (the database has its own guard as well).
    """
    status = await week_status(graph, week_start)
    if resume is not None:
        payload = Command(resume=resume)
    elif status == "new":
        payload = {"week_start": week_start}
    else:
        return
    async for update in graph.astream(payload, thread_config(week_start), stream_mode="updates"):
        yield update
