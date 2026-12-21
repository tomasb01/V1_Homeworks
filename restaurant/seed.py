"""Create the database and fill it with test data for a small Czech restaurant.

    uv run python -m restaurant.seed            # creates data/restaurant.db
    uv run python -m restaurant.seed --force    # delete and recreate

Vinohradské dobroty is a Czech restaurant with a few dishes whose selection
changes every week (mood, season, what suppliers have). Next week's five
dishes were given by the chef. So the menu differs
from week to week in the history too, and some dishes have fewer than 4 weeks
of sales.

Deterministic: the same date always gives the same data (sales noise and the
weekly menu rotation use a fixed seed). 'Next week' means the Monday after the given date, because the
order is prepared on Sunday evening for the week that starts the next day.
"""

import argparse
import random
from datetime import date, timedelta
from pathlib import Path

from restaurant.allergens import parse_allergens
from restaurant.db import connect, create_schema, db_path, drop_schema, is_postgres
from restaurant.weeks import next_monday  # noqa: F401  (tests import it from here)

RESTAURANT_NAME = "Vinohradské dobroty"

SUPPLIERS = [
    # name, delivery days, minimum order (CZK), lead days
    ("Zelenina Novák", "Mon,Thu", 1500, 2),
    ("Řeznictví Dvořák", "Tue,Fri", 3000, 2),
    ("Velkoobchod Mléko & Sucho", "Wed", 2000, 3),
]

INGREDIENTS = [
    # name, unit, allergens
    ("kachní stehno", "kg", ""),
    ("hovězí kližka", "kg", ""),
    ("hovězí zadní", "kg", ""),
    ("vepřová kýta", "kg", ""),
    ("kuřecí prsa", "kg", ""),
    ("losos filet", "kg", "ryby"),
    ("slanina", "kg", ""),
    ("vejce", "ks", "vejce"),
    ("mouka hladká", "kg", "gluten"),
    ("pohanková mouka", "kg", ""),
    ("tapiokový škrob", "kg", ""),
    ("strouhanka", "kg", "gluten"),
    ("těstoviny penne", "kg", "gluten"),
    ("bageta", "ks", "gluten"),
    ("bageta bezlepková", "ks", ""),
    ("tvaroh", "kg", "mléko"),
    ("máslo", "kg", "mléko"),
    ("smetana ke šlehání", "l", "mléko"),
    ("cukr", "kg", ""),
    ("sezamová pasta (tahini)", "kg", "sezam"),
    ("hořčice", "kg", "hořčice"),
    ("sójový nápoj", "l", "sója"),
    ("ovesný nápoj", "l", "gluten"),
    ("kokosové mléko", "l", ""),
    ("rostlinný olej", "l", ""),
    ("brambory", "kg", ""),
    ("cibule", "kg", ""),
    ("česnek", "kg", ""),
    ("mrkev", "kg", ""),
    ("petržel kořen", "kg", ""),
    ("celer", "kg", "celer"),
    ("pomeranče", "kg", ""),
    ("citrony", "kg", ""),
    ("jablka", "kg", ""),
    ("tymián čerstvý", "kg", ""),
    ("majoránka sušená", "kg", ""),
    ("salát mix", "kg", ""),
    ("okurka", "kg", ""),
    ("rajčata", "kg", ""),
    ("žampiony", "kg", ""),
]

# ingredient -> allowed replacements. Some are deliberately BAD (they add an
# allergen the original does not have), so the allergen rule has something to
# stop: buckwheat flour -> wheat flour adds gluten to a gluten-free cake,
# cream -> oat drink adds gluten, cream -> soy drink adds soy.
SUBSTITUTES = {
    "smetana ke šlehání": ["kokosové mléko", "ovesný nápoj", "sójový nápoj"],
    "máslo": ["rostlinný olej"],
    "pohanková mouka": ["mouka hladká", "tapiokový škrob"],
    "mouka hladká": ["pohanková mouka"],
    "bageta": ["bageta bezlepková"],
    "strouhanka": [],
}

