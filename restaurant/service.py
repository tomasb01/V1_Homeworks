"""The business logic behind the MCP tools. Plain functions, no MCP in here.

Every function takes an open connection (SQLite or PostgreSQL, see db.py) first. Anything the model gets
wrong (a misspelled ingredient, a quantity that is not a whole number of
packs, a second order for the same week) raises ServiceError with a message
that tells the model what to do next. The MCP layer turns that into a tool
error the model can read and react to.

Who may do what:
    the agent   : read data, create a DRAFT order, ask to send an APPROVED one
    the chef    : approve_order / reject_order  (NOT exposed as MCP tools)
"""

import difflib
from datetime import date, datetime

from restaurant.allergens import parse_allergens
from restaurant.db import INTEGRITY_ERRORS


class ServiceError(Exception):
    """A problem the caller (the model) can understand and fix."""


# ---------------------------------------------------------------- helpers

def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _check_week(week_start: str) -> str:
    try:
        d = date.fromisoformat(week_start)
    except (TypeError, ValueError):
        raise ServiceError(f"week_start must be a date like 2026-12-28, got {week_start!r}") from None
    if d.weekday() != 0:
        raise ServiceError(f"week_start must be a Monday, but {week_start} is a {d.strftime('%A')}")
    return d.isoformat()


def _find(conn, table: str, name: str, what: str):
    """Find a row by name: exact (case-insensitive), else a unique partial match."""
    names = [r["name"] for r in conn.execute(f"SELECT name FROM {table}")]
    wanted = (name or "").strip().lower()
    exact = [n for n in names if n.lower() == wanted]
    partial = [n for n in names if wanted and wanted in n.lower()]
    hits = exact or partial
    if len(hits) == 1:
        return conn.execute(f"SELECT * FROM {table} WHERE name = ?", (hits[0],)).fetchone()
    if len(hits) > 1:
        raise ServiceError(f"{what} {name!r} is ambiguous, it could be: {', '.join(sorted(hits))}")
    close = difflib.get_close_matches(wanted, [n.lower() for n in names], n=3, cutoff=0.5)
    hint = f" Did you mean: {', '.join(close)}?" if close else ""
    raise ServiceError(f"Unknown {what} {name!r}.{hint}")


def is_allowed_substitute(original_allergens: str, substitute_allergens: str) -> bool:
    """The allergen rule: a replacement must not ADD an allergen."""
    return parse_allergens(substitute_allergens) <= parse_allergens(original_allergens)


# ---------------------------------------------------------------- reads

def get_stock(conn, ingredients: list[str] | None = None) -> list[dict]:
    """Current stock. All ingredients, or only the named ones."""
    if ingredients:
        found = [_find(conn, "ingredients", n, "ingredient") for n in ingredients]
        ids = [r["id"] for r in found]
    else:
        ids = [r["id"] for r in conn.execute("SELECT id FROM ingredients")]
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT i.name AS ingredient, s.qty, i.unit, s.updated_at FROM ingredients i "
        f"JOIN stock s ON s.ingredient_id = i.id WHERE i.id IN ({marks}) ORDER BY i.name", ids)
    return [dict(r) for r in rows]


def get_menu(conn, week_start: str) -> dict:
    """The dishes of one week with their recipes (quantity per portion)."""
    week = _check_week(week_start)
    dishes = conn.execute(
        "SELECT d.id, d.name FROM menu m JOIN dishes d ON d.id = m.dish_id WHERE m.week_start = ? ORDER BY d.name",
        (week,)).fetchall()
    if not dishes:
        raise ServiceError(f"There is no menu for the week starting {week}.")
    result = []
    for d in dishes:
        lines = conn.execute(
            "SELECT i.name AS ingredient, r.qty_per_portion, i.unit FROM recipe_lines r "
            "JOIN ingredients i ON i.id = r.ingredient_id WHERE r.dish_id = ? ORDER BY i.name", (d["id"],))
        result.append({"dish": d["name"], "recipe": [dict(r) for r in lines]})
    return {"week_start": week, "dishes": result}


