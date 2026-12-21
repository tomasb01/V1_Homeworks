"""The RAG documents and the database describe the same restaurant.

An agent reads both. If a document says the minimum order is 1500 CZK and the
database says 1800, the agent gets two truths. These tests keep them equal.
"""

import re
from datetime import date
from pathlib import Path

import pytest

from restaurant.allergens import parse_allergens
from helpers import memory_db
from restaurant.db import connect
from restaurant.seed import seed

DOCS = Path(__file__).resolve().parent.parent / "docs"
DAYS_CS = {"Mon": "pondělí", "Tue": "úterý", "Wed": "středa", "Thu": "čtvrtek", "Fri": "pátek"}


@pytest.fixture(scope="module")
def conn():
    c = memory_db()
    seed(c, today=date(2026, 12, 21))
    return c


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def table_rows(text: str, header_start: str) -> list[list[str]]:
    """Cells of the table that follows the line starting with `header_start`."""
    lines = text.splitlines()
    i = next(n for n, line in enumerate(lines) if line.startswith(header_start))
    rows = []
    for line in lines[i + 2:]:  # skip the header and the |:--| line
        if not line.startswith("|"):
            break
        rows.append([c.strip() for c in line.strip("|").split("|")])
    return rows


def test_at_least_five_documents():
    assert len(list(DOCS.rglob("*.md"))) >= 5


def test_every_supplier_document_matches_the_database(conn):
    files = list((DOCS / "dodavatele").glob("*.md"))
    suppliers = {r["name"]: r for r in conn.execute("SELECT * FROM suppliers")}
    assert len(files) == len(suppliers)
    for f in files:
        text = read(f)
        name = re.match(r"# Obchodní podmínky: (.+)", text).group(1).strip()
        s = suppliers[name]
        days = re.search(r"Dny závozu: (.+)", text).group(1)
        assert days.split(", ") == [DAYS_CS[d] for d in s["delivery_days"].split(",")], name
        assert int(re.search(r"Minimální objednávka: (\d+) Kč", text).group(1)) == s["min_order_czk"], name
        assert int(re.search(r"Dodací lhůta: (\d+) d", text).group(1)) == s["lead_days"], name


def test_supplier_document_lists_exactly_what_is_in_the_catalog(conn):
    for f in (DOCS / "dodavatele").glob("*.md"):
        text = read(f)
        name = re.match(r"# Obchodní podmínky: (.+)", text).group(1).strip()
        stocked = [r["name"] for r in conn.execute(
            "SELECT i.name FROM catalog c JOIN ingredients i ON i.id = c.ingredient_id "
            "JOIN suppliers s ON s.id = c.supplier_id WHERE s.name = ?", (name,))]
        sortiment = text.split("## Sortiment")[1].split("##")[0].lower()
        for ingredient in stocked:
            # bulk potatoes/onions are described in words at the wholesaler
            if ingredient in ("brambory", "cibule") and "pytlích" in sortiment:
                continue
            assert ingredient.lower() in sortiment, f"{ingredient} missing in the document of {name}"


def test_every_recipe_document_matches_the_database(conn):
    files = list((DOCS / "receptury").glob("*.md"))
    menu = {r["name"] for r in conn.execute(
        "SELECT d.name FROM menu m JOIN dishes d ON d.id = m.dish_id WHERE m.week_start = '2026-12-28'")}
    assert {re.match(r"# (.+)", read(f)).group(1).strip() for f in files} == menu
    for f in files:
        text = read(f)
        dish = re.match(r"# (.+)", text).group(1).strip()
        in_doc = {}
        for name, qty, unit in re.findall(r"^- (.+): ([\d,]+) (kg|l|ks)$",
                                          text.split("## Suroviny na 1 porci")[1].split("##")[0], re.M):
            in_doc[name] = (float(qty.replace(",", ".")), unit)
        in_db = {r["name"]: (r["qty_per_portion"], r["unit"]) for r in conn.execute(
            "SELECT i.name, r.qty_per_portion, i.unit FROM recipe_lines r JOIN dishes d ON d.id = r.dish_id "
            "JOIN ingredients i ON i.id = r.ingredient_id WHERE d.name = ?", (dish,))}
        assert in_doc == in_db, dish


def test_allergen_table_matches_the_database(conn):
    text = read(DOCS / "alergeny" / "alergeny-surovin-a-nahrady.md")
    in_doc = {n: parse_allergens(a) for n, a in table_rows(text, "| Surovina | Alergen |")}
    in_db = {r["name"]: parse_allergens(r["allergens"])
             for r in conn.execute("SELECT name, allergens FROM ingredients WHERE allergens <> ''")}
    assert in_doc == in_db


def test_substitution_table_matches_the_database_and_the_rule(conn):
    text = read(DOCS / "alergeny" / "alergeny-surovin-a-nahrady.md")
    allergens = {r["name"]: parse_allergens(r["allergens"]) for r in conn.execute("SELECT * FROM ingredients")}
    pairs_in_db = {(r["o"], r["s"]) for r in conn.execute(
        "SELECT o.name AS o, s.name AS s FROM ingredient_substitutes x "
        "JOIN ingredients o ON o.id = x.ingredient_id JOIN ingredients s ON s.id = x.substitute_id")}
    pairs_in_doc = set()
    for original, substitute, allowed, _reason in table_rows(text, "| Původní surovina |"):
        pairs_in_doc.add((original, substitute))
        rule_says_ok = allergens[substitute] <= allergens[original]
        assert (allowed == "ano") == rule_says_ok, f"{original} -> {substitute}"
    assert pairs_in_doc == pairs_in_db


def test_all_14_allergens_are_in_the_regulation_summary():
    text = read(DOCS / "alergeny" / "narizeni-1169-2011-shrnuti.md")
    assert len(table_rows(text, "| Číslo | Alergen |")) == 14
