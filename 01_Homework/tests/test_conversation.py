"""Tests of the conversation memory: what is remembered, the limit, and saving to and loading from a file."""

import json
import logging

import pytest

import conversation


def pairs(count: int) -> list[dict]:
    history: list[dict] = []
    for i in range(count):
        conversation.remember(history, f"question {i}", f"answer {i}")
    return history


# ---------- remember ----------

def test_remember_appends_the_question_and_the_final_answer():
    history: list[dict] = []
    conversation.remember(history, "Kolik je 100 EUR v CZK?", "Asi 2 432 Kč.")
    assert history == [
        {"role": "user", "content": "Kolik je 100 EUR v CZK?"},
        {"role": "assistant", "content": "Asi 2 432 Kč."},
    ]


def test_only_the_last_turns_are_remembered():
    history = pairs(conversation.MAX_TURNS + 3)

    assert len(history) == 2 * conversation.MAX_TURNS
    assert history[0] == {"role": "user", "content": "question 3"}  # questions 0 to 2 were dropped
    assert history[-1] == {"role": "assistant", "content": f"answer {conversation.MAX_TURNS + 2}"}
    assert [m["role"] for m in history] == ["user", "assistant"] * conversation.MAX_TURNS  # never half a turn


# ---------- save and load ----------

def test_saved_conversation_is_loaded_again(tmp_path):
    path = tmp_path / "chat.json"
    history = pairs(3)
    conversation.save(history, path)
    assert conversation.load(path) == history


def test_saved_file_keeps_czech_letters_readable(tmp_path):
    path = tmp_path / "chat.json"
    conversation.save(pairs(0) + [{"role": "user", "content": "Hlavní město?"}, {"role": "assistant", "content": "Paříž"}], path)
    assert "Paříž" in path.read_text(encoding="utf-8")  # not í escapes


def test_saving_leaves_no_temporary_file_behind(tmp_path):
    path = tmp_path / "chat.json"
    conversation.save(pairs(1), path)
    assert [p.name for p in tmp_path.iterdir()] == ["chat.json"]


def test_missing_file_means_a_new_conversation(tmp_path):
    assert conversation.load(tmp_path / "nothing.json") == []


@pytest.mark.parametrize(
    "content",
    [
        "this is not json",
        json.dumps({"role": "user"}),  # not a list
        json.dumps([{"role": "user", "content": "odd number of messages"}]),
        json.dumps([{"role": "assistant", "content": "wrong order"}, {"role": "user", "content": "x"}]),
        json.dumps([{"role": "user", "content": "q"}, {"role": "tool", "content": "not allowed"}]),
        json.dumps([{"role": "user", "content": "q"}, {"role": "assistant", "content": None}]),
    ],
    ids=["not json", "not a list", "odd length", "wrong order", "foreign role", "no text"],
)
def test_damaged_file_is_ignored_with_a_warning(tmp_path, caplog, content):
    path = tmp_path / "chat.json"
    path.write_text(content, encoding="utf-8")
    caplog.set_level(logging.WARNING, logger="agent")

    assert conversation.load(path) == []
    assert any(r.name == "agent.conversation" and r.levelno == logging.WARNING for r in caplog.records)


def test_a_file_with_too_many_turns_is_cut_to_the_limit(tmp_path):
    path = tmp_path / "chat.json"
    long_history = [
        {"role": role, "content": f"{role} {i}"} for i in range(conversation.MAX_TURNS + 5) for role in ("user", "assistant")
    ]
    path.write_text(json.dumps(long_history), encoding="utf-8")

    loaded = conversation.load(path)
    assert len(loaded) == 2 * conversation.MAX_TURNS
    assert loaded[0]["content"] == "user 5"
