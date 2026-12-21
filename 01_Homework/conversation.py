"""Conversation memory for the interactive chat: what is kept between questions and how it is stored.

Only the question and the final answer of every finished turn are remembered, not the tool calls and
results in between. That keeps the history small, and because the remembered part only grows at the end,
the provider's prompt cache keeps working from one question to the next. The price: a follow-up question
can rely on what the earlier ANSWER said (price, product, link), not on details that were only in a tool result.
"""

import itertools
import json
import logging
import os
from pathlib import Path

log = logging.getLogger("agent.conversation")

DEFAULT_FILE = Path(__file__).with_name("conversation.json")  # next to the code, like agent.log
MAX_TURNS = 10  # question/answer pairs that are remembered; the oldest are dropped first


def remember(history: list[dict], question: str, answer: str) -> None:
    """Append one finished turn to the history, in place, and drop the oldest turns above MAX_TURNS."""
    history.append({"role": "user", "content": question})
    history.append({"role": "assistant", "content": answer})
    excess = len(history) - 2 * MAX_TURNS
    if excess > 0:
        del history[:excess]


def save(history: list[dict], path: Path | str = DEFAULT_FILE) -> None:
    """Write the history as readable JSON. The file is replaced in one step, so a crash cannot leave half of it."""
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _is_valid(history: object) -> bool:
    """A list of user/assistant message pairs, in this order, each with a text."""
    return (
        isinstance(history, list)
        and len(history) % 2 == 0
        and all(
            isinstance(message, dict) and message.get("role") == role and isinstance(message.get("content"), str)
            for message, role in zip(history, itertools.cycle(("user", "assistant")))
        )
    )


def load(path: Path | str = DEFAULT_FILE) -> list[dict]:
    """Read a saved conversation. A missing, unreadable or damaged file means a fresh start."""
    path = Path(path)
    if not path.exists():
        return []
    try:
        history = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log.warning("Could not read %s, starting a new conversation: %s", path.name, e)
        return []
    if not _is_valid(history):
        log.warning("%s does not contain a saved conversation, starting a new one", path.name)
        return []
    return history[-2 * MAX_TURNS :]
