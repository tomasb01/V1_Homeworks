"""Runs ONE agent for ONE question and turns what happens into small events for the web page.

The agent is chosen here, by the button (AGENTS), never by a model. The agent itself - its prompt, its tools,
its model - lives in .claude/agents/<name>.md and is selected with Claude Code's own `--agent` switch.
This code defines no agent: no `agents=`, no `system_prompt`.

Events (one dict each; "done" carries session_id - send it back to continue the same conversation):
    {"type": "start", "agent": "recipe-expert"}
    {"type": "text", "text": "..."}                       a piece of the answer, as it is written
    {"type": "tool", "name": "Read", "input": "...", "sub": false}   a tool the agent called ("sub": a sub-agent called it)
    {"type": "blocked", "name": "Write", "message": ".."} a tool call that a hook or a permission stopped
    {"type": "done", "turns": 3, "cost_usd": 0.004, "seconds": 5.1}
    {"type": "error", "message": "..."}                   something went wrong, in plain Czech
"""

import contextlib
import os
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    CLIConnectionError,
    CLINotFoundError,
    ProcessError,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    query,
)

PROJECT = Path(__file__).resolve().parent.parent

# button -> agent file in .claude/agents/ (+ the MCP server it cannot work without)
AGENTS = {
    "1": {"name": "recipe-expert", "label": "Znalec receptur", "needs_mcp": None},
    "2": {"name": "order-agent", "label": "Sklad a objednávky", "needs_mcp": "restaurant-data"},
    "3": {"name": "recipe-writer", "label": "Správce receptů", "needs_mcp": None},
}

MAX_TURNS = int(os.environ.get("AGENT_MAX_TURNS", "12"))
MAX_BUDGET_USD = float(os.environ.get("AGENT_MAX_BUDGET_USD", "0.30"))
MAX_PROMPT_CHARS = 2000


SESSION_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def build_options(agent_name: str, session_id: str | None = None) -> ClaudeAgentOptions:
    return ClaudeAgentOptions(
        resume=session_id or None,                # continue an earlier conversation with the same agent
        cwd=str(PROJECT),
        setting_sources=["project"],              # only this project's .claude/ and .mcp.json, never ~/.claude
        extra_args={"agent": agent_name},         # the same as `claude --agent <name>`
        max_turns=MAX_TURNS,
        max_budget_usd=MAX_BUDGET_USD,
        include_partial_messages=True,            # the answer arrives piece by piece
        permission_mode="default",                # never bypassPermissions: what is not allowed in settings.json is refused
    )


def short(args: dict) -> str:
    for key in ("file_path", "command", "pattern", "path", "ingredient", "week_start", "skill", "subagent_type", "max_qty"):
        if args.get(key) not in (None, ""):
            return str(args[key])[:100]
    return ""


def explain_failure(error: BaseException) -> str:
    text = f"{error} {getattr(error, 'stderr', '') or ''}".lower()
    if isinstance(error, CLINotFoundError):
        return "Claude Code se nepodařilo najít. Nainstalujte závislosti příkazem 'uv sync' (viz README)."
    if any(w in text for w in ("api key", "api_key", "authentication", "unauthorized", "401", "not logged in", "login")):
        return "Chybí nebo je neplatný ANTHROPIC_API_KEY. Doplňte ho do souboru .env (viz README) a spusťte aplikaci znovu."
    if isinstance(error, (CLIConnectionError, ProcessError)):
        return f"Spuštění agenta selhalo: {str(error)[:200]}"
    return f"Neočekávaná chyba: {type(error).__name__}: {str(error)[:200]}"


TRUST_HINT = ("Složka pravděpodobně ještě není důvěryhodná, proto Claude Code ignoruje povolení z .claude/settings.json. "
              "Otevřete ji jednou příkazem 'claude' a potvrďte důvěru (viz README, první otevření složky).")


def blocked_message(body: str) -> str:
    """The text shown for a refused tool call; a missing permission usually means the folder was never trusted."""
    if "hook error: [" in body and "]: " in body:          # a prompt hook: the text of its prompt comes first, the verdict last
        return "Kontrola hookem: " + body.rsplit("]: ", 1)[1].strip()[:300]
    if "haven't granted" in body or "requested permissions" in body:
        return f"{body[:200]} {TRUST_HINT}"
    return body[:300]