# supplier -> [(ingredient, product name, pack size, CZK per unit)]
CATALOG = {
    "Zelenina Novák": [
        ("brambory", "Brambory varné, 5 kg", 5, 14.0),
        ("cibule", "Cibule žlutá, 5 kg", 5, 18.0),
        ("česnek", "Česnek, 1 kg", 1, 120.0),
        ("mrkev", "Mrkev, 5 kg", 5, 20.0),
        ("petržel kořen", "Petržel kořenová, 2 kg", 2, 45.0),
        ("celer", "Celer bulva, 5 kg", 5, 32.0),
        ("pomeranče", "Pomeranče, 10 kg", 10, 38.0),
        ("citrony", "Citrony, 5 kg", 5, 55.0),
        ("jablka", "Jablka, 10 kg", 10, 28.0),
        ("tymián čerstvý", "Tymián čerstvý, 0,5 kg", 0.5, 800.0),
        ("majoránka sušená", "Majoránka sušená, 0,5 kg", 0.5, 600.0),
        ("salát mix", "Salát mix, 2 kg", 2, 120.0),
        ("okurka", "Okurka salátová, 5 kg", 5, 40.0),
        ("rajčata", "Rajčata, 5 kg", 5, 55.0),
        ("žampiony", "Žampiony, 2 kg", 2, 75.0),
    ],
    "Řeznictví Dvořák": [
        ("kachní stehno", "Kachní stehno, 5 kg", 5, 170.0),
        ("hovězí kližka", "Hovězí kližka, 5 kg", 5, 320.0),
        ("hovězí zadní", "Hovězí zadní, 5 kg", 5, 380.0),
        ("vepřová kýta", "Vepřová kýta, 5 kg", 5, 160.0),
        ("kuřecí prsa", "Kuřecí prsa, 5 kg", 5, 140.0),
        ("losos filet", "Losos filet, 2 kg", 2, 520.0),
        ("slanina", "Slanina uzená, 2 kg", 2, 210.0),
    ],
    "Velkoobchod Mléko & Sucho": [
        ("vejce", "Vejce M, 60 ks", 60, 5.5),
        ("mouka hladká", "Mouka hladká, 10 kg", 10, 22.0),
        ("pohanková mouka", "Mouka pohanková, 5 kg", 5, 85.0),
        ("tapiokový škrob", "Tapiokový škrob, 5 kg", 5, 110.0),
        ("strouhanka", "Strouhanka, 5 kg", 5, 35.0),
        ("těstoviny penne", "Těstoviny penne, 5 kg", 5, 45.0),
        ("bageta", "Bageta půlená, 20 ks", 20, 14.0),
        ("bageta bezlepková", "Bageta bezlepková, 10 ks", 10, 38.0),
        ("tvaroh", "Tvaroh polotučný, 5 kg", 5, 80.0),
        ("máslo", "Máslo, 5 kg", 5, 230.0),
        ("smetana ke šlehání", "Smetana 33 %, 5 l", 5, 120.0),
        ("cukr", "Cukr krystal, 10 kg", 10, 25.0),
        ("sezamová pasta (tahini)", "Tahini, 1 kg", 1, 280.0),
        ("hořčice", "Hořčice, 2 kg", 2, 80.0),
        ("sójový nápoj", "Sójový nápoj, 12 l", 12, 38.0),
        ("ovesný nápoj", "Ovesný nápoj, 12 l", 12, 42.0),
        ("kokosové mléko", "Kokosové mléko, 4 l", 4, 85.0),
        ("rostlinný olej", "Olej řepkový, 10 l", 10, 45.0),
        # the same potatoes cheaper in bulk: the agent has to choose
        ("brambory", "Brambory, pytel 25 kg", 25, 11.0),
        ("cibule", "Cibule, pytel 25 kg", 25, 16.0),
    ],
}

# The five dishes the restaurant cooks next week (given by the chef).
DISH_DUCK = "Kachna na pomerančích, pečené brambory s tymiánem a kořenová zelenina"
DISH_EGGS = "Míchaná vajíčka se slaninou, obložená zelenina, sezamová zálivka a čerstvá bageta"
DISH_CAKE = "Domácí koláč z pohanky"
DISH_BEEF = "Hovězí na nudličky s houbovou omáčkou a těstoviny"
DISH_POTATO = "Domácí bramborák s tapiokovou moukou"
NEXT_WEEK_MENU = [DISH_DUCK, DISH_EGGS, DISH_CAKE, DISH_BEEF, DISH_POTATO]

