"""Shared by the tests: a model that plays a script, and a database that is SQLite or PostgreSQL.

    uv run pytest                                  # SQLite (fast, nothing to start)
    TEST_PG_URL=postgresql://restaurant@127.0.0.1:55432/restaurant PGPASSWORD=... uv run pytest   # the same tests on PostgreSQL

On PostgreSQL every test gets its own empty SCHEMA, so tests cannot see each other's data.
"""

import os
import uuid
from urllib.parse import quote

from restaurant.db import connect

TEST_PG_URL = os.environ.get("TEST_PG_URL")
_schemas: list[str] = []


def new_location(tmp_path) -> str:
    """Where a test's database lives: a SQLite file, or a fresh schema given as a PostgreSQL URL."""
    if not TEST_PG_URL:
        return str(tmp_path / "restaurant.db")
    schema = f"t_{uuid.uuid4().hex[:10]}"
    admin = connect(TEST_PG_URL)
    admin.execute(f"CREATE SCHEMA {schema}")
    admin.close()
    _schemas.append(schema)
    return f"{TEST_PG_URL}?options={quote('-c search_path=' + schema)}"


def memory_db():
    """An empty database for one test (in memory for SQLite)."""
    return connect(new_location(None) if TEST_PG_URL else ":memory:")


def drop_test_schemas() -> None:
    if _schemas:
        admin = connect(TEST_PG_URL)
        for schema in _schemas:
            admin.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        admin.close()

from restaurant.models import Choice, Estimate, PurchasePlan
from restaurant.seed import DISH_POTATO


class ScriptedModels:
    """Plays a script instead of a model. Records what it was asked."""

    def __init__(self, estimates=None, purchase_mistakes=0, mistake="omit"):
        self.estimates = list(estimates if estimates is not None else [Estimate(analog_dish=DISH_POTATO, portions=40, reason="podobné bezlepkové jídlo")])
        self.purchase_mistakes, self.mistake = purchase_mistakes, mistake
        self.estimate_calls, self.purchase_calls = [], []

    async def estimate(self, dish, candidates, passages, problems):
        self.estimate_calls.append({"dish": dish["dish"], "problems": list(problems), "passages": passages})
        return self.estimates.pop(0)

    async def purchase(self, shopping, passages, problems):
        self.purchase_calls.append({"problems": list(problems), "n": len(shopping), "passages": passages})
        choices = [Choice(ingredient=s["ingredient"], supplier=min(s["offers"], key=lambda o: o["cost_if_bought"])["supplier"],
                          reason="nejlevnější nabídka") for s in shopping]
        if len(self.purchase_calls) <= self.purchase_mistakes:
            choices = choices[:-1] if self.mistake == "omit" else choices + [choices[0]]
        return PurchasePlan(choices=choices)


def checkpoint_location(tmp_path, db_location: str) -> str:
    """Checkpoint store for a test: a SQLite file, or the same PostgreSQL schema as the data."""
    return db_location if TEST_PG_URL else f"sqlite:///{tmp_path / 'checkpoints.sqlite'}"