RESULT_PROBLEMS = {
    "error_max_turns": f"Agent překročil limit kroků ({MAX_TURNS}) a byl zastaven. Zkuste dotaz zjednodušit.",
    "error_max_budget_usd": f"Agent překročil limit ceny jednoho spuštění ({MAX_BUDGET_USD} USD) a byl zastaven.",
}


async def run_agent(button: str, prompt: str, query_fn: Callable = query, session_id: str | None = None) -> AsyncIterator[dict]:
    agent = AGENTS.get(button)
    if agent is None:
        yield {"type": "error", "message": f"Neznámé tlačítko {button!r}."}
        return
    prompt = (prompt or "").strip()
    if not prompt:
        yield {"type": "error", "message": "Napište dotaz."}
        return
    if len(prompt) > MAX_PROMPT_CHARS:
        yield {"type": "error", "message": f"Dotaz je příliš dlouhý (nejvýše {MAX_PROMPT_CHARS} znaků)."}
        return

    if session_id and not SESSION_ID.match(session_id):
        yield {"type": "error", "message": "Neplatný identifikátor konverzace. Začněte novou konverzaci."}
        return

    yield {"type": "start", "agent": agent["name"], "label": agent["label"]}
    tool_names: dict[str, str] = {}          # tool_use_id -> name, to say which call was blocked
    got_pieces = False                       # did this message already stream as pieces?
    said_something = False                   # did the main agent write any text at all?
    try:
        async with contextlib.aclosing(query_fn(prompt=prompt, options=build_options(agent["name"], session_id))) as stream:
            async for message in stream:
                if isinstance(message, SystemMessage) and message.subtype == "init":
                    need = agent["needs_mcp"]
                    servers = {s.get("name"): s.get("status") for s in (message.data.get("mcp_servers") or [])}
                    if need and servers.get(need) != "connected":
                        yield {"type": "error", "message": (
                            f"MCP server '{need}' neběží ({servers.get(need) or 'není nastavený'}), takže tento agent nemá odkud brát data. "
                            "Zkontrolujte .mcp.json a že funguje příkaz 'uv run python -m mcp_server.server' (viz README).")}
                        return
                elif isinstance(message, StreamEvent):
                    event = message.event or {}
                    delta = event.get("delta") or {}
                    if message.parent_tool_use_id:        # a sub-agent is talking: its text goes to the main agent, not to the page
                        continue
                    if event.get("type") == "content_block_delta" and delta.get("type") == "text_delta" and delta.get("text"):
                        got_pieces = True
                        said_something = True
                        yield {"type": "text", "text": delta["text"]}
                elif isinstance(message, AssistantMessage):
                    sub = bool(message.parent_tool_use_id)
                    if message.error:                     # e.g. an invalid key: the text of the message is an error, not an answer
                        continue
                    for block in message.content:
                        if isinstance(block, TextBlock) and not sub and not got_pieces and block.text:
                            said_something = True
                            yield {"type": "text", "text": block.text}
                        elif isinstance(block, ToolUseBlock):
                            tool_names[block.id] = block.name
                            yield {"type": "tool", "name": block.name, "input": short(block.input or {}), "sub": sub}
                    got_pieces = False
                elif isinstance(message, UserMessage) and isinstance(message.content, list):
                    for block in message.content:
                        if isinstance(block, ToolResultBlock) and block.is_error:
                            body = block.content if isinstance(block.content, str) else str(block.content)
                            yield {"type": "blocked", "name": tool_names.get(block.tool_use_id, "?"), "message": blocked_message(body)}
                elif isinstance(message, ResultMessage):
                    if message.is_error:
                        text = RESULT_PROBLEMS.get(message.subtype) or (message.result or "Agent skončil chybou.")
                        if any(w in text.lower() for w in ("api key", "authentication", "not logged in", "401")):
                            text = explain_failure(RuntimeError(text))
                        yield {"type": "error", "message": text}
                    else:
                        if not said_something:           # never leave the page with an empty answer
                            yield {"type": "text", "text": "Agent skončil bez textové odpovědi. Zkontrolujte zablokované akce a zkuste dotaz upřesnit."}
                        yield {"type": "done", "turns": message.num_turns, "cost_usd": message.total_cost_usd or 0.0,
                               "seconds": round((message.duration_ms or 0) / 1000, 1),
                               "session_id": message.session_id}
                    return
    except Exception as error:  # noqa: BLE001 - the page must get a message, the application must not fall over
        yield {"type": "error", "message": explain_failure(error)}
