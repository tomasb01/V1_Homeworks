"""The commands the chef and the CronJob use, run like a user would: main([...]) and read what it prints."""

from contextlib import closing
from datetime import date

import pytest
from helpers import ScriptedModels

from restaurant import service
from restaurant.cli import main
from helpers import checkpoint_location, new_location
from restaurant.db import connect
from restaurant.seed import seed

WEEK = "2026-12-28"


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = new_location(tmp_path)
    with closing(connect(db)) as c:
        seed(c, today=date(2026, 12, 21))
    monkeypatch.setenv("RESTAURANT_DB", str(db))
    monkeypatch.setenv("CHECKPOINT_URL", checkpoint_location(tmp_path, db))
    return db


def cli(capfd, *argv, models=None):
    code = main([*argv, "--week", WEEK], models=models)
    out = capfd.readouterr()
    return code, out.out, out.err


def db_orders(db):
    with closing(connect(db)) as c:
        return [dict(r) for r in c.execute("SELECT id, status FROM order_batches")]


def planned(env, capfd, models=None):
    models = models or ScriptedModels()
    code, out, _ = cli(capfd, "plan", models=models)
    assert code == 0
    return models, out


# ------------------------------------------------------------ plan

def test_plan_runs_until_the_chef_is_needed_and_says_what_to_do(env, capfd):
    models, out = planned(env, capfd)
    assert "Plánuji týden od 2026-12-28" in out and "[estimate]" in out and "[purchase]" in out
    assert "Objednávka 1 na týden od 2026-12-28, stav: draft" in out
    assert "Odhady, které je třeba zkontrolovat" in out and "Domácí koláč z pohanky: 40 porcí" in out
    assert "K rozhodnutí" in out and "bageta: potřeba 20,4 ks" in out
    assert "approve" in out and "reject" in out
    assert db_orders(env) == [{"id": 1, "status": "draft"}]


def test_planning_the_same_week_again_changes_nothing_and_does_not_ask_the_model(env, capfd):
    models, _ = planned(env, capfd)
    code, out, _ = cli(capfd, "plan", models=models)
    assert code == 0 and "už je naplánovaný a čeká na kuchaře" in out
    assert len(models.purchase_calls) == 1 and len(db_orders(env)) == 1


def test_plan_exit_code_3_when_no_valid_order_can_be_made(env, capfd):
    code, out, _ = cli(capfd, "plan", models=ScriptedModels(purchase_mistakes=99, mistake="duplicate"))
    assert code == 3 and "Nepodařilo se sestavit platnou objednávku" in out and "already covered" in out
    assert db_orders(env) == []


# ------------------------------------------------------------ the chef

def test_status_and_show(env, capfd):
    assert cli(capfd, "status")[1].strip() == "ještě nenaplánováno"
    assert "zatím není naplánovaný" in cli(capfd, "show")[1]
    planned(env, capfd)
    assert cli(capfd, "status")[1].strip() == "čeká na kuchaře"
    code, out, _ = cli(capfd, "show")
    assert code == 0 and "Součty podle dodavatelů" in out and "kachní stehno" in out


def test_approve_sends_the_order(env, capfd):
    planned(env, capfd)
    code, out, _ = cli(capfd, "approve")
    assert code == 0 and "Hotovo: Order sent to" in out and "(simulated)" in out
    assert db_orders(env) == [{"id": 1, "status": "sent"}]
    assert cli(capfd, "status")[1].strip() == "hotovo"


def test_the_chef_changes_the_packs_then_approves(env, capfd):
    _, out = planned(env, capfd)
    line = next(l for l in out.splitlines() if " bageta " in l)
    line_id = int(line.split()[0])
    code, _, _ = cli(capfd, "approve", "--set", f"{line_id}=20")
    assert code == 0
    with closing(connect(env)) as c:
        assert c.execute("SELECT qty FROM order_lines WHERE id = ?", (line_id,)).fetchone()[0] == 20.0


def test_approval_below_a_suppliers_minimum_is_refused_and_the_week_still_waits(env, capfd):
    _, out = planned(env, capfd)
    butcher = [int(l.split()[0]) for l in out.splitlines() if "Řeznictví Dvořák" in l and l.split()[0].isdigit()]
    cuts = [x for i in butcher[:-1] for x in ("--set", f"{i}=0")]
    code, out, _ = cli(capfd, "approve", *cuts)
    assert code == 2 and "minimum order not reached" in out and "Řeznictví Dvořák" in out
    assert cli(capfd, "status")[1].strip() == "čeká na kuchaře"
    assert db_orders(env) == [{"id": 1, "status": "draft"}]


def test_reject(env, capfd):
    planned(env, capfd)
    code, out, _ = cli(capfd, "reject")
    assert code == 0 and "zamítnuta" in out and db_orders(env) == [{"id": 1, "status": "rejected"}]


def test_approve_without_a_plan_is_refused(env, capfd):
    code, out, _ = cli(capfd, "approve")
    assert code == 2 and "nečeká na schválení" in out and db_orders(env) == []


def test_approving_twice_does_not_send_twice(env, capfd):
    planned(env, capfd)
    cli(capfd, "approve")
    code, out, _ = cli(capfd, "approve")
    assert code == 2 and "nečeká na schválení" in out and db_orders(env) == [{"id": 1, "status": "sent"}]


# ------------------------------------------------------------ bad input and services that are down

def test_a_week_that_is_not_a_monday_is_refused(env, capfd):
    code = main(["plan", "--week", "2026-12-29"], models=ScriptedModels())
    assert code == 2 and "není pondělí" in capfd.readouterr().err


def test_a_bad_set_argument_is_explained(env, capfd):
    planned(env, capfd)
    with pytest.raises(SystemExit, match="ID=MNOŽSTVÍ"):
        main(["approve", "--week", WEEK, "--set", "bageta"])


def test_the_mcp_server_is_down_exit_1_and_a_readable_message(env, capfd, monkeypatch):
    monkeypatch.setenv("MCP_URL", "http://127.0.0.1:1/mcp")
    code, out, err = cli(capfd, "plan", models=ScriptedModels())
    assert code == 1 and err.startswith("Chyba:") and "Traceback" not in err
    assert db_orders(env) == []


def test_the_ai_gateway_is_down_exit_1_and_nothing_is_saved(env, capfd, monkeypatch):
    monkeypatch.setenv("LITELLM_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("LITELLM_API_KEY", "x")
    code, out, err = cli(capfd, "plan")                  # the real LlmModels, pointing nowhere
    assert code == 1 and "AI gateway" in err and "Traceback" not in err
    assert db_orders(env) == []
