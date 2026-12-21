"""Schema and connection for the restaurant ordering app: SQLite or PostgreSQL.

    RESTAURANT_DB=data/restaurant.db                            SQLite file (default; local work and most tests)
    RESTAURANT_DB=postgresql://restaurant@postgres:5432/restaurant   PostgreSQL (the cluster); the password is
                                                                     NOT in the URL, psycopg reads PGPASSWORD

The code above this file (service.py, seed.py, the graph) speaks one dialect: `?` placeholders, `row["name"]`,
`cursor.lastrowid`, `with conn:` for a transaction. SQLite already works like that. For PostgreSQL `connect()` returns
PgConnection, a thin adapter with the same surface (placeholders, lastrowid via RETURNING, rows readable by name AND
by position, a transaction that commits instead of closing the connection).

Business rules that must never break are enforced HERE, in the database, not in a prompt: one active order batch
per week is a unique index. Both databases support that partial index.
"""

import os
import re
import sqlite3
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "restaurant.db"
PG_PREFIXES = ("postgresql://", "postgres://")
AUTOID_TABLES = {"suppliers", "ingredients", "catalog", "dishes", "order_batches", "order_lines"}
TABLES_DROP_ORDER = ["order_lines", "order_batches", "stock", "sales", "menu", "recipe_lines", "dishes", "catalog",
                     "ingredient_substitutes", "ingredients", "suppliers", "restaurant"]

SCHEMA = """
CREATE TABLE restaurant (                         -- exactly one row
    id    INTEGER PRIMARY KEY CHECK (id = 1),
    name  TEXT NOT NULL
);

CREATE TABLE suppliers (
    id             {ID},
    name           TEXT NOT NULL UNIQUE,
    delivery_days  TEXT NOT NULL,                 -- e.g. 'Mon,Thu'
    min_order_czk  INTEGER NOT NULL CHECK (min_order_czk >= 0),
    lead_days      INTEGER NOT NULL CHECK (lead_days >= 0)  -- order this many days before delivery
);

CREATE TABLE ingredients (
    id         {ID},
    name       TEXT NOT NULL UNIQUE,
    unit       TEXT NOT NULL CHECK (unit IN ('kg', 'l', 'ks')),
    allergens  TEXT NOT NULL DEFAULT ''           -- comma separated, see allergens.py
);

-- substitute may replace ingredient; the allergen rule is checked in code
CREATE TABLE ingredient_substitutes (
    ingredient_id  INTEGER NOT NULL REFERENCES ingredients(id),
    substitute_id  INTEGER NOT NULL REFERENCES ingredients(id),
    PRIMARY KEY (ingredient_id, substitute_id),
    CHECK (ingredient_id <> substitute_id)
);

-- what a supplier sells; price is per ingredient unit (CZK per kg / l / ks)
CREATE TABLE catalog (
    id              {ID},
    supplier_id     INTEGER NOT NULL REFERENCES suppliers(id),
    ingredient_id   INTEGER NOT NULL REFERENCES ingredients(id),
    product_name    TEXT NOT NULL,
    pack_size       DOUBLE PRECISION NOT NULL CHECK (pack_size > 0),   -- in ingredient units
    unit_price_czk  DOUBLE PRECISION NOT NULL CHECK (unit_price_czk > 0),
    UNIQUE (supplier_id, ingredient_id)
);

CREATE TABLE dishes (
    id    {ID},
    name  TEXT NOT NULL UNIQUE
);

CREATE TABLE recipe_lines (
    dish_id           INTEGER NOT NULL REFERENCES dishes(id),
    ingredient_id     INTEGER NOT NULL REFERENCES ingredients(id),
    qty_per_portion   DOUBLE PRECISION NOT NULL CHECK (qty_per_portion > 0),
    PRIMARY KEY (dish_id, ingredient_id)
);

CREATE TABLE menu (                               -- the menu of one week (week_start = Monday)
    week_start  TEXT NOT NULL,
    dish_id     INTEGER NOT NULL REFERENCES dishes(id),
    PRIMARY KEY (week_start, dish_id)
);

CREATE TABLE sales (                              -- portions sold per dish and week
    week_start  TEXT NOT NULL,
    dish_id     INTEGER NOT NULL REFERENCES dishes(id),
    portions    INTEGER NOT NULL CHECK (portions >= 0),
    PRIMARY KEY (week_start, dish_id)
);

CREATE TABLE stock (
    ingredient_id  INTEGER PRIMARY KEY REFERENCES ingredients(id),
    qty            DOUBLE PRECISION NOT NULL CHECK (qty >= 0),
    updated_at     TEXT NOT NULL
);

-- One batch = the whole order of one week (a proposal for every supplier).
CREATE TABLE order_batches (
    id           {ID},
    week_start   TEXT NOT NULL,                   -- the week the food is for
    status       TEXT NOT NULL CHECK (status IN ('draft', 'approved', 'sent', 'rejected')),
    created_at   TEXT NOT NULL,
    approved_at  TEXT,
    sent_at      TEXT
);
-- The rule "one order per week": a second draft/approved/sent batch for the
-- same week is impossible. A re-run of the Sunday job cannot create a duplicate.
CREATE UNIQUE INDEX one_active_batch_per_week
    ON order_batches (week_start) WHERE status IN ('draft', 'approved', 'sent');

CREATE TABLE order_lines (
    id              {ID},
    batch_id        INTEGER NOT NULL REFERENCES order_batches(id),
    supplier_id     INTEGER NOT NULL REFERENCES suppliers(id),
    ingredient_id   INTEGER NOT NULL REFERENCES ingredients(id),
    qty             DOUBLE PRECISION NOT NULL CHECK (qty > 0),
    unit_price_czk  DOUBLE PRECISION NOT NULL CHECK (unit_price_czk > 0),
    reason          TEXT NOT NULL,                -- why this quantity (shown to the chef)
    needed_qty      DOUBLE PRECISION CHECK (needed_qty IS NULL OR needed_qty >= 0),  -- what is really needed (with reserve)
    min_qty         DOUBLE PRECISION CHECK (min_qty IS NULL OR min_qty >= 0)         -- fewest whole packs covering the need WITHOUT reserve
);
"""

