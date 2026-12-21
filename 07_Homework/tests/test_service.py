from datetime import date

import pytest

from restaurant import service
from helpers import memory_db
from restaurant.db import connect
from restaurant.seed import DISH_CAKE, seed
from restaurant.service import ServiceError

WEEK = "2026-12-28"


@pytest.fixture
def conn():
    c = memory_db()
    seed(c, today=date(2026, 12, 21))
    return c


# 20 kg of duck = 3400 CZK, above the butcher's minimum of 3000 CZK
def line(supplier="Řeznictví Dvořák", ingredient="kachní stehno", qty=20, reason="35 porcí krát 0,35 kg", **extra):
    return {"supplier": supplier, "ingredient": ingredient, "qty": qty, "reason": reason, **extra}


# ------------------------------------------------------------ reads

def test_get_stock_all_and_named(conn):
    assert len(service.get_stock(conn)) == 40
    one = service.get_stock(conn, ["kachní stehno"])
    assert one == [{"ingredient": "kachní stehno", "qty": 3.0, "unit": "kg", "updated_at": "2026-12-27"}]


def test_get_stock_partial_name_and_typo_hint(conn):
    assert service.get_stock(conn, ["kachní"])[0]["ingredient"] == "kachní stehno"
    with pytest.raises(ServiceError, match="Did you mean: kachní stehno"):
        service.get_stock(conn, ["kachni stehno"])


def test_ambiguous_name_is_an_error(conn):
    with pytest.raises(ServiceError, match="ambiguous"):
        service.get_stock(conn, ["mouka"])


def test_get_menu_has_recipes(conn):
    menu = service.get_menu(conn, WEEK)
    assert len(menu["dishes"]) == 5
    cake = next(d for d in menu["dishes"] if d["dish"] == DISH_CAKE)
    assert {"ingredient": "tvaroh", "qty_per_portion": 0.1, "unit": "kg"} in cake["recipe"]


@pytest.mark.parametrize("bad", ["28.12.2026", "2026-12-29", "", "banana"])
def test_week_must_be_a_monday_date(conn, bad):
    with pytest.raises(ServiceError, match="week_start"):
        service.get_menu(conn, bad)


def test_menu_of_unknown_week(conn):
    with pytest.raises(ServiceError, match="no menu"):
        service.get_menu(conn, "2030-01-07")


def test_sales_missing_week_is_none_and_not_in_average(conn):
    sales = service.get_sales(conn, weeks=4)
    assert len(sales["weeks"]) == 4
    for d in sales["dishes"]:
        values = list(d["portions_by_week"].values())
        cooked = [v for v in values if v is not None]
        assert d["weeks_cooked"] == len(cooked)
        assert d["average_portions_when_cooked"] == round(sum(cooked) / len(cooked), 1)
    assert any(None in d["portions_by_week"].values() for d in sales["dishes"]), "menu rotates: a gap must exist"


def test_sales_lists_the_dish_that_was_never_cooked(conn):
    assert service.get_sales(conn)["never_sold"] == [DISH_CAKE]


def test_sales_weeks_limit(conn):
    assert len(service.get_sales(conn, weeks=2)["weeks"]) == 2
    with pytest.raises(ServiceError):
        service.get_sales(conn, weeks=0)


def test_search_catalog_offers_sorted_by_price_with_terms(conn):
    r = service.search_catalog(conn, "brambory")
    assert [o["supplier"] for o in r["offers"]] == ["Velkoobchod Mléko & Sucho", "Zelenina Novák"]
    assert r["offers"][0]["min_order_czk"] == 2000 and r["offers"][0]["delivery_days"] == "Wed"


def test_search_catalog_marks_forbidden_substitutes(conn):
    subs = {s["ingredient"]: s for s in service.search_catalog(conn, "smetana ke šlehání")["substitutes"]}
    assert subs["kokosové mléko"]["allowed"] is True
    assert subs["ovesný nápoj"] == {"ingredient": "ovesný nápoj", "allowed": False,
                                    "reason": "would add allergen: gluten"}
    assert subs["sójový nápoj"]["allowed"] is False
    flour = {s["ingredient"]: s["allowed"] for s in service.search_catalog(conn, "pohanková mouka")["substitutes"]}
    assert flour == {"mouka hladká": False, "tapiokový škrob": True}


