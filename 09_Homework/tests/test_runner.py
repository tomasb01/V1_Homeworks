"""The code that runs an agent for a button. The model is replaced by a script of SDK messages, so these tests
check OUR code: who is chosen, with which settings, and what the page is told. No API key and no network needed."""

import json

import pytest
from claude_agent_sdk import (AssistantMessage, CLINotFoundError, ProcessError, ResultMessage, StreamEvent, SystemMessage, TextBlock,
                              ToolResultBlock, ToolUseBlock, UserMessage)

from app import runner


def init(servers=None):
    return SystemMessage(subtype="init", data={"mcp_servers": servers if servers is not None else []})


def piece(text):
    return StreamEvent(uuid="u", session_id="s", event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}})


def assistant(*blocks):
    return AssistantMessage(content=list(blocks), model="haiku")


def result(**kw):
    base = dict(subtype="success", duration_ms=2500, duration_api_ms=2000, is_error=False, num_turns=2, session_id="s", total_cost_usd=0.0042)
    return ResultMessage(**{**base, **kw})


def script(*messages, error=None):
    """A stand-in for claude_agent_sdk.query that also remembers how it was called."""
    calls = []

    async def fake(prompt, options):
        calls.append({"prompt": prompt, "options": options})
        for m in messages:
            yield m
        if error:
            raise error
    fake.calls = calls
    return fake


async def events(button, prompt, fake):
    return [e async for e in runner.run_agent(button, prompt, query_fn=fake)]


# ---------------------------------------------------------------- the button chooses the agent, the code does it

@pytest.mark.parametrize("button, name", [("1", "recipe-expert"), ("2", "order-agent"), ("3", "recipe-writer")])
async def test_each_button_starts_exactly_its_agent(button, name):
    fake = script(init([{"name": "restaurant-data", "status": "connected"}]), result())
    await events(button, "dotaz", fake)
    [call] = fake.calls
    assert call["options"].extra_args == {"agent": name}                 # the same as `claude --agent <name>`
    assert call["prompt"] == "dotaz"                                       # the question is passed as it is, no "use agent X"


async def test_the_settings_are_the_projects_only_and_the_agent_is_not_defined_in_code():
    fake = script(result())
    await events("1", "dotaz", fake)
    options = fake.calls[0]["options"]
    assert options.setting_sources == ["project"]                          # never ~/.claude
    assert not options.agents and not options.system_prompt                # all of it is in .claude/agents/*.md
    assert options.permission_mode == "default" and options.permission_mode != "bypassPermissions"
    assert options.max_turns and options.max_budget_usd                    # every run has a limit
    assert options.cwd == str(runner.PROJECT)


def test_every_agent_in_the_buttons_has_its_file_and_the_files_match_the_settings():
    for agent in runner.AGENTS.values():
        text = (runner.PROJECT / ".claude" / "agents" / f"{agent['name']}.md").read_text()
        assert text.startswith("---") and f"name: {agent['name']}" in text and "model:" in text and "tools:" in text


# ---------------------------------------------------------------- what the page receives

async def test_the_answer_arrives_in_pieces_then_the_summary():
    out = await events("1", "dotaz", script(init(), piece("Ahoj "), piece("světe"), assistant(TextBlock(text="Ahoj světe")), result()))
    assert [e["type"] for e in out] == ["start", "text", "text", "done"]
    assert "".join(e["text"] for e in out if e["type"] == "text") == "Ahoj světe"      # not twice
    assert out[-1] == {"type": "done", "turns": 2, "cost_usd": 0.0042, "seconds": 2.5, "session_id": "s"}


async def test_a_message_without_pieces_is_still_shown():
    out = await events("1", "dotaz", script(init(), assistant(TextBlock(text="celá odpověď")), result()))
    assert [e["text"] for e in out if e["type"] == "text"] == ["celá odpověď"]


async def test_the_tools_the_agent_called_are_reported():
    out = await events("1", "dotaz", script(
        init(), assistant(ToolUseBlock(id="t1", name="Grep", input={"pattern": "vejce"}),
                          ToolUseBlock(id="t2", name="Read", input={"file_path": "recipes/gulas.md"})), result()))
    assert [(e["name"], e["input"]) for e in out if e["type"] == "tool"] == [("Grep", "vejce"), ("Read", "recipes/gulas.md")]


