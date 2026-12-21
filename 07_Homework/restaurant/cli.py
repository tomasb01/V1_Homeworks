"""The entry point of the application: plan the week, and the chef's commands.

    uv run python -m restaurant.cli plan                      # Sunday 20:00 (the CronJob runs exactly this)
    uv run python -m restaurant.cli show                      # the chef reads the draft
    uv run python -m restaurant.cli approve --set 12=20       # ... changes packs (line 12 -> 20) and approves
    uv run python -m restaurant.cli reject
    uv run python -m restaurant.cli status

All commands take --week YYYY-MM-DD (a Monday). Default: the week that starts next Monday.

`plan` runs the graph until it needs the chef and then ENDS. The run waits in the checkpoint store,
not in a process: the chef may answer in the morning, or in two days, from another terminal or pod.
Running `plan` again for a week that waits or is done changes nothing.

Exit codes: 0 ok / nothing to do, 1 a service is not available, 2 the chef's command cannot be done,
3 the run could not make a valid order (a person has to place it).
"""

import argparse
import asyncio
import sys
import warnings
from datetime import date

from restaurant.checkpointer import open_checkpointer
from restaurant.graph import build_graph, stream_week, thread_config, week_status
from restaurant.mcp_session import McpSession
from restaurant.service import format_number as num
from restaurant.weeks import next_monday

OK, UNAVAILABLE, REFUSED, FAILED = 0, 1, 2, 3


# ---------------------------------------------------------------- what the chef reads

def format_draft(payload: dict, week: str) -> str:
    batch = payload["batch"]
    out = [f"Objednávka {batch['batch_id']} na týden od {week}, stav: {batch['status']}", ""]
    if payload.get("error"):
        out += [f"!! {payload['error']}", ""]
    if payload.get("estimates"):
        out.append("Odhady, které je třeba zkontrolovat:")
        for e in payload["estimates"]:
            how = {"estimate": f"model, podle jídla {e.get('analog')}", "fallback": "záloha (model neodpověděl použitelně)"}[e["basis"]]
            limited = f", model navrhl {e['proposed']}, omezeno" if e.get("clamped") else ""
            out.append(f"  - {e['dish']}: {e['portions']} porcí ({how}{limited})")
            out.append(f"      {e['reason']}")
        out.append("")
    out.append("Řádky objednávky:")
    out.append(f"  {'id':>3}  {'dodavatel':<26} {'surovina':<26} {'množství':>10} {'cena':>9}")
    for l in batch["lines"]:
        price = f"{l['qty'] * l['unit_price_czk']:.0f} Kč"
        out.append(f"  {l['line_id']:>3}  {l['supplier'][:26]:<26} {l['ingredient'][:26]:<26} {num(l['qty']) + ' ' + l['unit']:>10} {price:>9}")
    out.append("")
    out.append("Součty podle dodavatelů:")
    for name, t in batch["supplier_totals"].items():
        mark = "ok" if t["meets_minimum"] else f"POD MINIMEM {t['min_order_czk']} Kč"
        out.append(f"  {name:<28} {t['total_czk']:>9.0f} Kč  ({mark})")
    if batch["chef_notes"]:
        out += ["", "K rozhodnutí (dodavatelé prodávají jen celá balení):"]
        out += [f"  - {n}" for n in batch["chef_notes"]]
    out += ["", "Dál: approve [--set ID=MNOŽSTVÍ ...]  nebo  reject   (python -m restaurant.cli ...)"]
    return "\n".join(out)


def print_updates(update: dict) -> None:
    for node, value in update.items():
        if node != "__interrupt__":
            for line in (value or {}).get("log", []):
                print(f"  [{node}] {line}")


def pending_payload(state):
    return state.interrupts[0].value if state.interrupts else None


# ---------------------------------------------------------------- commands

async def run_and_report(graph, week: str, resume: dict | None = None) -> int:
    async for update in stream_week(graph, week, resume):
        print_updates(update)
    state = await graph.aget_state(thread_config(week))
    payload = pending_payload(state)
    outcome = state.values.get("outcome") or {}
    if payload:
        print("\n" + format_draft(payload, week))
        return REFUSED if payload.get("error") else OK
    status = outcome.get("status")
    if status == "sent":
        print(f"\nHotovo: {outcome['message']}")
    elif status == "rejected":
        print(f"\nObjednávka {outcome['batch_id']} byla zamítnuta. Týden lze naplánovat znovu (zatím ručně).")
    elif status == "already_exists":
        print(f"\nTýden už má objednávku {outcome['batch_id']} (stav {outcome['order_status']}). Nic se nedělá.")
    elif status == "failed":
        print(f"\nNepodařilo se sestavit platnou objednávku: {outcome['reason']}")
        for problem in outcome["problems"]:
            print(f"  - {problem}")
        return FAILED
    elif status == "send_failed":
        print(f"\nOdeslání se nepodařilo: {outcome['problem']}")
        return REFUSED
    return OK


