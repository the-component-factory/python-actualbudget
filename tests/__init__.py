"""Asynchronous Python client for Actual Budget."""

from __future__ import annotations

import io
import sqlite3
from typing import Any
import zipfile

import orjson

from aioactualbudget import crdt

# Timestamps of the messages in the snapshot. Later messages sort after them.
SNAPSHOT_TIMESTAMP = "2026-12-01T10:00:00.000Z-0000-aaaaaaaaaaaaaaaa"
SYNCED_TIMESTAMP = "2026-12-01T10:00:00.000Z-0001-aaaaaaaaaaaaaaaa"


ACCOUNTS = [
    # id, name, offbudget, closed, sort_order, tombstone
    ("checking", "Checking", 0, 0, 1, 0),
    ("savings", "Savings", 0, 1, 2, 0),
    ("mortgage", "Mortgage", 1, 0, 3, 0),
    ("deleted", "Deleted", 0, 0, 4, 1),
]

CATEGORY_GROUPS = [
    # id, name, is_income, sort_order, hidden, tombstone
    ("usual", "Usual Expenses", 0, 1, 0, 0),
    ("old", "Old", 0, 2, 1, 0),
    ("income_group", "Income", 1, 3, 0, 0),
]

CATEGORIES = [
    # id, name, is_income, cat_group, sort_order, hidden, tombstone
    ("food", "Food", 0, "usual", 1, 0, 0),
    ("general", "General", 0, "usual", 2, 0, 0),
    ("bills", "Bills", 0, "usual", 3, 0, 0),
    ("gifts", "Gifts", 0, "usual", 4, 1, 0),
    ("removed", "Removed", 0, "usual", 5, 0, 1),
    ("holiday", "Holiday", 0, "old", 1, 0, 0),
    ("income", "Income", 1, "income_group", 1, 0, 0),
]

# A merged category maps to the category that it was merged into.
CATEGORY_MAPPING = [(category[0], category[0]) for category in CATEGORIES] + [
    ("oldfood", "food")
]

TRANSACTIONS = [
    # id, acct, category, amount, date, isParent, isChild, parent_id, tombstone
    ("t1", "checking", "income", 300000, 20260901, 0, 0, None, 0),
    ("t2", "checking", "food", -12000, 20260905, 0, 0, None, 0),
    ("t3", "checking", "general", -50000, 20260910, 0, 0, None, 0),
    ("t4", "checking", "income", 300000, 20261001, 0, 0, None, 0),
    ("t5", "checking", "food", -45000, 20261007, 0, 0, None, 0),
    ("t6", "checking", "income", 300000, 20261101, 0, 0, None, 0),
    ("t7", "checking", "food", -8000, 20261103, 0, 0, None, 0),
    ("t8", "checking", "bills", -99000, 20261115, 0, 0, None, 0),
    ("t9", "checking", "food", -99900, 20261120, 0, 0, None, 1),
    ("t10", "checking", "income", 310000, 20261201, 0, 0, None, 0),
    ("split", "checking", None, -20000, 20261203, 1, 0, None, 0),
    ("split1", "checking", "food", -15000, 20261203, 0, 1, "split", 0),
    ("split2", "checking", "general", -5000, 20261203, 0, 1, "split", 0),
    ("t11", "checking", "oldfood", -1000, 20261204, 0, 0, None, 0),
    ("t12", "savings", None, 100000, 20260902, 0, 0, None, 0),
    ("t13", "mortgage", None, -20000000, 20260901, 0, 0, None, 0),
    ("t14", "mortgage", None, 150000, 20261001, 0, 0, None, 0),
    ("t15", "mortgage", "food", -30000, 20261205, 0, 0, None, 0),
]

BUDGETS = [
    # month, category, amount, carryover
    (202609, "food", 30000, 0),
    (202609, "general", 40000, 1),
    (202610, "food", 30000, 0),
    (202610, "general", 20000, 0),
    (202611, "bills", 100000, 0),
    (202612, "food", 25000, 0),
    (202612, "general", 10000, 0),
    # Envelope budgets do not budget income.
    (202612, "income", 300000, 0),
]