# ------------------------------------------------------------ draft_order

def test_draft_order_saves_a_draft_with_prices_and_totals(conn):
    r = service.draft_order(conn, WEEK, [line(), line("Zelenina Novák", "brambory", 100, "70 porcí"),
                                         line("Zelenina Novák", "celer", 5, "kořenová zelenina")])
    assert r["status"] == "draft" and r["week_start"] == WEEK
    assert r["supplier_totals"]["Řeznictví Dvořák"] == {"total_czk": 3400.0, "min_order_czk": 3000,
                                                        "meets_minimum": True}
    assert r["supplier_totals"]["Zelenina Novák"]["total_czk"] == 1560.0
    assert conn.execute("SELECT COUNT(*) FROM order_lines").fetchone()[0] == 3


def test_second_order_for_the_same_week_is_refused_and_nothing_is_saved(conn):
    first = service.draft_order(conn, WEEK, [line()])
    with pytest.raises(ServiceError, match=f"already has an order .*batch {first['batch_id']}"):
        service.draft_order(conn, WEEK, [line(qty=25)])
    assert conn.execute("SELECT COUNT(*) FROM order_batches").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM order_lines").fetchone()[0] == 1


def test_rejected_order_frees_the_week(conn):
    first = service.draft_order(conn, WEEK, [line()])
    service.reject_order(conn, first["batch_id"])
    assert service.draft_order(conn, WEEK, [line()])["status"] == "draft"


@pytest.mark.parametrize("bad, message", [
    (line(qty=7), "not a whole number of packs.*nearest valid: 5"),
    (line(qty=0), "positive"),
    (line(qty=-5), "positive"),
    (line(qty="10"), "positive"),
    (line(reason="  "), "reason is required"),
    (line(supplier="Neznámý s.r.o."), "Unknown supplier"),
    (line(ingredient="jednorožec"), "Unknown ingredient"),
    (line(supplier="Zelenina Novák"), "does not sell kachní stehno.*Řeznictví Dvořák"),
])
def test_draft_order_rejects_bad_lines_with_a_helpful_message(conn, bad, message):
    with pytest.raises(ServiceError, match=message):
        service.draft_order(conn, WEEK, [bad])
    assert conn.execute("SELECT COUNT(*) FROM order_batches").fetchone()[0] == 0


def test_one_bad_line_saves_nothing(conn):
    with pytest.raises(ServiceError, match="line 2"):
        service.draft_order(conn, WEEK, [line(), line(qty=7)])
    assert conn.execute("SELECT COUNT(*) FROM order_batches").fetchone()[0] == 0


def test_duplicate_line_and_empty_order(conn):
    with pytest.raises(ServiceError, match="listed twice"):
        service.draft_order(conn, WEEK, [line(), line()])
    with pytest.raises(ServiceError, match="at least one line"):
        service.draft_order(conn, WEEK, [])


def test_get_week_order(conn):
    assert service.get_week_order(conn, WEEK)["batch"] is None
    made = service.draft_order(conn, WEEK, [line()])
    assert service.get_week_order(conn, WEEK)["batch"]["batch_id"] == made["batch_id"]


# ------------------------------------------------------------ approval and sending

def test_agent_cannot_send_a_draft(conn):
    batch = service.draft_order(conn, WEEK, [line()])
    with pytest.raises(ServiceError, match="still a draft.*chef approves"):
        service.send_order(conn, batch["batch_id"])
    assert service.get_week_order(conn, WEEK)["batch"]["status"] == "draft"


def test_approved_order_is_sent_exactly_once(conn):
    batch = service.draft_order(conn, WEEK, [line()])
    service.approve_order(conn, batch["batch_id"])
    sent = service.send_order(conn, batch["batch_id"])
    assert sent["status"] == "sent" and sent["sent_at"] and "Řeznictví Dvořák" in sent["message"]
    with pytest.raises(ServiceError, match="already sent"):
        service.send_order(conn, batch["batch_id"])


def test_rejected_order_cannot_be_sent(conn):
    batch = service.draft_order(conn, WEEK, [line()])
    service.reject_order(conn, batch["batch_id"])
    with pytest.raises(ServiceError, match="rejected"):
        service.send_order(conn, batch["batch_id"])