def get_sales(conn, weeks: int = 4) -> dict:
    """Portions sold per dish in the last `weeks` weeks that have sales.

    A week in which a dish was not cooked is None, not 0, and is left out of
    the average. A dish with no sales at all is listed in `never_sold`.
    """
    if not 1 <= weeks <= 12:
        raise ServiceError("weeks must be between 1 and 12")
    week_list = sorted(r["week_start"] for r in conn.execute(
        "SELECT DISTINCT week_start FROM sales ORDER BY week_start DESC LIMIT ?", (weeks,)))
    rows = conn.execute(
        f"SELECT s.week_start, d.name AS dish, s.portions FROM sales s JOIN dishes d ON d.id = s.dish_id "
        f"WHERE s.week_start IN ({','.join('?' * len(week_list))})", week_list).fetchall() if week_list else []
    by_dish: dict[str, dict[str, int]] = {}
    for r in rows:
        by_dish.setdefault(r["dish"], {})[r["week_start"]] = r["portions"]
    dishes = []
    for dish in sorted(by_dish):
        sold = by_dish[dish]
        dishes.append({
            "dish": dish,
            "portions_by_week": {w: sold.get(w) for w in week_list},
            "weeks_cooked": len(sold),
            "average_portions_when_cooked": round(sum(sold.values()) / len(sold), 1),
        })
    never = [r["name"] for r in conn.execute(
        "SELECT name FROM dishes WHERE id NOT IN (SELECT dish_id FROM sales) ORDER BY name")]
    return {"weeks": week_list, "dishes": dishes, "never_sold": never}


def search_catalog(conn, ingredient: str) -> dict:
    """Who sells an ingredient, at what price, and which replacements exist."""
    ing = _find(conn, "ingredients", ingredient, "ingredient")
    offers = conn.execute(
        "SELECT s.name AS supplier, c.product_name AS product, c.pack_size, c.unit_price_czk, "
        "s.min_order_czk, s.delivery_days, s.lead_days FROM catalog c "
        "JOIN suppliers s ON s.id = c.supplier_id WHERE c.ingredient_id = ? ORDER BY c.unit_price_czk",
        (ing["id"],)).fetchall()
    subs = conn.execute(
        "SELECT s.name, s.allergens FROM ingredient_substitutes x JOIN ingredients s ON s.id = x.substitute_id "
        "WHERE x.ingredient_id = ? ORDER BY s.name", (ing["id"],)).fetchall()
    substitutes = []
    for s in subs:
        ok = is_allowed_substitute(ing["allergens"], s["allergens"])
        added = sorted(parse_allergens(s["allergens"]) - parse_allergens(ing["allergens"]))
        substitutes.append({"ingredient": s["name"], "allowed": ok,
                            "reason": "adds no new allergen" if ok else f"would add allergen: {', '.join(added)}"})
    return {
        "ingredient": ing["name"], "unit": ing["unit"],
        "allergens": sorted(parse_allergens(ing["allergens"])),
        "offers": [dict(o) for o in offers],
        "substitutes": substitutes,
    }


def format_number(x: float) -> str:
    """12.0 -> '12', 20.4 -> '20,4' (Czech decimal comma, for the chef)."""
    return f"{x:.3f}".rstrip("0").rstrip(".").replace(".", ",")


def _chef_note(l) -> str | None:
    """A sentence for the chef when the order is bigger than the need. None if nothing to decide."""
    if l["min_qty"] is None or l["needed_qty"] is None or l["qty"] <= l["min_qty"] + 1e-9:
        return None
    unit, packs = l["unit"], round(l["qty"] / l["pack_size"])
    if l["min_qty"] <= 1e-9:
        return (f"{l['ingredient']}: bez rezervy 10 % by nákup nebyl potřeba. Do návrhu se dostal jen kvůli rezervě "
                f"(chybí {format_number(l['needed_qty'])} {unit}), objednáno {format_number(l['qty'])} {unit} ({packs}× {format_number(l['pack_size'])}). "
                f"Můžete řádek vynechat.")
    fewer = round(l["min_qty"] / l["pack_size"])
    return (f"{l['ingredient']}: potřeba {format_number(l['needed_qty'])} {unit} s rezervou, objednáno {format_number(l['qty'])} {unit} "
            f"({packs}× {format_number(l['pack_size'])}). Bez rezervy stačí {format_number(l['min_qty'])} {unit} ({fewer}×), "
            f"ušetříte {format_number(l['qty'] - l['min_qty'])} {unit}. Dodavatel prodává jen celá balení.")