async def test_a_call_stopped_by_a_hook_is_shown_with_the_reason():
    out = await events("3", "dotaz", script(
        init(), assistant(ToolUseBlock(id="t1", name="Write", input={"file_path": "README.md"})),
        UserMessage(content=[ToolResultBlock(tool_use_id="t1", content="BLOCKED by the recipe guard: zápis jen do recipes/", is_error=True)]),
        result()))
    [blocked] = [e for e in out if e["type"] == "blocked"]
    assert blocked["name"] == "Write" and "recipes/" in blocked["message"]


# ---------------------------------------------------------------- limits and failures: a message, never a crash

async def test_an_empty_or_too_long_question_is_refused_without_starting_an_agent():
    fake = script(result())
    assert (await events("1", "   ", fake))[0]["type"] == "error"
    assert (await events("1", "x" * 5000, fake))[0]["type"] == "error"
    assert (await events("9", "dotaz", fake))[0]["type"] == "error"
    assert fake.calls == []


async def test_when_the_mcp_server_does_not_run_agent_2_is_not_started_and_the_page_is_told_why():
    fake = script(init([{"name": "restaurant-data", "status": "failed"}]), assistant(TextBlock(text="vymyšlená odpověď")), result())
    out = await events("2", "Kolik máme vajec?", fake)
    assert [e["type"] for e in out] == ["start", "error"]
    assert "restaurant-data" in out[1]["message"] and "neběží" in out[1]["message"] and "failed" in out[1]["message"]
    assert not any(e["type"] == "text" for e in out)                          # nothing invented


async def test_a_missing_mcp_server_is_reported_too():
    out = await events("2", "dotaz", script(init([]), result()))
    assert out[-1]["type"] == "error" and "není nastavený" in out[-1]["message"]


async def test_an_mcp_problem_does_not_stop_the_agents_that_do_not_need_mcp():
    out = await events("1", "dotaz", script(init([{"name": "restaurant-data", "status": "failed"}]), piece("ok"), result()))
    assert [e["type"] for e in out] == ["start", "text", "done"]


@pytest.mark.parametrize("subtype, word", [("error_max_turns", "limit kroků"), ("error_max_budget_usd", "limit ceny")])
async def test_a_run_that_hits_a_limit_says_so(subtype, word):
    out = await events("1", "dotaz", script(init(), result(subtype=subtype, is_error=True)))
    assert out[-1]["type"] == "error" and word in out[-1]["message"]


@pytest.mark.parametrize("failure, word", [
    (CLINotFoundError(), "uv sync"),
    (ProcessError("exit 1", exit_code=1, stderr="Invalid API key"), "ANTHROPIC_API_KEY"),
    (ProcessError("boom", exit_code=1, stderr="something else"), "selhalo"),
    (RuntimeError("zvláštní chyba"), "Neočekávaná chyba"),
])
async def test_a_failure_of_the_sdk_becomes_a_plain_message(failure, word):
    out = await events("1", "dotaz", script(init(), error=failure))
    assert out[-1]["type"] == "error" and word in out[-1]["message"]
    json.dumps(out[-1])                                                         # and it can be sent to the page


# ---------------------------------------------------------------- a conversation continues with `resume`

SID = "123e4567-e89b-12d3-a456-426614174000"


async def test_a_session_id_continues_the_conversation_with_the_same_agent():
    fake = script(result())
    out = [e async for e in runner.run_agent("3", "doplň suroviny", query_fn=fake, session_id=SID)]
    [call] = fake.calls
    assert call["options"].resume == SID and call["options"].extra_args == {"agent": "recipe-writer"}
    assert out[-1]["type"] == "done"


async def test_without_a_session_id_a_new_conversation_starts():
    fake = script(result())
    await events("1", "dotaz", fake)
    assert fake.calls[0]["options"].resume is None


async def test_a_made_up_session_id_is_refused_before_anything_runs():
    fake = script(result())
    out = [e async for e in runner.run_agent("1", "dotaz", query_fn=fake, session_id="../../etc/passwd")]
    assert out[-1]["type"] == "error" and not fake.calls