async def cmd_plan(args, models) -> int:
    from restaurant.models import LlmModels

    async with open_checkpointer() as saver, McpSession() as mcp:
        graph = build_graph(saver, mcp, models or LlmModels())
        status = await week_status(graph, args.week)
        if status == "waiting":
            print(f"Týden {args.week} už je naplánovaný a čeká na kuchaře. Nic se nespouští. (show / approve / reject)")
            return OK
        if status == "finished":
            print(f"Týden {args.week} je hotový. Nic se nespouští.")
            return OK
        print(f"Plánuji týden od {args.week}:")
        return await run_and_report(graph, args.week)


async def cmd_show(args, models) -> int:
    async with open_checkpointer() as saver:
        graph = build_graph(saver, None, None)       # only reads the saved state, no node runs
        state = await graph.aget_state(thread_config(args.week))
        payload = pending_payload(state)
        if payload:
            print(format_draft(payload, args.week))
        elif state.values.get("outcome"):
            print(f"Týden {args.week} je hotový: {state.values['outcome']}")
        else:
            print(f"Týden {args.week} zatím není naplánovaný. Spusťte: plan --week {args.week}")
        return OK


async def cmd_status(args, models) -> int:
    async with open_checkpointer() as saver:
        graph = build_graph(saver, None, None)
        status = await week_status(graph, args.week)
    print({"new": "ještě nenaplánováno", "waiting": "čeká na kuchaře", "finished": "hotovo"}[status])
    return OK


def parse_set(items: list[str]) -> dict[str, float]:
    changes = {}
    for item in items:
        line_id, sep, qty = item.partition("=")
        try:
            if not sep:
                raise ValueError
            changes[str(int(line_id))] = float(qty.replace(",", "."))
        except ValueError:
            raise SystemExit(f"--set expects ID=MNOŽSTVÍ, for example --set 12=20, got {item!r}") from None
    return changes


async def cmd_decide(args, models) -> int:
    async with open_checkpointer() as saver, McpSession() as mcp:
        graph = build_graph(saver, mcp, models)
        if await week_status(graph, args.week) != "waiting":
            print(f"Týden {args.week} nečeká na schválení (stav: {await week_status(graph, args.week)}).")
            return REFUSED
        resume = {"decision": args.command, "adjust": parse_set(args.set) if args.command == "approve" else {}}
        return await run_and_report(graph, args.week, resume)


COMMANDS = {"plan": cmd_plan, "show": cmd_show, "status": cmd_status, "approve": cmd_decide, "reject": cmd_decide}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="restaurant.cli", description="Weekly ingredient order of Vinohradské dobroty")
    sub = p.add_subparsers(dest="command", required=True)
    for name, text in (("plan", "plan the week (Sunday job)"), ("show", "show the draft waiting for the chef"),
                       ("status", "where is the week"), ("approve", "approve the draft and send the order"),
                       ("reject", "reject the draft")):
        c = sub.add_parser(name, help=text)
        c.add_argument("--week", default=next_monday(date.today()).isoformat(), help="Monday of the week, YYYY-MM-DD")
        if name == "approve":
            c.add_argument("--set", action="append", default=[], metavar="ID=QTY",
                           help="change the quantity of a line first (0 removes it); repeatable")
    return p


def explain(e: BaseException) -> str:
    text = str(e)
    if "Client failed to connect" in text:
        return f"Nelze se připojit k MCP serveru: {text}"
    if "Connection error" in text or "APIConnectionError" in type(e).__name__:
        return "Nelze se spojit s AI gateway (LITELLM_BASE_URL). Běží? Viz gateway/litellm_config.yaml."
    return f"{type(e).__name__}: {text}"


def main(argv: list[str] | None = None, models=None) -> int:
    args = parser().parse_args(argv)
    try:
        date.fromisoformat(args.week)
        if date.fromisoformat(args.week).weekday() != 0:
            print(f"--week {args.week} není pondělí.", file=sys.stderr)
            return REFUSED
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return asyncio.run(COMMANDS[args.command](args, models))
    except ValueError as e:
        print(f"Chyba: {e}", file=sys.stderr)
        return REFUSED
    except Exception as e:  # a service is down: say it clearly, no traceback
        print(f"Chyba: {explain(e)}", file=sys.stderr)
        return UNAVAILABLE


if __name__ == "__main__":
    sys.exit(main())
