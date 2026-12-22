"""Test data for the MCP server: the kitchen stock and three weekly orders.

    uv run python -m mcp_server.seed            # creates data/restaurant.db (an existing one is replaced)

The ingredients are the same as in the recipes in recipes/, so the agents can talk about both.
Nothing here is secret or real: it is invented for the homework.
"""

import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "data" / "restaurant.db"

SCHEMA = """
CREATE TABLE stock (
    ingredient TEXT PRIMARY KEY,
    qty        REAL NOT NULL CHECK (qty >= 0),
    unit       TEXT NOT NULL
);
CREATE TABLE orders (
    id          INTEGER PRIMARY KEY,
    week_start  TEXT NOT NULL,          -- Monday, ISO date
    status      TEXT NOT NULL CHECK (status IN ('draft', 'approved', 'sent', 'rejected')),
    created_at  TEXT NOT NULL,
    note        TEXT
);
CREATE TABLE order_lines (
    id          INTEGER PRIMARY KEY,
    order_id    INTEGER NOT NULL REFERENCES orders(id),
    supplier    TEXT NOT NULL,
    ingredient  TEXT NOT NULL,
    qty         REAL NOT NULL CHECK (qty > 0),
    unit        TEXT NOT NULL,
    price_czk   REAL NOT NULL
);
CREATE TABLE order_list (                -- what the kitchen still has to order; the only table the MCP server writes to
    key         TEXT PRIMARY KEY,       -- ingredient without diacritics and case: one row per ingredient
    ingredient  TEXT NOT NULL,
    qty         REAL NOT NULL CHECK (qty > 0),
    unit        TEXT NOT NULL CHECK (unit IN ('kg', 'l', 'ks')),
    added_at    TEXT NOT NULL
);
"""

# ingredient, quantity in stock, unit
STOCK = [
    ("kachní stehno", 3, "kg"),
    ("hovězí kližka", 2, "kg"),
    ("hovězí zadní", 4, "kg"),
    ("vepřová kýta", 6, "kg"),
    ("kuřecí prsa", 5, "kg"),
    ("losos filet", 2, "kg"),
    ("slanina", 3, "kg"),
    ("vejce", 60, "ks"),
    ("mouka hladká", 12, "kg"),
    ("pohanková mouka", 1, "kg"),
    ("tapiokový škrob", 0.5, "kg"),
    ("strouhanka", 3, "kg"),
    ("těstoviny penne", 4, "kg"),
    ("bageta", 6, "ks"),
    ("bageta bezlepková", 0, "ks"),
    ("tvaroh", 2, "kg"),
    ("máslo", 3, "kg"),
    ("smetana ke šlehání", 5, "l"),
    ("cukr", 8, "kg"),
    ("sezamová pasta (tahini)", 0.2, "kg"),
    ("hořčice", 1, "kg"),
    ("sójový nápoj", 3, "l"),
    ("ovesný nápoj", 2, "l"),
    ("kokosové mléko", 1, "l"),
    ("rostlinný olej", 15, "l"),
    ("brambory", 20, "kg"),
    ("cibule", 8, "kg"),
    ("česnek", 0.5, "kg"),
    ("mrkev", 4, "kg"),
    ("petržel kořen", 1, "kg"),
    ("celer", 2, "kg"),
    ("pomeranče", 2, "kg"),
    ("citrony", 1, "kg"),
    ("jablka", 4, "kg"),
    ("tymián čerstvý", 0.05, "kg"),
    ("majoránka sušená", 0.1, "kg"),
    ("salát mix", 1, "kg"),
    ("okurka", 2, "kg"),
    ("rajčata", 3, "kg"),
    ("žampiony", 2, "kg"),
]

ORDERS = [
    # id, week_start, status, created_at, note
    (1, "2026-12-14", "sent", "2026-12-13 20:00", "Odesláno v pondělí po schválení šéfkuchařem."),
    (2, "2026-12-21", "sent", "2026-12-20 20:00", "Odesláno, bageta objednána 2× 20 ks."),
    (3, "2026-12-28", "draft", "2026-12-27 20:00", "Návrh čeká na schválení šéfkuchařem."),
]

# order_id, supplier, ingredient, qty, unit, price_czk
ORDER_LINES = [
    (1, "Řeznictví Dvořák", "kachní stehno", 10, "kg", 1700),
    (1, "Zelenina Novák", "brambory", 20, "kg", 280),
    (1, "Velkoobchod Mléko & Sucho", "vejce", 120, "ks", 660),
    (2, "Řeznictví Dvořák", "hovězí kližka", 10, "kg", 3200),
    (2, "Zelenina Novák", "žampiony", 4, "kg", 300),
    (2, "Velkoobchod Mléko & Sucho", "bageta", 40, "ks", 560),
    (3, "Řeznictví Dvořák", "kachní stehno", 15, "kg", 2550),
    (3, "Řeznictví Dvořák", "slanina", 2, "kg", 420),
    (3, "Zelenina Novák", "pomeranče", 10, "kg", 380),
    (3, "Velkoobchod Mléko & Sucho", "pohanková mouka", 5, "kg", 425),
    (3, "Velkoobchod Mléko & Sucho", "vejce", 180, "ks", 990),
]


def create(path: Path = DB) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    conn = sqlite3.connect(path)
    with conn:
        conn.executescript(SCHEMA)
        conn.executemany("INSERT INTO stock VALUES (?,?,?)", STOCK)
        conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?)", ORDERS)
        conn.executemany("INSERT INTO order_lines (order_id, supplier, ingredient, qty, unit, price_czk) VALUES (?,?,?,?,?,?)",
                         ORDER_LINES)
    conn.close()
    return path


if __name__ == "__main__":
    out = create(Path(sys.argv[1]) if len(sys.argv) > 1 else DB)
    print(f"Created {out}: {len(STOCK)} ingredients in stock, {len(ORDERS)} orders")