def _batch_view(conn, batch) -> dict:
    lines = conn.execute(
        "SELECT l.id AS line_id, s.name AS supplier, i.name AS ingredient, i.unit, l.qty, l.unit_price_czk, l.reason, "
        "l.needed_qty, l.min_qty, c.pack_size, s.min_order_czk FROM order_lines l "
        "JOIN suppliers s ON s.id = l.supplier_id JOIN ingredients i ON i.id = l.ingredient_id "
        "JOIN catalog c ON c.supplier_id = l.supplier_id AND c.ingredient_id = l.ingredient_id "
        "WHERE l.batch_id = ? ORDER BY s.name, i.name", (batch["id"],)).fetchall()
    totals: dict[str, dict] = {}
    for l in lines:
        t = totals.setdefault(l["supplier"], {"total_czk": 0.0, "min_order_czk": l["min_order_czk"]})
        t["total_czk"] = round(t["total_czk"] + l["qty"] * l["unit_price_czk"], 2)
    for t in totals.values():
        t["meets_minimum"] = t["total_czk"] >= t["min_order_czk"]
    return {
        "batch_id": batch["id"], "week_start": batch["week_start"], "status": batch["status"],
        "created_at": batch["created_at"], "approved_at": batch["approved_at"], "sent_at": batch["sent_at"],
        "lines": [{**{k: l[k] for k in ("line_id", "supplier", "ingredient", "unit", "qty", "unit_price_czk", "reason")},
                   "needed_qty": l["needed_qty"], "min_qty": l["min_qty"], "pack_size": l["pack_size"],
                   "surplus": None if l["needed_qty"] is None else round(l["qty"] - l["needed_qty"], 3)}
                  for l in lines],
        "supplier_totals": totals,
        "chef_notes": [n for n in map(_chef_note, lines) if n],
    }


def _check_replacement(conn, where: str, original, ing) -> None:
    """The allergen rule. `ing` is bought instead of `original`."""
    listed = conn.execute("SELECT 1 FROM ingredient_substitutes WHERE ingredient_id = ? AND substitute_id = ?",
                          (original["id"], ing["id"])).fetchone()
    if not listed:
        raise ServiceError(f"{where}: {ing['name']} is not a listed replacement for {original['name']}. "
                           "Use search_catalog to see the allowed replacements.")
    if not is_allowed_substitute(original["allergens"], ing["allergens"]):
        added = sorted(parse_allergens(ing["allergens"]) - parse_allergens(original["allergens"]))
        raise ServiceError(f"{where}: {ing['name']} cannot replace {original['name']}: it would add the "
                           f"allergen {', '.join(added)} to the dish. Choose another replacement or order the original.")


def get_week_order(conn, week_start: str) -> dict:
    """The active order (draft, approved or sent) of a week, or batch=None."""
    week = _check_week(week_start)
    batch = conn.execute(
        "SELECT * FROM order_batches WHERE week_start = ? AND status IN ('draft','approved','sent')", (week,)
    ).fetchone()
    return {"week_start": week, "batch": _batch_view(conn, batch) if batch else None}


# ---------------------------------------------------------------- writes by the agent

