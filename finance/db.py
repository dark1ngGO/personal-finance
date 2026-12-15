import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password TEXT NOT NULL
);
CREATE TABLE sessions (token TEXT PRIMARY KEY, user_id INTEGER REFERENCES users(id));
CREATE TABLE accounts (
    id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id), name TEXT NOT NULL,
    UNIQUE(user_id, name)
);
CREATE TABLE categories (
    id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id), name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('income', 'expense')), UNIQUE(user_id, name, kind)
);
CREATE TABLE operations (
    id INTEGER PRIMARY KEY, account_id INTEGER REFERENCES accounts(id), date TEXT NOT NULL,
    amount INTEGER NOT NULL, description TEXT NOT NULL,
    category_id INTEGER REFERENCES categories(id), imported INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX imported_operations ON operations(account_id, date, amount, description)
    WHERE imported = 1;
CREATE TABLE budgets (
    month TEXT NOT NULL, category_id INTEGER REFERENCES categories(id), amount INTEGER NOT NULL,
    PRIMARY KEY(month, category_id)
);
CREATE TABLE transfer_decisions (
    debit_id INTEGER REFERENCES operations(id), credit_id INTEGER REFERENCES operations(id),
    accepted INTEGER NOT NULL CHECK(accepted IN (0, 1)), PRIMARY KEY(debit_id, credit_id)
);
"""


@contextmanager
def database():
    path = Path(os.environ.get("FINANCE_DB", "data/finance.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        # Serialize writes, including read-then-write decisions and initialization.
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize():
    with database() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > 1:
            raise RuntimeError(f"Unsupported database version: {version}")
        if version == 0:
            # executescript would implicitly commit the initialization lock.
            for statement in SCHEMA.strip().rstrip(";").split(";"):
                conn.execute(statement)
            seed(conn)
            conn.execute("PRAGMA user_version = 1")


def seed(conn):
    conn.executemany("INSERT INTO users VALUES (?, ?, ?)", [
        (1, "demo", "demo123"), (2, "empty", "empty123"),
    ])
    conn.executemany("INSERT INTO accounts VALUES (?, 1, ?)", [
        (1, "Основная карта"), (2, "Накопительный"),
    ])
    conn.executemany("INSERT INTO categories VALUES (?, 1, ?, ?)", [
        (1, "Зарплата", "income"), (2, "Продукты", "expense"),
        (3, "Кафе", "expense"), (4, "Транспорт", "expense"),
    ])
    for month in range(4, 10):
        prefix = f"2026-{month:02d}"
        rows = [(1, f"{prefix}-01", 8_500_000, "Зарплата", 1)]
        expenses = [(2, "Продукты"), (3, "Кафе"), (4, "Транспорт")]
        for index in range(39):
            category, name = expenses[index % len(expenses)]
            day = 2 + index * 2 // 3
            amount = -(18000 + index * 3700 + (month - 4) * 317)
            rows.append((1 + int(index % 7 == 0), f"{prefix}-{day:02d}", amount, name, category))
        conn.executemany(
            "INSERT INTO operations (account_id, date, amount, description, category_id)"
            " VALUES (?, ?, ?, ?, ?)", rows,
        )
        conn.executemany("INSERT INTO budgets VALUES (?, ?, ?)", [
            (prefix, 2, 1_500_000), (prefix, 3, 900_000), (prefix, 4, 600_000),
        ])
