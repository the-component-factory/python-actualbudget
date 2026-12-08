"""A budget that is downloaded from an Actual server."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
import io
import re
import sqlite3
from typing import TYPE_CHECKING
import zipfile

import orjson

from . import crdt
from .crypto import decrypt
from .exceptions import ActualBudgetEncryptionError, ActualBudgetError
from .models import Account, BudgetFile, BudgetMonth, BudgetType, Category
from .protobuf import EncryptedData, Message, MessageEnvelope, ProtobufError

if TYPE_CHECKING:
    from datetime import date

# The budget starts this many months before the oldest transaction.
MONTHS_BEFORE_FIRST_TRANSACTION = 3

# Synced tables that are not in the database, or that hold derived data.
IGNORED_DATASETS = frozenset({"prefs", "spreadsheet_cells"})

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# The tables and columns that the queries read. The downloaded file has the
# schema of the client that uploaded it, which can be older than the client
# that sends the messages. Missing columns read as NULL.
SCHEMA = {
    "accounts": ("name", "offbudget", "closed", "sort_order", "tombstone"),
    "categories": (
        "name",
        "is_income",
        "cat_group",
        "sort_order",
        "hidden",
        "tombstone",
    ),
    "category_groups": ("name", "is_income", "sort_order", "hidden", "tombstone"),
    "category_mapping": ("transferId",),
    "transactions": (
        "acct",
        "category",
        "amount",
        "date",
        "isParent",
        "isChild",
        "parent_id",
        "tombstone",
    ),
    "zero_budgets": ("month", "category", "amount", "carryover"),
    "reflect_budgets": ("month", "category", "amount", "carryover"),
    "preferences": ("value",),
}

# Values of the budget type before Actual renamed the budget types.
LEGACY_BUDGET_TYPES = {"rollover": BudgetType.ENVELOPE, "report": BudgetType.TRACKING}


def _quote(identifier: str) -> str:
    return f'"{identifier}"'


def _deserialize(value: str) -> str | int | float | None:
    """Return the value of a message.

    Raise ValueError for a format of a newer Actual version.
    """
    if value[1:2] == ":":
        kind, data = value[0], value[2:]
        if kind == "0":
            return None
        if kind == "S":
            return data
        if kind == "N":
            number = float(data)
            return int(number) if number.is_integer() else number
    msg = f"Unknown value format: {value}"
    raise ValueError(msg)


def _amount(cents: float | None) -> Decimal:
    # Actual stores amounts in cents.
    return Decimal(round(cents or 0)).scaleb(-2)


def _month_index(month: int) -> int:
    """Return a month in the YYYYMM format of Actual as a number of months."""
    return (month // 100) * 12 + month % 100 - 1


def _month(index: int) -> int:
    year, month = divmod(index, 12)
    return year * 100 + month + 1


@dataclass(frozen=True)
class _MonthFigures:
    budgeted: float
    # The rollover option of the category in this month.
    carryover: bool
    spent: float


def _leftover(
    figures: list[_MonthFigures], *, envelope: bool, is_income: bool
) -> float:
    """Return the balance of a category in the last month of the figures.

    These are the formulas of the leftover cells in envelope.ts and
    tracking.ts of Actual.
    """
    leftover = 0.0
    carryover = False
    for month in figures:
        if envelope:
            # A positive balance always rolls over in an envelope budget.
            rollover = leftover if carryover else max(leftover, 0)
            leftover = month.budgeted + month.spent + rollover
        else:
            rollover = leftover if carryover else 0
            if is_income:
                leftover = month.budgeted - month.spent + rollover
            else:
                leftover = month.budgeted + month.spent + rollover
        carryover = month.carryover
    return leftover


@dataclass(frozen=True)
class _ReceivedMessage:
    timestamp: str
    message: Message
    # A newer message for the same cell is already applied.
    old: bool = False


class Budget:
    """A budget in memory, which the client keeps in sync with the server.

    The client creates it with ActualBudgetClient.download_budget.
    """

    def __init__(
        self,
        file: BudgetFile,
        connection: sqlite3.Connection,
        metadata: dict[str, object],
        key: bytes | None,
    ) -> None:
        """Initialize the budget."""
        self.file = file
        self._connection = connection
        self._key = key
        last_synced = metadata.get("lastSyncedTimestamp")
        self.last_synced_timestamp = (
            last_synced if isinstance(last_synced, str) else None
        )
        self.merkle: crdt.TrieNode = {}
        self._ensure_schema()
        self._load_clock()
        # Calls run in a thread. The lock keeps one call on the connection.
        self._lock = asyncio.Lock()

    @classmethod
    def from_zip(cls, file: BudgetFile, data: bytes, key: bytes | None) -> Budget:
        """Load a budget from the zip file of the server.

        This blocks, so run it in a thread.
        """
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                database = archive.read("db.sqlite")
                metadata = orjson.loads(archive.read("metadata.json"))
        except (zipfile.BadZipFile, KeyError, orjson.JSONDecodeError) as err:
            msg = f"The budget file is not valid: {err}"
            raise ActualBudgetError(msg) from err
        connection = sqlite3.connect(":memory:", check_same_thread=False)
        try:
            connection.deserialize(database)
            budget = cls(file, connection, metadata, key)
        except sqlite3.DatabaseError as err:
            connection.close()
            msg = f"The budget database is not valid: {err}"
            raise ActualBudgetError(msg) from err
        return budget

    def close(self) -> None:
        """Close the database of the budget."""
        self._connection.close()

    def _table_columns(self, table: str) -> set[str]:
        rows = self._connection.execute(f"PRAGMA table_info({_quote(table)})")
        return {row[1] for row in rows}

    def _ensure_schema(self) -> None:
        for table, columns in SCHEMA.items():
            existing = self._table_columns(table)
            if not existing:
                self._connection.execute(
                    f"CREATE TABLE {_quote(table)} (id TEXT PRIMARY KEY)"
                )
            for column in columns:
                if column not in existing:
                    self._connection.execute(
                        f"ALTER TABLE {_quote(table)} ADD COLUMN {_quote(column)}"
                    )
        self._connection.execute(
            "CREATE TABLE IF NOT EXISTS messages_crdt (id INTEGER PRIMARY KEY,"
            " timestamp TEXT NOT NULL UNIQUE, dataset TEXT NOT NULL,"
            " row TEXT NOT NULL, column TEXT NOT NULL, value BLOB NOT NULL)"
        )
        self._connection.execute(
            "CREATE TABLE IF NOT EXISTS messages_clock (id INTEGER PRIMARY KEY,"
            " clock TEXT)"
        )

    def _load_clock(self) -> None:
        row = self._connection.execute(
            "SELECT clock FROM messages_clock WHERE id = 1"
        ).fetchone()
        if row is None or row[0] is None:
            return
        try:
            clock = orjson.loads(row[0])
        except orjson.JSONDecodeError:
            return
        if isinstance(merkle := clock.get("merkle"), dict):
            self.merkle = merkle

    def _decode(self, envelope: MessageEnvelope) -> Message:
        content = envelope.content
        if envelope.is_encrypted:
            if self._key is None:
                msg = "The budget has encrypted messages, but no key"
                raise ActualBudgetEncryptionError(msg)
            try:
                encrypted = EncryptedData.decode(content)
            except ProtobufError as err:
                msg = f"Unable to decode an encrypted message: {err}"
                raise ActualBudgetError(msg) from err
            content = decrypt(
                self._key, encrypted.iv, encrypted.auth_tag, encrypted.data
            )
        try:
            return Message.decode(content)
        except ProtobufError as err:
            msg = f"Unable to decode a message: {err}"
            raise ActualBudgetError(msg) from err

    def _compare(self, received: list[_ReceivedMessage]) -> list[_ReceivedMessage]:
        """Drop the messages that are applied, and flag the old messages.

        An old message has a newer message for the same cell. It is not
        applied, but it goes into the merkle trie.
        """
        result = []
        for item in received:
            message = item.message
            logged = {
                row[0]
                for row in self._connection.execute(
                    "SELECT timestamp FROM messages_crdt WHERE dataset = ?"
                    " AND row = ? AND column = ? AND timestamp >= ?",
                    (message.dataset, message.row, message.column, item.timestamp),
                )
            }
            if item.timestamp in logged:
                continue
            result.append(_ReceivedMessage(item.timestamp, message, old=bool(logged)))
        return result

    def _apply_message(self, message: Message) -> None:
        if message.dataset in IGNORED_DATASETS:
            return
        if not IDENTIFIER.match(message.dataset) or not IDENTIFIER.match(
            message.column
        ):
            return
        try:
            value = _deserialize(message.value)
        except ValueError:
            # A newer Actual version made this value. Actual skips it too.
            return
        table = _quote(message.dataset)
        columns = self._table_columns(message.dataset)
        if not columns:
            # A newer Actual version added this table. Every synced table has
            # an id column.
            self._connection.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY)")
        if message.column not in columns:
            self._connection.execute(
                f"ALTER TABLE {table} ADD COLUMN {_quote(message.column)}"
            )
        column = _quote(message.column)
        if self._connection.execute(
            f"SELECT 1 FROM {table} WHERE id = ?",  # noqa: S608
            (message.row,),
        ).fetchone():
            self._connection.execute(
                f"UPDATE {table} SET {column} = ? WHERE id = ?",  # noqa: S608
                (value, message.row),
            )
        else:
            self._connection.execute(
                f"INSERT INTO {table} (id, {column}) VALUES (?, ?)",  # noqa: S608
                (message.row, value),
            )

    def apply(self, envelopes: list[MessageEnvelope]) -> None:
        """Apply the messages from the server.

        This blocks, so run it in a thread.
        """
        received = {
            envelope.timestamp: _ReceivedMessage(
                envelope.timestamp, self._decode(envelope)
            )
            for envelope in envelopes
        }
        if not received:
            return
        merkle = orjson.loads(orjson.dumps(self.merkle))
        with self._connection:
            items = sorted(
                self._compare(list(received.values())),
                key=lambda item: item.timestamp,
            )
            for item in items:
                if not item.old:
                    self._apply_message(item.message)
                message = item.message
                self._connection.execute(
                    "INSERT INTO messages_crdt (timestamp, dataset, row, column,"
                    " value) VALUES (?, ?, ?, ?, ?)",
                    (
                        item.timestamp,
                        message.dataset,
                        message.row,
                        message.column,
                        message.value,
                    ),
                )
                crdt.insert(merkle, item.timestamp)
            merkle = crdt.prune(merkle)
            latest = max(received)
            if self.last_synced_timestamp and self.last_synced_timestamp > latest:
                latest = self.last_synced_timestamp
            self._connection.execute(
                "INSERT OR REPLACE INTO messages_clock (id, clock) VALUES (1, ?)",
                (orjson.dumps({"timestamp": latest, "merkle": merkle}).decode(),),
            )
        self.merkle = merkle
        self.last_synced_timestamp = latest

    def _preference(self, key: str) -> str | None:
        row = self._connection.execute(
            "SELECT value FROM preferences WHERE id = ?", (key,)
        ).fetchone()
        return row[0] if row and row[0] else None

    def _budget_type(self) -> BudgetType:
        value = self._preference("budgetType") or BudgetType.ENVELOPE
        if value in LEGACY_BUDGET_TYPES:
            return LEGACY_BUDGET_TYPES[value]
        try:
            return BudgetType(value)
        except ValueError:
            return BudgetType.ENVELOPE

    def _accounts(self) -> dict[str, Account]:
        balances = dict(
            self._connection.execute(
                """
                SELECT t.acct, SUM(IFNULL(t.amount, 0)) FROM transactions t
                WHERE t.date IS NOT NULL AND t.acct IS NOT NULL
                  AND IFNULL(t.isChild, 0) = 0 AND IFNULL(t.tombstone, 0) = 0
                GROUP BY t.acct
                """
            ).fetchall()
        )
        rows = self._connection.execute(
            """
            SELECT id, name, offbudget, closed FROM accounts
            WHERE IFNULL(tombstone, 0) = 0
            ORDER BY sort_order, name
            """
        )
        return {
            account_id: Account(
                id=account_id,
                name=name or "",
                off_budget=bool(off_budget),
                closed=bool(closed),
                balance=_amount(balances.get(account_id)),
            )
            for account_id, name, off_budget, closed in rows
        }

    def _first_month(self, month: int) -> int:
        """Return the first month of the budget, as Actual creates it."""
        row = self._connection.execute(
            "SELECT MIN(date) FROM transactions"
            " WHERE IFNULL(isChild, 0) = 0 AND date IS NOT NULL"
        ).fetchone()
        first = month if row[0] is None else min(int(row[0]) // 100, month)
        return _month(_month_index(first) - MONTHS_BEFORE_FIRST_TRANSACTION)

    def _spent(self, start: int, end: int) -> dict[tuple[int, str], float]:
        """Return the sum of the transactions per month and category.

        This matches the v_transactions_internal_alive view of Actual.
        Transactions of off-budget accounts do not count.
        """
        rows = self._connection.execute(
            """
            SELECT t.date / 100, cm.transferId, SUM(IFNULL(t.amount, 0))
            FROM transactions t
            LEFT JOIN category_mapping cm ON cm.id = t.category
            LEFT JOIN accounts a ON a.id = t.acct
            LEFT JOIN transactions p
              ON IFNULL(t.isChild, 0) = 1 AND p.id = t.parent_id
            WHERE t.date IS NOT NULL AND t.acct IS NOT NULL
              AND (IFNULL(t.isChild, 0) = 0 OR t.parent_id IS NOT NULL)
              AND IFNULL(t.tombstone, 0) = 0
              AND (IFNULL(t.isChild, 0) = 0 OR p.tombstone = 0)
              AND IFNULL(t.isParent, 0) = 0
              AND cm.transferId IS NOT NULL
              AND a.offbudget = 0
              AND t.date >= ? AND t.date <= ?
            GROUP BY 1, 2
            """,
            (start * 100 + 1, end * 100 + 31),
        )
        return {(int(month), category): amount for month, category, amount in rows}

    def _budgets(
        self, budget_type: BudgetType, start: int, end: int
    ) -> dict[tuple[int, str], tuple[float, bool]]:
        table = (
            "zero_budgets" if budget_type is BudgetType.ENVELOPE else "reflect_budgets"
        )
        rows = self._connection.execute(
            f"SELECT month, category, amount, carryover FROM {table}"  # noqa: S608
            " WHERE month >= ? AND month <= ?",
            (start, end),
        )
        return {
            (int(month), category): (amount or 0, bool(carryover))
            for month, category, amount, carryover in rows
        }

    def _categories(self, month: int, budget_type: BudgetType) -> dict[str, Category]:
        cursor = self._connection.cursor()
        cursor.row_factory = sqlite3.Row
        rows = cursor.execute(
            """
            SELECT c.id, c.name, c.is_income, c.hidden OR g.hidden AS hidden,
              g.id AS group_id, g.name AS group_name
            FROM categories c JOIN category_groups g ON g.id = c.cat_group
            WHERE IFNULL(c.tombstone, 0) = 0 AND IFNULL(g.tombstone, 0) = 0
            ORDER BY g.is_income, g.sort_order, c.sort_order, c.id
            """
        ).fetchall()
        start = self._first_month(month)
        months = [
            _month(index)
            for index in range(_month_index(start), _month_index(month) + 1)
        ]
        spent = self._spent(start, month)
        budgets = self._budgets(budget_type, start, month)
        envelope = budget_type is BudgetType.ENVELOPE

        categories = {}
        for row in rows:
            figures = [
                _MonthFigures(
                    *budgets.get((current, row["id"]), (0, False)),
                    spent=spent.get((current, row["id"]), 0),
                )
                for current in months
            ]
            is_income = bool(row["is_income"])
            income_envelope = envelope and is_income
            categories[row["id"]] = Category(
                id=row["id"],
                name=row["name"] or "",
                group_id=row["group_id"],
                group_name=row["group_name"] or "",
                is_income=is_income,
                hidden=bool(row["hidden"]),
                budgeted=None if income_envelope else _amount(figures[-1].budgeted),
                spent=_amount(figures[-1].spent),
                balance=(
                    None
                    if income_envelope
                    else _amount(
                        _leftover(figures, envelope=envelope, is_income=is_income)
                    )
                ),
            )
        return categories

    def _get_month(self, month: date) -> BudgetMonth:
        budget_type = self._budget_type()
        month_number = month.year * 100 + month.month
        return BudgetMonth(
            budget_type=budget_type,
            currency=self._preference("defaultCurrencyCode"),
            accounts=self._accounts(),
            categories=self._categories(month_number, budget_type),
        )

    async def get_month(self, month: date) -> BudgetMonth:
        """Return the accounts and the categories of the budget in a month."""
        async with self._lock:
            return await asyncio.to_thread(self._get_month, month)

    async def async_apply(self, envelopes: list[MessageEnvelope]) -> None:
        """Apply the messages from the server in a thread."""
        async with self._lock:
            await asyncio.to_thread(self.apply, envelopes)