def db_path() -> str | Path:
    return os.environ.get("RESTAURANT_DB") or DEFAULT_DB


def is_postgres(target) -> bool:
    return str(target).startswith(PG_PREFIXES)


# ---------------------------------------------------------------- PostgreSQL adapter

try:
    import psycopg
    INTEGRITY_ERRORS: tuple = (sqlite3.IntegrityError, psycopg.errors.IntegrityError)
except ImportError:  # SQLite-only installation
    psycopg = None
    INTEGRITY_ERRORS = (sqlite3.IntegrityError,)


class PgRow(dict):
    """A row readable by name (row["qty"]) and by position (row[0]), like sqlite3.Row."""

    def __getitem__(self, key):
        return list(self.values())[key] if isinstance(key, int) else super().__getitem__(key)


def _pg_row_factory(cursor):
    names = [c.name for c in cursor.description or []]
    return lambda values: PgRow(zip(names, values))


class PgCursor:
    def __init__(self, cursor, lastrowid=None):
        self._cursor, self.lastrowid = cursor, lastrowid

    rowcount = property(lambda self: self._cursor.rowcount)

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor)


class PgConnection:
    def __init__(self, raw):
        self._raw, self._tx = raw, None   # autocommit: a statement outside `with conn:` commits at once

    @staticmethod
    def _translate(sql: str) -> str:
        return sql.replace("%", "%%").replace("?", "%s")

    def execute(self, sql: str, params=()):
        insert = re.match(r"\s*INSERT INTO (\w+)", sql, re.I)
        with_id = bool(insert) and insert.group(1) in AUTOID_TABLES
        cursor = self._raw.cursor(row_factory=_pg_row_factory)
        cursor.execute(self._translate(sql) + (" RETURNING id" if with_id else ""), tuple(params))
        return PgCursor(cursor, cursor.fetchone()["id"] if with_id else None)

    def executemany(self, sql: str, rows) -> None:
        cursor = self._raw.cursor(row_factory=_pg_row_factory)
        cursor.executemany(self._translate(sql), [tuple(r) for r in rows])

    def executescript(self, sql: str) -> None:
        self._raw.execute(sql)

    def __enter__(self):
        self._tx = self._raw.transaction()
        self._tx.__enter__()
        return self

    def __exit__(self, *exc):
        tx, self._tx = self._tx, None
        return tx.__exit__(*exc)

    def close(self) -> None:
        self._raw.close()


def connect(target: str | Path | None = None):
    target = str(target or db_path())
    if is_postgres(target):
        if psycopg is None:
            raise RuntimeError("PostgreSQL needs the psycopg package")
        return PgConnection(psycopg.connect(target, autocommit=True, connect_timeout=10))
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def create_schema(conn) -> None:
    ident = "INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY" if isinstance(conn, PgConnection) else "INTEGER PRIMARY KEY"
    conn.executescript(SCHEMA.replace("{ID}", ident))


def drop_schema(conn) -> None:
    """Remove this app's tables (not the whole database: it may be shared)."""
    for table in TABLES_DROP_ORDER:
        conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE" if isinstance(conn, PgConnection) else f"DROP TABLE IF EXISTS {table}")