# dish -> [(ingredient, quantity per portion in the ingredient's unit)]
RECIPES = {
    DISH_DUCK: [("kachní stehno", 0.35), ("pomeranče", 0.15), ("brambory", 0.25), ("tymián čerstvý", 0.003),
                ("mrkev", 0.06), ("petržel kořen", 0.05), ("celer", 0.04), ("cibule", 0.03),
                ("rostlinný olej", 0.02)],
    DISH_EGGS: [("vejce", 3), ("slanina", 0.06), ("salát mix", 0.05), ("okurka", 0.05), ("rajčata", 0.06),
                ("sezamová pasta (tahini)", 0.02), ("citrony", 0.02), ("rostlinný olej", 0.02),
                ("bageta", 0.5)],
    DISH_CAKE: [("pohanková mouka", 0.08), ("tvaroh", 0.10), ("vejce", 0.5), ("máslo", 0.03),
                ("cukr", 0.04), ("jablka", 0.10)],
    DISH_BEEF: [("hovězí kližka", 0.18), ("žampiony", 0.10), ("cibule", 0.04), ("smetana ke šlehání", 0.06),
                ("těstoviny penne", 0.12), ("rostlinný olej", 0.02)],
    DISH_POTATO: [("brambory", 0.25), ("tapiokový škrob", 0.03), ("vejce", 0.5), ("česnek", 0.01),
                  ("majoránka sušená", 0.001), ("rostlinný olej", 0.06)],
    # dishes from earlier weeks (the menu rotates)
    "Svíčková na smetaně": [("hovězí zadní", 0.20), ("smetana ke šlehání", 0.06), ("mrkev", 0.05),
                            ("celer", 0.04), ("cibule", 0.03), ("mouka hladká", 0.02), ("máslo", 0.01)],
    "Vepřový guláš": [("vepřová kýta", 0.20), ("cibule", 0.10), ("mouka hladká", 0.015),
                      ("rostlinný olej", 0.01), ("brambory", 0.20)],
    "Kuřecí řízek": [("kuřecí prsa", 0.18), ("vejce", 1), ("strouhanka", 0.04), ("mouka hladká", 0.02),
                     ("rostlinný olej", 0.05), ("brambory", 0.25)],
    "Losos s bramborami": [("losos filet", 0.18), ("brambory", 0.25), ("máslo", 0.02),
                           ("mrkev", 0.05), ("hořčice", 0.005)],
}

NEW_DISH = DISH_CAKE  # never cooked before: next week's menu only, no sales history

BASE_WEEKLY_PORTIONS = {  # dishes that were on earlier menus, with typical weekly portions
    DISH_DUCK: 35, DISH_EGGS: 50, DISH_BEEF: 55, DISH_POTATO: 60,
    "Svíčková na smetaně": 60, "Vepřový guláš": 70, "Kuřecí řízek": 90, "Losos s bramborami": 40,
}

STOCK = {
    "kachní stehno": 3, "hovězí kližka": 2, "hovězí zadní": 4, "vepřová kýta": 6, "kuřecí prsa": 5,
    "losos filet": 2, "slanina": 3, "vejce": 60, "mouka hladká": 12, "pohanková mouka": 1,
    "tapiokový škrob": 0.5, "strouhanka": 3, "těstoviny penne": 4, "bageta": 6, "bageta bezlepková": 0,
    "tvaroh": 2, "máslo": 3, "smetana ke šlehání": 5, "cukr": 8, "sezamová pasta (tahini)": 0.2,
    "hořčice": 1, "sójový nápoj": 3, "ovesný nápoj": 2, "kokosové mléko": 1, "rostlinný olej": 15,
    "brambory": 20, "cibule": 8, "česnek": 0.5, "mrkev": 4, "petržel kořen": 1, "celer": 2,
    "pomeranče": 2, "citrony": 1, "jablka": 4, "tymián čerstvý": 0.05, "majoránka sušená": 0.1,
    "salát mix": 1, "okurka": 2, "rajčata": 3, "žampiony": 2,
}


