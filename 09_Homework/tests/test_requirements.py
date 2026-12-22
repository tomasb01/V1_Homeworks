"""The mandatory core of the homework (HW.md), checked from the files of the project. No model is called."""

import ast
import json
import re
from pathlib import Path

import pytest

from app import runner

ROOT = Path(__file__).resolve().parent.parent
AGENT_FILES = {p.stem: p for p in (ROOT / ".claude" / "agents").glob("*.md")}
SETTINGS = json.loads((ROOT / ".claude" / "settings.json").read_text())
MCP = json.loads((ROOT / ".mcp.json").read_text())


def frontmatter(path: Path) -> dict:
    head = path.read_text().split("---")[1]
    return {k.strip(): v.strip() for k, v in (line.split(":", 1) for line in head.strip().splitlines() if ":" in line)}


def tools(name: str) -> list[str]:
    return [t.strip() for t in frontmatter(AGENT_FILES[name])["tools"].split(",")]


# 1 - three agents in files, the code defines none
def test_1_the_three_buttons_run_three_agent_files_with_name_description_tools_and_model():
    assert sorted(AGENT_FILES) >= ["order-agent", "recipe-expert", "recipe-writer", "stock-checker"]
    assert [runner.AGENTS[b]["name"] for b in "123"] == ["recipe-expert", "order-agent", "recipe-writer"]
    for name in ("recipe-expert", "order-agent", "recipe-writer"):
        meta = frontmatter(AGENT_FILES[name])
        assert meta["name"] == name and meta["description"] and meta["tools"] and meta["model"] == "haiku"


def test_1_the_python_code_has_no_agents_argument_and_no_system_prompt():
    for path in [*(ROOT / "app").glob("*.py"), *(ROOT / "mcp_server").glob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.keyword):
                assert node.arg not in ("agents", "system_prompt", "append_system_prompt"), f"{path.name}: {node.arg}="


# 2 - agent 1 only reads
def test_2_agent_1_has_only_tools_that_read_files():
    assert set(tools("recipe-expert")) <= {"Read", "Grep", "Glob"} and tools("recipe-expert")


# 3 - agent 2 works through the MCP server of .mcp.json
def test_3_agent_2_has_only_tools_of_a_server_that_is_in_mcp_json():
    server = next(iter(MCP["mcpServers"]))
    assert all(t.startswith(f"mcp__{server}__") for t in tools("order-agent"))
    from fastmcp import Client  # noqa: F401 - the same names exist on the server
    from mcp_server.server import mcp
    import asyncio

    async def names():
        async with Client(mcp) as c:
            return {t.name for t in await c.list_tools()}
    assert {t.split("__", 2)[2] for t in tools("order-agent")} <= asyncio.run(names())


# 4 - agent 3 uses a skill
def test_4_agent_3_can_load_the_skill_and_its_prompt_says_when():
    assert "Skill" in tools("recipe-writer")
    skills = [p.parent.name for p in (ROOT / ".claude" / "skills").glob("*/SKILL.md")]
    assert skills and all(s in AGENT_FILES["recipe-writer"].read_text() for s in skills)


# 5 - a hook that does real work
def test_5_there_is_a_command_hook_whose_script_exists_and_it_blocks():
    commands = [h["command"] for ev in SETTINGS["hooks"].values() for e in ev for h in e["hooks"] if h["type"] == "command"]
    assert commands and all((ROOT / re.search(r"\.claude/hooks/\w+\.py", c).group(0)).exists() for c in commands)
    assert "permissionDecision" in (ROOT / ".claude" / "hooks" / "guard.py").read_text()


# 6 - minimal permissions, no bypass
def test_6_permissions_are_listed_and_nothing_bypasses_them():
    allow = SETTINGS["permissions"]["allow"]
    assert allow and "Bash" not in allow and "Write" not in allow and "*" not in allow
    assert SETTINGS["permissions"].get("defaultMode") not in ("bypassPermissions", "acceptEdits")
    for path in [*(ROOT / "app").glob("*.py"), *(ROOT / "scripts").glob("*"), ROOT / ".claude" / "settings.json"]:
        code = "\n".join(l for l in path.read_text().splitlines() if not l.lstrip().startswith(("#", '"""')) and "never bypass" not in l)
        assert "bypassPermissions" not in code and "dangerously" not in code.lower(), path.name


# 7 + 8 - the code runs the agent of the button, with the project settings only
@pytest.mark.parametrize("button,name", [("1", "recipe-expert"), ("2", "order-agent"), ("3", "recipe-writer")])
def test_7_8_options_select_the_agent_by_the_button_and_read_only_the_project(button, name):
    options = runner.build_options(runner.AGENTS[button]["name"])
    assert options.extra_args == {"agent": name} and options.setting_sources == ["project"]
    assert options.permission_mode == "default"


# 11 - limits
def test_11_every_run_has_limits():
    options = runner.build_options("order-agent")
    assert 0 < options.max_turns <= 30 and 0 < options.max_budget_usd <= 1.0


# 12 - no secrets
def test_12_no_key_in_the_files_and_env_is_ignored():
    pattern = re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}")
    skip = {".venv", "__pycache__", ".pytest_cache", "logs", "data"}
    for path in ROOT.rglob("*"):
        if path.is_file() and not skip & set(path.relative_to(ROOT).parts) and path.name != ".env" and path.suffix not in (".db", ".lock"):
            assert not pattern.search(path.read_text(errors="ignore")), path
    ignore = (ROOT / ".gitignore").read_text()
    assert re.search(r"^\.env$", ignore, re.M) and "!.env.example" in ignore
    assert "INSERT_YOUR" in (ROOT / ".env.example").read_text()
    assert "KEY" not in (ROOT / ".mcp.json").read_text().upper().replace("API_KEY_PLACEHOLDER", "")


# README
@pytest.mark.parametrize("needle", ["claude --agent", "uv sync", "seed", "důvěr", "Testovací scénáře", "| Tlačítko |", "restaurant-data",
                                    "set_order_list_item", "Architektura", "ANTHROPIC_API_KEY"])
def test_readme_contains_what_the_homework_asks_for(needle):
    assert needle in (ROOT / "README.md").read_text()


def test_the_six_scenarios_are_listed_in_the_readme():
    readme = (ROOT / "README.md").read_text()
    assert all(re.search(rf"^\| {n} \|", readme, re.M) for n in range(1, 7))