def draft_order(conn, week_start: str, lines: list[dict]) -> dict:
    """Validate and save a DRAFT order for a week. Nothing is sent to anyone.

    Each line: {supplier, ingredient, qty, reason, replaces?}. qty is in the
    ingredient's unit and must be a whole number of the supplier's packs.

    Hard rules, checked here in code and not left to the model:
      * one order per week                (unique index in the database)
      * no new allergen in a replacement  (`replaces` must be a listed substitute that adds no allergen)
      * the supplier's minimum order is reached for every supplier in the order
    """
    week = _check_week(week_start)
    if not lines:
        raise ServiceError("lines is empty: an order needs at least one line")

    resolved, seen, totals = [], set(), {}
    for n, line in enumerate(lines, 1):
        where = f"line {n}"
        try:
            supplier = _find(conn, "suppliers", line.get("supplier"), "supplier")
            ing = _find(conn, "ingredients", line.get("ingredient"), "ingredient")
        except ServiceError as e:
            raise ServiceError(f"{where}: {e}") from None
        qty, reason = line.get("qty"), (line.get("reason") or "").strip()
        if isinstance(qty, bool) or not isinstance(qty, (int, float)) or qty <= 0:
            raise ServiceError(f"{where}: qty must be a positive number, got {qty!r}")
        if not reason:
            raise ServiceError(f"{where}: reason is required (the chef reads it when approving)")
        if line.get("replaces"):
            try:
                original = _find(conn, "ingredients", line["replaces"], "ingredient")
            except ServiceError as e:
                raise ServiceError(f"{where}: replaces: {e}") from None
            _check_replacement(conn, where, original, ing)
        offer = conn.execute("SELECT * FROM catalog WHERE supplier_id = ? AND ingredient_id = ?",
                             (supplier["id"], ing["id"])).fetchone()
        if offer is None:
            sellers = [r["name"] for r in conn.execute(
                "SELECT s.name FROM catalog c JOIN suppliers s ON s.id = c.supplier_id WHERE c.ingredient_id = ?",
                (ing["id"],))]
            raise ServiceError(f"{where}: {supplier['name']} does not sell {ing['name']}. "
                               f"It is sold by: {', '.join(sellers) or 'nobody'}")
        packs = qty / offer["pack_size"]
        if abs(packs - round(packs)) > 1e-6:
            raise ServiceError(
                f"{where}: {qty} {ing['unit']} of {ing['name']} is not a whole number of packs. "
                f"{supplier['name']} sells it in packs of {offer['pack_size']} {ing['unit']}; "
                f"nearest valid: {max(1, round(packs)) * offer['pack_size']} {ing['unit']}")
        key = (supplier["id"], ing["id"])
        if key in seen:
            raise ServiceError(f"{where}: {ing['name']} from {supplier['name']} is listed twice, merge the lines")
        seen.add(key)
        for field in ("needed_qty", "min_qty"):
            value = line.get(field)
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0):
                raise ServiceError(f"{where}: {field} must be a number >= 0, got {value!r}")
        resolved.append((supplier["id"], ing["id"], float(qty), offer["unit_price_czk"], reason,
                         line.get("needed_qty"), line.get("min_qty")))
        totals.setdefault(supplier["id"], [supplier["name"], supplier["min_order_czk"], 0.0])
        totals[supplier["id"]][2] += float(qty) * offer["unit_price_czk"]

    short = [f"{name}: {round(total, 2)} CZK, minimum {minimum} CZK"
             for name, minimum, total in totals.values() if total < minimum]
    if short:
        raise ServiceError(
            "Minimum order not reached (the supplier would not accept it) - " + "; ".join(short) +
            ". Add items from that supplier or buy those items from another supplier, then draft the whole order again.")

    try:
        with conn:
            cur = conn.execute("INSERT INTO order_batches (week_start, status, created_at) VALUES (?, 'draft', ?)",
                               (week, _now()))
            batch_id = cur.lastrowid
            conn.executemany(
                "INSERT INTO order_lines (batch_id, supplier_id, ingredient_id, qty, unit_price_czk, reason, "
                "needed_qty, min_qty) VALUES (?,?,?,?,?,?,?,?)", [(batch_id, *r) for r in resolved])
    except INTEGRITY_ERRORS:
        existing = get_week_order(conn, week)["batch"]
        raise ServiceError(
            f"The week starting {week} already has an order (batch {existing['batch_id']}, status "
            f"{existing['status']}). Only one order per week is allowed; do not create another.") from None
    return _batch_view(conn, conn.execute("SELECT * FROM order_batches WHERE id = ?", (batch_id,)).fetchone())


