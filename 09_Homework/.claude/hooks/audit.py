#!/usr/bin/env python3
"""PostToolUse hook: an audit trail. Every tool call that really ran is appended to logs/tool-calls.jsonl.

The log answers "which agent touched what and when" without trusting what the agent says it did.
Only short facts are stored (tool, file or command, a few words of the query), never file contents.
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2]).resolve()
LOG = PROJECT / "logs" / "tool-calls.jsonl"


def summary(args: dict) -> str:
    for key in ("file_path", "command", "pattern", "path", "ingredient", "week_start", "query"):
        if args.get(key):
            return str(args[key])[:120]
    return ""


def main() -> int:
    payload = json.load(sys.stdin)
    args = payload.get("tool_input") or {}
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": "tool",
                            "agent": payload.get("agent_type"), "tool": payload.get("tool_name"),
                            "input": summary(args)}, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