def test_only_a_draft_can_be_approved(conn):
    batch = service.draft_order(conn, WEEK, [line()])
    service.approve_order(conn, batch["batch_id"])
    with pytest.raises(ServiceError, match="Only a draft"):
        service.approve_order(conn, batch["batch_id"])


def test_unknown_order_id(conn):
    with pytest.raises(ServiceError, match="no order with id 99"):
        service.send_order(conn, 99)


# ------------------------------------------------------------ hard rule: minimum order

def test_order_below_the_suppliers_minimum_is_refused(conn):
    with pytest.raises(ServiceError, match=r"Minimum order not reached.*Řeznictví Dvořák: 1700\.0 CZK, minimum 3000"):
        service.draft_order(conn, WEEK, [line(qty=10)])
    assert conn.execute("SELECT COUNT(*) FROM order_batches").fetchone()[0] == 0


def test_one_supplier_below_minimum_refuses_the_whole_order(conn):
    lines = [line(), line("Zelenina Novák", "brambory", 25, "70 porcí")]  # potatoes 350 CZK < 1500
    with pytest.raises(ServiceError, match="Zelenina Novák: 350.0 CZK, minimum 1500"):
        service.draft_order(conn, WEEK, lines)
    assert conn.execute("SELECT COUNT(*) FROM order_batches").fetchone()[0] == 0


def test_the_minimum_counts_all_lines_of_one_supplier(conn):
    # carrots 50 kg = 1000 CZK and oranges 20 kg = 760 CZK: each alone is below 1500, together 1760
    novak = [line("Zelenina Novák", "mrkev", 50, "a"), line("Zelenina Novák", "pomeranče", 20, "b")]
    r = service.draft_order(conn, WEEK, [line(), *novak])
    assert r["supplier_totals"]["Zelenina Novák"] == {"total_czk": 1760.0, "min_order_czk": 1500,
                                                      "meets_minimum": True}


# ------------------------------------------------------------ hard rule: no new allergen

def test_allowed_replacement_is_accepted(conn):
    ok = line("Velkoobchod Mléko & Sucho", "kokosové mléko", 24, "smetana došla", replaces="smetana ke šlehání")
    r = service.draft_order(conn, WEEK, [ok])
    assert r["lines"][0]["ingredient"] == "kokosové mléko"


@pytest.mark.parametrize("ingredient, replaces, allergen", [
    ("ovesný nápoj", "smetana ke šlehání", "gluten"),
    ("sójový nápoj", "smetana ke šlehání", "sója"),
])
def test_replacement_that_adds_an_allergen_is_refused(conn, ingredient, replaces, allergen):
    bad = line("Velkoobchod Mléko & Sucho", ingredient, 24, "levnější", replaces=replaces)
    with pytest.raises(ServiceError, match=f"cannot replace {replaces}.*would add the allergen {allergen}"):
        service.draft_order(conn, WEEK, [bad])
    assert conn.execute("SELECT COUNT(*) FROM order_batches").fetchone()[0] == 0


def test_wheat_flour_cannot_replace_buckwheat_flour(conn):
    bad = line("Velkoobchod Mléko & Sucho", "mouka hladká", 100, "levnější", replaces="pohanková mouka")
    with pytest.raises(ServiceError, match="would add the allergen gluten"):
        service.draft_order(conn, WEEK, [bad])


def test_replacement_that_is_not_listed_is_refused(conn):
    bad = line("Velkoobchod Mléko & Sucho", "vejce", 60, "x", replaces="smetana ke šlehání")
    with pytest.raises(ServiceError, match="not a listed replacement"):
        service.draft_order(conn, WEEK, [bad])


def test_unknown_original_in_replaces(conn):
    bad = line("Velkoobchod Mléko & Sucho", "kokosové mléko", 24, "x", replaces="jednorožec")
    with pytest.raises(ServiceError, match="replaces: Unknown ingredient"):
        service.draft_order(conn, WEEK, [bad])


# ------------------------------------------------------------ notes for the chef and his changes

def packed(**kw):
    """A duck line with the planner's information: 21.5 kg needed with reserve, 4 packs would do without it."""
    return line(qty=25, needed_qty=21.5, min_qty=20, **kw)


