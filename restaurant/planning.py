"""The arithmetic of the weekly order. Plain functions, NO model.

The model never multiplies. It decides what only judgment can decide, and this
file does everything that has a right answer:

    forecast()          portions per dish from the sales history
    apply_estimate()    portions for a dish WITHOUT history: the model names a similar
                        dish and proposes a number, the code checks and limits it
    compute_needs()     what to buy: portions x recipe, +10 % reserve, minus stock
    build_order_lines() the model picks a supplier per ingredient, the code computes the
                        quantity as whole packs

Inputs are the dicts the MCP tools return (get_menu, get_sales, get_stock,
search_catalog), so the same functions work on data fetched through MCP.
"""

import math

RESERVE = 0.10            # safety stock: 10 % of the computed need (docs/provoz/smernice...)
NEW_DISH_FACTOR = 0.70    # a new dish sells 70 % of a similar dish (same directive)
GUARD_LOW = 0.5           # an estimate is never below 50 % of the weakest dish's average ...
                          # ... and never above the strongest dish's average


class PlanError(Exception):
    """A mistake in the model's decisions; the message says how to fix it."""


# ---------------------------------------------------------------- forecast

def forecast(menu: dict, sales: dict) -> dict:
    """Portions for every dish on the menu that has a sales history.

    Average of the weeks the dish was cooked (a week it was not cooked does not count),
    rounded UP: a shortage of food costs more than a little surplus.
    Dishes without any history are listed in `needs_estimate`.
    """
    averages = {d["dish"]: d["average_portions_when_cooked"] for d in sales["dishes"]}
    if not averages:
        raise PlanError("There are no sales at all, nothing to forecast from.")
    portions, needs_estimate = {}, []
    for dish in (d["dish"] for d in menu["dishes"]):
        if dish in averages:
            weeks = next(d["weeks_cooked"] for d in sales["dishes"] if d["dish"] == dish)
            portions[dish] = {"dish": dish, "portions": math.ceil(averages[dish]), "basis": "history",
                              "average": averages[dish], "weeks_cooked": weeks}
        else:
            needs_estimate.append(dish)
    return {
        "portions": portions,
        "needs_estimate": needs_estimate,
        "averages": averages,   # of ALL dishes with history: the candidates for 'a similar dish'
        "bounds": [math.ceil(GUARD_LOW * min(averages.values())), math.ceil(max(averages.values()))],
    }


def apply_estimate(fc: dict, dish: str, analog: str, proposed_portions: int, reason: str) -> dict:
    """The model's estimate for a dish without history, checked and limited by code."""
    if dish not in fc["needs_estimate"]:
        raise PlanError(f"{dish!r} does not need an estimate. Dishes that do: {', '.join(fc['needs_estimate']) or 'none'}")
    if analog not in fc["averages"]:
        raise PlanError(f"The similar dish {analog!r} has no sales history. Choose one of: "
                        f"{', '.join(sorted(fc['averages']))}")
    if isinstance(proposed_portions, bool) or not isinstance(proposed_portions, (int, float)) or proposed_portions <= 0:
        raise PlanError(f"proposed_portions must be a positive number, got {proposed_portions!r}")
    if not (reason or "").strip():
        raise PlanError("reason is required: the chef checks every estimate")
    low, high = fc["bounds"]
    portions = min(max(round(proposed_portions), low), high)
    record = {
        "dish": dish, "portions": portions, "basis": "estimate", "analog": analog,
        "proposed": round(proposed_portions), "clamped": portions != round(proposed_portions),
        "directive_default": math.ceil(NEW_DISH_FACTOR * fc["averages"][analog]),
        "reason": reason.strip(),
    }
    fc["portions"][dish] = record
    fc["needs_estimate"].remove(dish)
    return record


def fallback_estimate(fc: dict, dish: str, reason: str) -> dict:
    """No valid estimate from the model: 70 % of the average dish, inside the same bounds. Flagged for the chef."""
    mean = sum(fc["averages"].values()) / len(fc["averages"])
    low, high = fc["bounds"]
    record = {"dish": dish, "portions": min(max(math.ceil(NEW_DISH_FACTOR * mean), low), high),
              "basis": "fallback", "analog": None, "clamped": False, "reason": reason}
    fc["portions"][dish] = record
    fc["needs_estimate"].remove(dish)
    return record


# ---------------------------------------------------------------- needs