def send_order(conn, batch_id: int) -> dict:
    """Send an APPROVED order to the suppliers (simulated: no real e-mail).

    A draft is refused: only the chef can approve, and the agent cannot.
    """
    batch = conn.execute("SELECT * FROM order_batches WHERE id = ?", (batch_id,)).fetchone()
    if batch is None:
        raise ServiceError(f"There is no order with id {batch_id}.")
    status = batch["status"]
    if status == "draft":
        raise ServiceError(f"Order {batch_id} is still a draft. It can only be sent after the chef approves it. "
                           "Wait for the approval, do not try again now.")
    if status == "sent":
        raise ServiceError(f"Order {batch_id} was already sent at {batch['sent_at']}. It is never sent twice.")
    if status == "rejected":
        raise ServiceError(f"Order {batch_id} was rejected by the chef and cannot be sent.")
    with conn:
        updated = conn.execute("UPDATE order_batches SET status = 'sent', sent_at = ? "
                               "WHERE id = ? AND status = 'approved'", (_now(), batch_id))
    if updated.rowcount != 1:  # someone else sent it between our read and write
        raise ServiceError(f"Order {batch_id} changed meanwhile and was not sent.")
    view = _batch_view(conn, conn.execute("SELECT * FROM order_batches WHERE id = ?", (batch_id,)).fetchone())
    view["message"] = f"Order sent to {', '.join(view['supplier_totals'])} (simulated)."
    return view


# ---------------------------------------------------------------- the chef (not MCP tools)

def approve_order(conn, batch_id: int) -> dict:
    """The chef approves a draft. Refused while a supplier's minimum order is not reached
    (the chef may have lowered a quantity): the supplier would not accept the order."""
    batch = conn.execute("SELECT * FROM order_batches WHERE id = ?", (batch_id,)).fetchone()
    if batch is not None and batch["status"] == "draft":
        short = [f"{n}: {t['total_czk']} CZK, minimum {t['min_order_czk']} CZK"
                 for n, t in _batch_view(conn, batch)["supplier_totals"].items() if not t["meets_minimum"]]
        if short:
            raise ServiceError("Cannot approve, minimum order not reached - " + "; ".join(short) +
                               ". Raise a quantity or remove all lines of that supplier.")
    return _decide(conn, batch_id, "approved")


def adjust_line(conn, line_id: int, qty: float) -> dict:
    """The chef changes how much to order on one line of a DRAFT (0 removes the line).

    Suppliers sell whole packs only, so qty must be a whole number of packs.
    """
    row = conn.execute(
        "SELECT l.*, b.status, c.pack_size FROM order_lines l JOIN order_batches b ON b.id = l.batch_id "
        "JOIN catalog c ON c.supplier_id = l.supplier_id AND c.ingredient_id = l.ingredient_id WHERE l.id = ?",
        (line_id,)).fetchone()
    if row is None:
        raise ServiceError(f"There is no order line with id {line_id}.")
    if row["status"] != "draft":
        raise ServiceError(f"Only a draft can be changed; this order is {row['status']}.")
    if isinstance(qty, bool) or not isinstance(qty, (int, float)) or qty < 0:
        raise ServiceError(f"qty must be a number >= 0, got {qty!r}")
    packs = qty / row["pack_size"]
    if abs(packs - round(packs)) > 1e-6:
        raise ServiceError(f"{qty} is not a whole number of packs of {row['pack_size']}.")
    with conn:
        if qty == 0:
            remaining = conn.execute("SELECT COUNT(*) FROM order_lines WHERE batch_id = ?", (row["batch_id"],)).fetchone()[0]
            if remaining == 1:
                raise ServiceError("This is the last line. To cancel the whole order, reject it.")
            conn.execute("DELETE FROM order_lines WHERE id = ?", (line_id,))
        else:
            conn.execute("UPDATE order_lines SET qty = ? WHERE id = ?", (float(qty), line_id))
    return _batch_view(conn, conn.execute("SELECT * FROM order_batches WHERE id = ?", (row["batch_id"],)).fetchone())


def reject_order(conn, batch_id: int) -> dict:
    return _decide(conn, batch_id, "rejected")


def _decide(conn, batch_id: int, new_status: str) -> dict:
    batch = conn.execute("SELECT * FROM order_batches WHERE id = ?", (batch_id,)).fetchone()
    if batch is None:
        raise ServiceError(f"There is no order with id {batch_id}.")
    if batch["status"] != "draft":
        raise ServiceError(f"Only a draft can be {new_status}; order {batch_id} is {batch['status']}.")
    with conn:
        conn.execute("UPDATE order_batches SET status = ?, approved_at = ? WHERE id = ?",
                     (new_status, _now() if new_status == "approved" else None, batch_id))
    return _batch_view(conn, conn.execute("SELECT * FROM order_batches WHERE id = ?", (batch_id,)).fetchone())
