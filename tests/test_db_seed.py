import sqlite3
from datetime import date

import pytest

from restaurant.allergens import parse_allergens
from helpers import memory_db
from restaurant.db import INTEGRITY_ERRORS, connect
from restaurant.seed import NEW_DISH, NEXT_WEEK_MENU, next_monday, seed


@pytest.fixture
def conn():
    c = memory_db()
    seed(c, today=date(2026, 12, 21))  # a Monday
    return c


def rows(conn, sql, *args):
    return [dict(r) for r in conn.execute(sql, args)]


def test_next_monday():
    assert next_monday(date(2026, 12, 20)) == date(2026, 12, 21)  # Sunday -> next day
    assert next_monday(date(2026, 12, 21)) == date(2026, 12, 28)  # Monday -> a week later
    assert next_monday(date(2026, 12, 23)) == date(2026, 12, 28)


def test_restaurant_name(conn):
    assert conn.execute("SELECT name FROM restaurant").fetchone()[0] == "Vinohradské dobroty"


def test_seed_returns_ordered_week(conn):
    c = memory_db()
    assert seed(c, today=date(2026, 12, 20)) == "2026-12-21"


def test_four_weeks_of_sales_and_menu_changes_weekly(conn):
    weeks = [r["week_start"] for r in rows(conn, "SELECT DISTINCT week_start FROM sales ORDER BY 1")]
    assert weeks == ["2026-11-30", "2026-12-07", "2026-12-14", "2026-12-21"]
    menus = {w: frozenset(r["dish_id"] for r in rows(conn, "SELECT dish_id FROM menu WHERE week_start=?", w))
             for w in weeks}
    assert len(set(menus.values())) > 1, "the menu should differ from week to week"


def test_every_sold_dish_was_on_that_weeks_menu(conn):
    orphans = rows(conn, "SELECT s.* FROM sales s LEFT JOIN menu m USING (week_start, dish_id) "
                         "WHERE m.dish_id IS NULL")
    assert orphans == []


def test_next_week_menu_has_a_dish_without_history(conn):
    menu = rows(conn, "SELECT d.name FROM menu m JOIN dishes d ON d.id = m.dish_id WHERE m.week_start='2026-12-28'")
    assert {m["name"] for m in menu} == set(NEXT_WEEK_MENU)
    sold = {r["name"] for r in rows(conn, "SELECT DISTINCT d.name FROM sales s JOIN dishes d ON d.id = s.dish_id")}
    assert NEW_DISH in {m["name"] for m in menu} and NEW_DISH not in sold


def test_every_menu_dish_ingredient_is_orderable_and_in_stock_table(conn):
    missing = rows(conn, """
        SELECT DISTINCT i.name FROM menu m JOIN recipe_lines r ON r.dish_id = m.dish_id
        JOIN ingredients i ON i.id = r.ingredient_id
        WHERE m.week_start = '2026-12-28'
          AND (i.id NOT IN (SELECT ingredient_id FROM catalog) OR i.id NOT IN (SELECT ingredient_id FROM stock))""")
    assert missing == []


def test_all_allergens_are_valid_eu_allergens(conn):
    for r in rows(conn, "SELECT name, allergens FROM ingredients"):
        parse_allergens(r["allergens"])


def test_parse_allergens_rejects_unknown():
    with pytest.raises(ValueError, match="kiwi"):
        parse_allergens("gluten,kiwi")


def test_seed_contains_a_forbidden_substitution(conn):
    """The allergen rule needs something to stop: cream -> oat drink adds gluten."""
    r = rows(conn, """SELECT o.allergens AS orig, s.allergens AS sub FROM ingredient_substitutes x
                      JOIN ingredients o ON o.id = x.ingredient_id JOIN ingredients s ON s.id = x.substitute_id
                      WHERE o.name = 'smetana ke šlehání' AND s.name = 'ovesný nápoj'""")[0]
    assert not parse_allergens(r["sub"]) <= parse_allergens(r["orig"])


def test_one_active_order_batch_per_week_in_the_database(conn):
    ins = "INSERT INTO order_batches (week_start, status, created_at) VALUES ('2026-12-28', ?, 'now')"
    conn.execute(ins, ("draft",))
    with pytest.raises(INTEGRITY_ERRORS):
        conn.execute(ins, ("draft",))
    with pytest.raises(INTEGRITY_ERRORS):
        conn.execute(ins, ("sent",))
    conn.execute("UPDATE order_batches SET status='rejected'")  # a rejected batch frees the week
    conn.execute(ins, ("draft",))


def test_foreign_keys_enforced(conn):
    with pytest.raises(INTEGRITY_ERRORS):
        conn.execute("INSERT INTO stock VALUES (9999, 1, 'now')")


def test_gluten_free_cake_cannot_get_wheat_flour(conn):
    """Buckwheat flour -> wheat flour would add gluten to a gluten-free dish."""
    r = rows(conn, """SELECT s.allergens AS sub FROM ingredient_substitutes x
                      JOIN ingredients o ON o.id = x.ingredient_id JOIN ingredients s ON s.id = x.substitute_id
                      WHERE o.name = 'pohanková mouka' AND s.name = 'mouka hladká'""")[0]
    assert "gluten" in parse_allergens(r["sub"])


def test_next_week_menu_uses_sesame_and_gluten_dishes(conn):
    """The five real dishes cover allergens the rule must know about."""
    found = {a for r in rows(conn, """
        SELECT DISTINCT i.allergens FROM menu m JOIN recipe_lines rl ON rl.dish_id = m.dish_id
        JOIN ingredients i ON i.id = rl.ingredient_id WHERE m.week_start = '2026-12-28'""")
             for a in parse_allergens(r["allergens"])}
    assert {"sezam", "gluten", "vejce", "mléko", "celer"} <= found