def test_chef_notes_say_how_much_could_be_saved(conn):
    draft = service.draft_order(conn, WEEK, [packed(), line("Zelenina Novák", "mrkev", 300, "a", needed_qty=280, min_qty=300)])
    assert len(draft["chef_notes"]) == 1       # carrots: nothing to decide, so no note
    note = draft["chef_notes"][0]
    assert note.startswith("kachní stehno: potřeba 21,5 kg s rezervou, objednáno 25 kg (5× 5)")
    assert "Bez rezervy stačí 20 kg (4×), ušetříte 5 kg" in note and "jen celá balení" in note
    duck = next(l for l in draft["lines"] if l["ingredient"] == "kachní stehno")
    assert duck["surplus"] == pytest.approx(3.5) and duck["min_qty"] == 20


def test_a_line_needed_only_for_the_reserve_can_be_skipped(conn):
    mrkev = line("Zelenina Novák", "mrkev", 50, "a", needed_qty=0.4, min_qty=0)
    draft = service.draft_order(conn, WEEK, [line(), *[mrkev, line("Zelenina Novák", "pomeranče", 40, "b")]])
    assert "mrkev: bez rezervy 10 % by nákup nebyl potřeba" in draft["chef_notes"][0]
    assert "Můžete řádek vynechat" in draft["chef_notes"][0]


def test_no_notes_without_planner_information(conn):
    assert service.draft_order(conn, WEEK, [line()])["chef_notes"] == []


def test_planner_fields_are_validated(conn):
    with pytest.raises(ServiceError, match="needed_qty must be a number >= 0"):
        service.draft_order(conn, WEEK, [line(needed_qty=-1)])


def test_chef_can_order_fewer_packs(conn):
    draft = service.draft_order(conn, WEEK, [packed()])
    duck_id = draft["lines"][0]["line_id"]
    after = service.adjust_line(conn, duck_id, 20)          # 4 packs instead of 5; 20 kg = 3400 CZK, above the 3000 minimum
    assert after["lines"][0]["qty"] == 20.0 and after["supplier_totals"]["Řeznictví Dvořák"]["total_czk"] == 3400.0


def test_chef_cannot_order_a_part_of_a_pack(conn):
    draft = service.draft_order(conn, WEEK, [packed()])
    with pytest.raises(ServiceError, match="not a whole number of packs of 5"):
        service.adjust_line(conn, draft["lines"][0]["line_id"], 12)


def test_chef_can_remove_a_line_but_not_the_last_one(conn):
    draft = service.draft_order(conn, WEEK, [line(), line("Zelenina Novák", "mrkev", 300, "a"),
                                             line("Zelenina Novák", "pomeranče", 40, "b")])
    ids = {l["ingredient"]: l["line_id"] for l in draft["lines"]}
    assert len(service.adjust_line(conn, ids["pomeranče"], 0)["lines"]) == 2
    service.adjust_line(conn, ids["mrkev"], 0)
    with pytest.raises(ServiceError, match="last line"):
        service.adjust_line(conn, ids["kachní stehno"], 0)


def test_approval_is_refused_when_the_chefs_change_drops_a_supplier_below_the_minimum(conn):
    draft = service.draft_order(conn, WEEK, [line(), line("Zelenina Novák", "mrkev", 300, "a")])   # 6000 CZK at Novák
    carrots = next(l["line_id"] for l in draft["lines"] if l["ingredient"] == "mrkev")
    service.adjust_line(conn, carrots, 5)                                                          # 100 CZK < 1500
    with pytest.raises(ServiceError, match=r"Cannot approve, minimum order not reached - Zelenina Novák: 100.0 CZK"):
        service.approve_order(conn, draft["batch_id"])
    assert service.get_week_order(conn, WEEK)["batch"]["status"] == "draft"
    service.adjust_line(conn, carrots, 0)                                                          # remove the supplier's lines
    assert service.approve_order(conn, draft["batch_id"])["status"] == "approved"


def test_only_a_draft_can_be_changed(conn):
    draft = service.draft_order(conn, WEEK, [line()])
    service.approve_order(conn, draft["batch_id"])
    with pytest.raises(ServiceError, match="Only a draft can be changed"):
        service.adjust_line(conn, draft["lines"][0]["line_id"], 25)
    with pytest.raises(ServiceError, match="no order line with id 999"):
        service.adjust_line(conn, 999, 5)