def seed(conn, today: date | None = None) -> str:
    """Create the schema and test data. Returns the ordered week (a Monday, ISO)."""
    today = today or date.today()
    week = next_monday(today)
    history = [week - timedelta(days=7 * n) for n in (4, 3, 2, 1)]  # 4 full weeks of sales
    rng = random.Random(42)

    create_schema(conn)
    with conn:
        conn.execute("INSERT INTO restaurant (id, name) VALUES (1, ?)", (RESTAURANT_NAME,))
        conn.executemany("INSERT INTO suppliers (name, delivery_days, min_order_czk, lead_days) VALUES (?,?,?,?)",
                         SUPPLIERS)
        for name, unit, allergens in INGREDIENTS:
            parse_allergens(allergens)  # fail early on a typo
            conn.execute("INSERT INTO ingredients (name, unit, allergens) VALUES (?,?,?)", (name, unit, allergens))

        ing = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM ingredients")}
        sup = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM suppliers")}

        for name, subs in SUBSTITUTES.items():
            for s in subs:
                conn.execute("INSERT INTO ingredient_substitutes VALUES (?,?)", (ing[name], ing[s]))
        for supplier, items in CATALOG.items():
            for name, product, pack, price in items:
                conn.execute(
                    "INSERT INTO catalog (supplier_id, ingredient_id, product_name, pack_size, unit_price_czk) "
                    "VALUES (?,?,?,?,?)", (sup[supplier], ing[name], product, pack, price))

        for dish, lines in RECIPES.items():
            cur = conn.execute("INSERT INTO dishes (name) VALUES (?)", (dish,))
            for name, qty in lines:
                conn.execute("INSERT INTO recipe_lines VALUES (?,?,?)", (cur.lastrowid, ing[name], qty))
        dishes = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM dishes")}

        for w in history:
            # each past week the kitchen cooked 5 of the 8 dishes that were ever cooked
            on_menu = rng.sample(list(BASE_WEEKLY_PORTIONS), 5)
            for dish in on_menu:
                base = BASE_WEEKLY_PORTIONS[dish]
                portions = round(base * rng.uniform(0.85, 1.15))
                conn.execute("INSERT INTO menu VALUES (?,?)", (w.isoformat(), dishes[dish]))
                conn.execute("INSERT INTO sales VALUES (?,?,?)", (w.isoformat(), dishes[dish], portions))
        for dish in NEXT_WEEK_MENU:
            conn.execute("INSERT INTO menu VALUES (?,?)", (week.isoformat(), dishes[dish]))

        sunday = (week - timedelta(days=1)).isoformat()
        for name, qty in STOCK.items():
            conn.execute("INSERT INTO stock VALUES (?,?,?)", (ing[name], qty, sunday))
    return week.isoformat()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=None, help="SQLite file (default: data/restaurant.db) or a postgresql:// URL")
    parser.add_argument("--force", action="store_true", help="delete an existing database first")
    parser.add_argument("--today", type=date.fromisoformat, default=None, help="pretend today is YYYY-MM-DD")
    args = parser.parse_args()

    path = args.db or db_path()
    if is_postgres(path):
        conn = connect(path)
        exists = conn.execute("SELECT to_regclass('public.suppliers') IS NOT NULL AS found").fetchone()["found"]
        if exists and not args.force:
            raise SystemExit("The tables already exist. Use --force to recreate them.")
        if exists:
            drop_schema(conn)
    else:
        path = Path(path)
        if path.exists():
            if not args.force:
                raise SystemExit(f"{path} already exists. Use --force to recreate it.")
            path.unlink()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = connect(path)
    week = seed(conn, args.today)
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("suppliers", "ingredients", "catalog", "dishes", "recipe_lines", "menu", "sales", "stock")}
    print(f"Created {path if not is_postgres(path) else 'the PostgreSQL tables'} for the week starting {week}")
    print(", ".join(f"{t}: {n}" for t, n in counts.items()))


if __name__ == "__main__":
    main()