async def test_a_missing_permission_tells_the_user_to_trust_the_folder():
    msg = "Claude requested permissions to use mcp__restaurant-data__get_stock, but you haven't granted it yet."
    out = await events("2", "dotaz", script(
        init([{"name": "restaurant-data", "status": "connected"}]),
        assistant(ToolUseBlock(id="t1", name="mcp__restaurant-data__get_stock", input={"ingredient": "vejce"})),
        UserMessage(content=[ToolResultBlock(tool_use_id="t1", content=msg, is_error=True)]),
        result()))
    [blocked] = [e for e in out if e["type"] == "blocked"]
    assert "důvěryhodná" in blocked["message"] and "claude" in blocked["message"]


async def test_other_refusals_keep_their_own_text():
    assert runner.blocked_message("BLOCKED by the recipe guard: zápis jen do recipes/") == "BLOCKED by the recipe guard: zápis jen do recipes/"


def test_a_prompt_hook_verdict_is_shown_without_the_text_of_its_prompt():
    body = ("PreToolUse:Write hook error: [Jsi kontrolor alergenů ... Odpověz pouze tímto JSON.]: "
            "Surovina 'mléko' obsahuje alergen 7, ale sekce Alergeny uvádí 'žádné alergeny'.")
    shown = runner.blocked_message(body)
    assert shown == "Kontrola hookem: Surovina 'mléko' obsahuje alergen 7, ale sekce Alergeny uvádí 'žádné alergeny'."


# ---------------------------------------------------------------- bonus: a sub-agent does part of the work

async def test_the_text_of_a_sub_agent_stays_out_of_the_answer_and_its_tools_are_marked():
    sub_text = AssistantMessage(content=[TextBlock(text="TEXT SUB-AGENTA")], model="m", parent_tool_use_id="toolu_1")
    sub_tool = AssistantMessage(content=[ToolUseBlock(id="t2", name="mcp__restaurant-data__get_stock", input={"ingredient": "vejce"})],
                                model="m", parent_tool_use_id="toolu_1")
    sub_piece = StreamEvent(uuid="u", session_id="s", parent_tool_use_id="toolu_1",
                            event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": "KOUSEK SUB-AGENTA"}})
    out = await events("3", "dotaz", script(
        init(),
        assistant(ToolUseBlock(id="toolu_1", name="Agent", input={"subagent_type": "order-agent", "prompt": "sklad"})),
        sub_tool, sub_piece, sub_text,
        assistant(TextBlock(text="Hotovo, vejce jsou skladem.")), result()))
    tools = [(e["name"], e["input"], e["sub"]) for e in out if e["type"] == "tool"]
    assert tools == [("Agent", "order-agent", False), ("mcp__restaurant-data__get_stock", "vejce", True)]
    text = "".join(e["text"] for e in out if e["type"] == "text")
    assert text == "Hotovo, vejce jsou skladem." and "SUB-AGENTA" not in text


async def test_an_agent_that_ends_without_any_text_does_not_leave_the_answer_empty():
    out = await events("3", "dotaz", script(init(), result()))
    texts = [e["text"] for e in out if e["type"] == "text"]
    assert len(texts) == 1 and "bez textové odpovědi" in texts[0] and out[-1]["type"] == "done"


async def test_a_normal_answer_gets_no_extra_notice():
    out = await events("3", "dotaz", script(init(), piece("Hotovo."), assistant(TextBlock(text="Hotovo.")), result()))
    assert "".join(e["text"] for e in out if e["type"] == "text") == "Hotovo."


async def test_an_invalid_key_becomes_a_czech_message_and_is_not_shown_as_an_answer():
    bad = AssistantMessage(content=[TextBlock(text="Invalid API key · Fix external API key")], model="m", error="authentication_failed")
    out = await events("1", "dotaz", script(init(), bad, result(is_error=True, subtype="success", result="Invalid API key · Fix external API key")))
    assert [e["type"] for e in out] == ["start", "error"]
    assert "ANTHROPIC_API_KEY" in out[-1]["message"] and ".env" in out[-1]["message"]
