from datetime import date

import pytest

from restaurant import planning, service
from helpers import memory_db
from restaurant.db import connect
from restaurant.planning import PlanError
from restaurant.seed import DISH_CAKE, DISH_DUCK, DISH_POTATO, seed

WEEK = "2026-12-28"


@pytest.fixture
def conn():
    c = memory_db()
    seed(c, today=date(2026, 12, 21))
    return c


@pytest.fixture
def data(conn):
    return {"menu": service.get_menu(conn, WEEK), "sales": service.get_sales(conn), "stock": service.get_stock(conn)}


def fc_of(data):
    return planning.forecast(data["menu"], data["sales"])


# ------------------------------------------------------------ forecast

def test_forecast_uses_the_average_of_cooked_weeks_rounded_up(data):
    fc = fc_of(data)
    duck = fc["portions"][DISH_DUCK]
    sold = [v for d in data["sales"]["dishes"] if d["dish"] == DISH_DUCK for v in d["portions_by_week"].values() if v]
    assert duck["basis"] == "history" and duck["weeks_cooked"] == len(sold)
    assert duck["portions"] == -(-sum(sold) // len(sold))          # ceil of the mean
    assert planning.math.ceil(duck["average"]) == duck["portions"]


def test_the_dish_without_history_needs_an_estimate(data):
    fc = fc_of(data)
    assert fc["needs_estimate"] == [DISH_CAKE]
    assert DISH_CAKE not in fc["portions"] and len(fc["portions"]) == 4


def test_bounds_come_from_the_averages_of_all_dishes(data):
    fc = fc_of(data)
    low, high = fc["bounds"]
    assert low == planning.math.ceil(0.5 * min(fc["averages"].values()))
    assert high == planning.math.ceil(max(fc["averages"].values()))


# ------------------------------------------------------------ estimate with the guard

def test_estimate_inside_the_bounds_is_kept(data):
    fc = fc_of(data)
    r = planning.apply_estimate(fc, DISH_CAKE, DISH_POTATO, 40, "sladké bezlepkové jídlo, podobná cena")
    assert (r["portions"], r["proposed"], r["clamped"], r["basis"]) == (40, 40, False, "estimate")
    assert r["directive_default"] == planning.math.ceil(0.7 * fc["averages"][DISH_POTATO])
    assert fc["needs_estimate"] == [] and fc["portions"][DISH_CAKE] is r


@pytest.mark.parametrize("proposed, expected_side", [(5000, "high"), (1, "low")])
def test_absurd_estimate_is_clamped_and_flagged(data, proposed, expected_side):
    fc = fc_of(data)
    low, high = fc["bounds"]
    r = planning.apply_estimate(fc, DISH_CAKE, DISH_POTATO, proposed, "test")
    assert r["clamped"] is True and r["proposed"] == proposed
    assert r["portions"] == (high if expected_side == "high" else low)


@pytest.mark.parametrize("args, message", [
    ((DISH_DUCK, DISH_POTATO, 40, "x"), "does not need an estimate"),
    ((DISH_CAKE, DISH_CAKE, 40, "x"), "has no sales history"),
    ((DISH_CAKE, "Neexistující jídlo", 40, "x"), "has no sales history"),
    ((DISH_CAKE, DISH_POTATO, -3, "x"), "positive"),
    ((DISH_CAKE, DISH_POTATO, "40", "x"), "positive"),
    ((DISH_CAKE, DISH_POTATO, 40, "  "), "reason is required"),
])
def test_bad_estimates_are_refused_with_advice(data, args, message):
    with pytest.raises(PlanError, match=message):
        planning.apply_estimate(fc_of(data), *args)


# ------------------------------------------------------------ needs

def test_needs_arithmetic_for_one_ingredient(data):
    portions = {d: 10 for d in (x["dish"] for x in data["menu"]["dishes"])}
    portions[DISH_DUCK] = 36
    needs = {n["ingredient"]: n for n in planning.compute_needs(data["menu"], portions, data["stock"])}
    duck = needs["kachní stehno"]
    assert duck["required"] == pytest.approx(36 * 0.35)                 # 12.6 kg
    assert duck["with_reserve"] == pytest.approx(36 * 0.35 * 1.1)       # 13.86 kg
    assert duck["in_stock"] == 3.0
    assert duck["to_buy"] == pytest.approx(13.86 - 3.0)                 # 10.86 kg
    assert duck["used_in"] == [DISH_DUCK]


def test_an_ingredient_used_by_three_dishes_is_summed(data):
    portions = {d["dish"]: 30 for d in data["menu"]["dishes"]}   # enough that 60 eggs in stock do not cover it
    needs = {n["ingredient"]: n for n in planning.compute_needs(data["menu"], portions, data["stock"])}
    eggs = needs["vejce"]                                         # 3 + 0.5 + 0.5 eggs per portion in three dishes
    assert eggs["required"] == pytest.approx(30 * (3 + 0.5 + 0.5))
    assert eggs["to_buy"] == pytest.approx(120 * 1.1 - 60)
    assert sorted(eggs["used_in"]) == sorted(d["dish"] for d in data["menu"]["dishes"]
                                             if any(l["ingredient"] == "vejce" for l in d["recipe"]))
    assert len(eggs["used_in"]) == 3


def test_stock_that_covers_the_need_means_nothing_to_buy(data):
    portions = {d["dish"]: 1 for d in data["menu"]["dishes"]}
    names = {n["ingredient"] for n in planning.compute_needs(data["menu"], portions, data["stock"])}
    assert "rostlinný olej" not in names        # 15 l in stock, a handful needed
    assert "vejce" not in names                  # 60 in stock


def test_missing_portions_for_a_dish_is_an_error(data):
    with pytest.raises(PlanError, match="No portions for"):
        planning.compute_needs(data["menu"], {DISH_DUCK: 30}, data["stock"])


@pytest.mark.parametrize("qty, pack, expected", [(10.86, 5, 15), (10, 5, 10), (0.001, 5, 5), (5 + 1e-12, 5, 5), (5.001, 5, 10), (7, 0.5, 7)])
def test_round_up_to_whole_packs(qty, pack, expected):
    assert planning.round_up_to_packs(qty, pack) == expected


# ------------------------------------------------------------ the model's choices become lines

@pytest.fixture
def plan(conn, data):
    fc = fc_of(data)
    planning.apply_estimate(fc, DISH_CAKE, DISH_POTATO, 40, "podobné bezlepkové jídlo")
    portions = {d: r["portions"] for d, r in fc["portions"].items()}
    needs = planning.compute_needs(data["menu"], portions, data["stock"])
    offers = {n["ingredient"]: service.search_catalog(conn, n["ingredient"]) for n in needs}
    return needs, offers


def cheapest(offers_for_ingredient):
    return offers_for_ingredient["offers"][0]["supplier"]


def all_choices(needs, offers):
    return [{"ingredient": n["ingredient"], "supplier": cheapest(offers[n["ingredient"]]), "reason": "nejlevnější"}
            for n in needs]


def test_lines_have_whole_packs_computed_by_code(plan):
    needs, offers = plan
    lines = planning.build_order_lines(needs, all_choices(needs, offers), offers)
    assert len(lines) == len(needs)
    by_name = {n["ingredient"]: n for n in needs}
    for line in lines:
        offer = next(o for o in offers[line["ingredient"]]["offers"] if o["supplier"] == line["supplier"])
        assert line["qty"] >= by_name[line["ingredient"]]["to_buy"] - 1e-6
        assert line["qty"] - by_name[line["ingredient"]]["to_buy"] < offer["pack_size"] + 1e-6   # not a pack too many
        assert round(line["qty"] / offer["pack_size"]) * offer["pack_size"] == pytest.approx(line["qty"])


def test_the_lines_pass_the_real_draft_order(conn, plan):
    """Code quantities are valid for the MCP server's own checks (packs, known suppliers)."""
    needs, offers = plan
    lines = planning.build_order_lines(needs, all_choices(needs, offers), offers)
    try:
        service.draft_order(conn, WEEK, lines)
    except service.ServiceError as e:
        # the only thing that may stop it is the minimum order, which the model must fix by choosing suppliers
        assert "Minimum order not reached" in str(e)


def test_a_missing_choice_is_reported(plan):
    needs, offers = plan
    choices = all_choices(needs, offers)[:-1]
    with pytest.raises(PlanError, match=f"No supplier chosen for: {needs[-1]['ingredient']}"):
        planning.build_order_lines(needs, choices, offers)


@pytest.mark.parametrize("mutate, message", [
    (lambda c: c[0].update(supplier="Neznámý s.r.o."), "does not sell"),
    (lambda c: c.append(dict(c[0])), "already covered"),
    (lambda c: c[0].update(ingredient="jednorožec"), "not on the shopping list"),
])
def test_bad_choices_are_refused(plan, mutate, message):
    needs, offers = plan
    choices = all_choices(needs, offers)
    mutate(choices)
    with pytest.raises(PlanError, match=message):
        planning.build_order_lines(needs, choices, offers)


def test_a_replacement_takes_the_quantity_of_the_original(conn, data):
    fc = fc_of(data)
    planning.apply_estimate(fc, DISH_CAKE, DISH_POTATO, 40, "podobné bezlepkové jídlo")
    portions = {d: r["portions"] for d, r in fc["portions"].items()}
    no_cream = [dict(s, qty=0.0) if s["ingredient"] == "smetana ke šlehání" else s for s in data["stock"]]
    needs = planning.compute_needs(data["menu"], portions, no_cream)
    offers = {n["ingredient"]: service.search_catalog(conn, n["ingredient"]) for n in needs}
    cream = next(n for n in needs if n["ingredient"] == "smetana ke šlehání")
    offers["kokosové mléko"] = service.search_catalog(conn, "kokosové mléko")
    choices = [c for c in all_choices(needs, offers) if c["ingredient"] != "smetana ke šlehání"]
    choices.append({"ingredient": "kokosové mléko", "supplier": "Velkoobchod Mléko & Sucho",
                    "replaces": "smetana ke šlehání", "reason": "došla smetana"})
    line = next(l for l in planning.build_order_lines(needs, choices, offers) if l.get("replaces"))
    assert line["ingredient"] == "kokosové mléko" and line["qty"] >= cream["to_buy"]
    assert line["qty"] % 4 == 0                      # coconut milk comes in packs of 4 l


# ------------------------------------------------------------ information for the chef

def test_lines_carry_the_real_need_and_the_fewest_packs_without_reserve(plan):
    needs, offers = plan
    lines = {l["ingredient"]: l for l in planning.build_order_lines(needs, all_choices(needs, offers), offers)}
    baguette = lines["bageta"]            # need 20.4 ks with reserve, 18 ks without; packs of 20
    assert (baguette["needed_qty"], baguette["qty"], baguette["min_qty"]) == (20.4, 40.0, 20.0)
    apples = lines["jablka"]              # stock covers the plain need: only the reserve is missing
    assert apples["min_qty"] == 0.0 and apples["qty"] == 10.0


def test_the_minimum_never_exceeds_what_is_ordered(plan):
    needs, offers = plan
    for l in planning.build_order_lines(needs, all_choices(needs, offers), offers):
        assert 0 <= l["min_qty"] <= l["qty"]