def compute_needs(menu: dict, portions: dict[str, int], stock: list[dict]) -> list[dict]:
    """What has to be bought: portions x recipe, plus the reserve, minus what is in stock.

    `portions` maps dish -> number of portions. Only ingredients with something to buy are returned.
    """
    missing = [d["dish"] for d in menu["dishes"] if d["dish"] not in portions]
    if missing:
        raise PlanError(f"No portions for: {', '.join(missing)}")
    have = {s["ingredient"]: s["qty"] for s in stock}
    required: dict[str, dict] = {}
    for d in menu["dishes"]:
        for line in d["recipe"]:
            r = required.setdefault(line["ingredient"], {"unit": line["unit"], "qty": 0.0, "used_in": []})
            r["qty"] += portions[d["dish"]] * line["qty_per_portion"]
            r["used_in"].append(d["dish"])
    needs = []
    for name, r in sorted(required.items()):
        with_reserve = r["qty"] * (1 + RESERVE)
        to_buy = max(0.0, with_reserve - have.get(name, 0.0))
        if to_buy > 1e-9:
            needs.append({"ingredient": name, "unit": r["unit"], "required": round(r["qty"], 3),
                          "with_reserve": round(with_reserve, 3), "in_stock": have.get(name, 0.0),
                          "without_reserve": round(max(0.0, r["qty"] - have.get(name, 0.0)), 3),
                          "to_buy": round(to_buy, 3), "used_in": r["used_in"]})
    return needs


def round_up_to_packs(quantity: float, pack_size: float) -> float:
    return round(math.ceil(quantity / pack_size - 1e-9) * pack_size, 6)


# ---------------------------------------------------------------- order lines

def build_order_lines(needs: list[dict], choices: list[dict], offers: dict[str, dict]) -> list[dict]:
    """Turn the model's supplier choices into order lines with quantities.

    choices: [{ingredient, supplier, reason, replaces?}]   (no quantities: the model does not count)
    offers:  ingredient name -> the result of search_catalog for it
    `ingredient` is what is BOUGHT. If it replaces another ingredient, `replaces` names the one
    from the recipe, and the quantity is that ingredient's to_buy (same unit).
    """
    to_buy = {n["ingredient"]: n for n in needs}
    seen, lines, covered = set(), [], set()
    for i, c in enumerate(choices, 1):
        where = f"choice {i}"
        original_name = c.get("replaces") or c.get("ingredient")
        need = to_buy.get(original_name)
        if need is None:
            raise PlanError(f"{where}: {original_name!r} is not on the shopping list. "
                            f"On the list: {', '.join(sorted(to_buy))}")
        if original_name in covered:
            raise PlanError(f"{where}: {original_name} is already covered by an earlier choice")
        offer_info = offers.get(c["ingredient"])
        if offer_info is None:
            raise PlanError(f"{where}: no catalog information for {c['ingredient']!r}")
        offer = next((o for o in offer_info["offers"] if o["supplier"] == c.get("supplier")), None)
        if offer is None:
            sellers = [o["supplier"] for o in offer_info["offers"]]
            raise PlanError(f"{where}: {c.get('supplier')!r} does not sell {c['ingredient']}. Sellers: {', '.join(sellers)}")
        if c.get("replaces") and offer_info["unit"] != need["unit"]:
            raise PlanError(f"{where}: {c['ingredient']} is counted in {offer_info['unit']}, "
                            f"{original_name} in {need['unit']}: not interchangeable 1:1")
        key = (c["supplier"], c["ingredient"])
        if key in seen:
            raise PlanError(f"{where}: {c['ingredient']} from {c['supplier']} is chosen twice")
        seen.add(key)
        covered.add(original_name)
        without_reserve = need["without_reserve"]
        lines.append({"supplier": c["supplier"], "ingredient": c["ingredient"],
                      "qty": round_up_to_packs(need["to_buy"], offer["pack_size"]),
                      "reason": c["reason"],
                      # for the chef: what is really needed, and the fewest packs that cover it with no reserve
                      "needed_qty": need["to_buy"],
                      "min_qty": round_up_to_packs(without_reserve, offer["pack_size"]) if without_reserve > 1e-9 else 0.0,
                      **({"replaces": c["replaces"]} if c.get("replaces") else {})})
    uncovered = sorted(set(to_buy) - covered)
    if uncovered:
        raise PlanError("No supplier chosen for: " + ", ".join(uncovered))
    return lines