def make_database(
    *,
    budget_type: str | None = None,
    currency: str | None = "EUR",
    with_preferences: bool = True,
    messages: list[tuple[str, str, str, str, str]] | None = None,
) -> bytes:
    """Return a budget database with the tables of Actual."""
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        """
        CREATE TABLE accounts (id TEXT PRIMARY KEY, name TEXT, offbudget INTEGER,
          closed INTEGER, sort_order REAL, tombstone INTEGER);
        CREATE TABLE category_groups (id TEXT PRIMARY KEY, name TEXT,
          is_income INTEGER, sort_order REAL, hidden INTEGER, tombstone INTEGER);
        CREATE TABLE categories (id TEXT PRIMARY KEY, name TEXT, is_income INTEGER,
          cat_group TEXT, sort_order REAL, hidden INTEGER, tombstone INTEGER);
        CREATE TABLE category_mapping (id TEXT PRIMARY KEY, transferId TEXT);
        CREATE TABLE transactions (id TEXT PRIMARY KEY, acct TEXT, category TEXT,
          amount INTEGER, date INTEGER, isParent INTEGER, isChild INTEGER,
          parent_id TEXT, tombstone INTEGER, notes TEXT);
        CREATE TABLE zero_budgets (id TEXT PRIMARY KEY, month INTEGER,
          category TEXT, amount INTEGER, carryover INTEGER);
        CREATE TABLE reflect_budgets (id TEXT PRIMARY KEY, month INTEGER,
          category TEXT, amount INTEGER, carryover INTEGER);
        CREATE TABLE messages_crdt (id INTEGER PRIMARY KEY,
          timestamp TEXT NOT NULL UNIQUE, dataset TEXT NOT NULL,
          row TEXT NOT NULL, column TEXT NOT NULL, value BLOB NOT NULL);
        CREATE TABLE messages_clock (id INTEGER PRIMARY KEY, clock TEXT);
        """
    )
    connection.executemany("INSERT INTO accounts VALUES (?, ?, ?, ?, ?, ?)", ACCOUNTS)
    connection.executemany(
        "INSERT INTO category_groups VALUES (?, ?, ?, ?, ?, ?)", CATEGORY_GROUPS
    )
    connection.executemany(
        "INSERT INTO categories VALUES (?, ?, ?, ?, ?, ?, ?)", CATEGORIES
    )
    connection.executemany(
        "INSERT INTO category_mapping VALUES (?, ?)", CATEGORY_MAPPING
    )
    connection.executemany(
        "INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
        TRANSACTIONS,
    )
    for table in ("zero_budgets", "reflect_budgets"):
        connection.executemany(
            f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?)",  # noqa: S608
            [
                (f"{month}-{category}", month, category, *rest)
                for month, category, *rest in BUDGETS
            ],
        )
    if with_preferences:
        connection.execute("CREATE TABLE preferences (id TEXT PRIMARY KEY, value TEXT)")
        if budget_type is not None:
            connection.execute(
                "INSERT INTO preferences VALUES ('budgetType', ?)", (budget_type,)
            )
        if currency is not None:
            connection.execute(
                "INSERT INTO preferences VALUES ('defaultCurrencyCode', ?)",
                (currency,),
            )
    merkle: crdt.TrieNode = {}
    for timestamp, *message in messages or [
        (SNAPSHOT_TIMESTAMP, "accounts", "checking", "name", "S:Checking")
    ]:
        connection.execute(
            "INSERT INTO messages_crdt (timestamp, dataset, row, column, value)"
            " VALUES (?, ?, ?, ?, ?)",
            (timestamp, *message),
        )
        crdt.insert(merkle, timestamp)
    connection.execute(
        "INSERT INTO messages_clock VALUES (1, ?)",
        (orjson.dumps({"timestamp": SNAPSHOT_TIMESTAMP, "merkle": merkle}).decode(),),
    )
    connection.commit()
    data = connection.serialize()
    connection.close()
    return data


def make_zip(
    database: bytes | None = None, metadata: dict[str, Any] | None = None
) -> bytes:
    """Return a budget file as the Actual server stores it."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("db.sqlite", make_database() if database is None else database)
        archive.writestr(
            "metadata.json",
            orjson.dumps(
                {"lastSyncedTimestamp": SYNCED_TIMESTAMP}
                if metadata is None
                else metadata
            ),
        )
    return buffer.getvalue()
