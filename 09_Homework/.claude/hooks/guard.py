#!/usr/bin/env python3
"""PreToolUse hook: the only places an agent may change are the recipes.

Claude Code runs this before every Write, Edit and Bash call and passes the call as JSON on stdin.
The answer is JSON on stdout: "deny" stops the call and the agent is told why.

Allowed:
  * Write / Edit of  recipes/<name>.md   (a recipe: lower-case letters, digits and hyphens)
  * Bash of exactly  ./scripts/archive_recipe.sh <name>.md   (the way a recipe is "deleted": it moves to the archive)
    or  ./scripts/list_recipes.sh [word]   (a list of the recipes: agent 3 has no Grep/Glob)
Everything else is denied: a write anywhere else, a path that climbs out of the project (..), the archive folder,
the .claude folder itself, any other shell command.

Every decision is appended to logs/tool-calls.jsonl, so there is proof of what was blocked.
"""

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2]).resolve()
LOG = PROJECT / "logs" / "tool-calls.jsonl"
RECIPE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*\.md$")
ARCHIVE_COMMAND = re.compile(r"^\./scripts/archive_recipe\.sh [a-z0-9][a-z0-9-]*\.md$")
LIST_COMMAND = re.compile(r"^\./scripts/list_recipes\.sh( ([\w-]{1,30}|\"[\w -]{1,30}\"|'[\w -]{1,30}'))?$")   # a word, maybe quoted; nothing else


def decide(tool: str, args: dict) -> str | None:
    """None = allowed, otherwise the reason why it is denied."""
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        raw = args.get("file_path") or args.get("notebook_path") or ""
        if not raw:
            return "Chybí cesta k souboru."
        target = (PROJECT / raw).resolve() if not os.path.isabs(raw) else Path(raw).resolve()
        recipes = PROJECT / "recipes"
        if target.parent != recipes or not RECIPE_NAME.match(target.name):
            return (f"Zápis je povolen jen do souborů recipes/<nazev-receptu>.md (malá písmena, číslice, pomlčky). "
                    f"Pokus o zápis do '{raw}' byl zablokován.")
        return None
    if tool == "Bash":
        command = (args.get("command") or "").strip()
        if ARCHIVE_COMMAND.match(command) or LIST_COMMAND.match(command):
            return None
        return ("Povolené příkazy jsou jen './scripts/archive_recipe.sh <nazev-receptu>.md' (přesun receptu do archivu) "
                "a './scripts/list_recipes.sh [slovo]' (výpis receptů). "
                f"Příkaz '{command[:80]}' byl zablokován.")
    return None


def log(event: dict) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    event = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **event}
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def main() -> int:
    payload = json.load(sys.stdin)
    tool, args = payload.get("tool_name", ""), payload.get("tool_input") or {}
    reason = decide(tool, args)
    if reason is None:
        return 0
    log({"event": "BLOCKED", "agent": payload.get("agent_type"), "tool": tool,
         "input": args.get("file_path") or args.get("command"), "reason": reason})
    json.dump({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": f"BLOCKED by the recipe guard: {reason}"}}, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
