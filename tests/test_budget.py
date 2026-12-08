"""Tests for the budget database and the budget formulas."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import sqlite3
from typing import TYPE_CHECKING

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import orjson
import pytest

from aioactualbudget import (
    ActualBudgetEncryptionError,
    ActualBudgetError,
    Budget,
    BudgetFile,
    BudgetType,
)
from aioactualbudget.crypto import derive_key
from aioactualbudget.protobuf import EncryptedData, Message, MessageEnvelope

from . import SNAPSHOT_TIMESTAMP, make_database, make_zip

if TYPE_CHECKING:
    from collections.abc import Generator

    from syrupy import SnapshotAssertion

FILE = BudgetFile(file_id="file", name="My Budget", group_id="group")
DECEMBER = date(2026, 12, 9)


def envelope(
    timestamp: str, dataset: str, row: str, column: str, value: str
) -> MessageEnvelope:
    """Return an unencrypted message envelope."""
    return MessageEnvelope(
        timestamp=timestamp,
        is_encrypted=False,
        content=Message(dataset, row, column, value).encode(),
    )


def ts(second: int, node: str = "bbbbbbbbbbbbbbbb") -> str:
    """Return a timestamp after the snapshot."""
    return f"2026-12-02T10:00:{second:02d}.000Z-0000-{node}"


OPENED: list[Budget] = []


@pytest.fixture(autouse=True)
def close_budgets() -> Generator[None]:
    """Close the budgets of a test."""
    yield
    while OPENED:
        OPENED.pop().close()


def load(
    database: bytes | None = None,
    metadata: dict[str, object] | None = None,
    key: bytes | None = None,
) -> Budget:
    """Load a budget from a zip file."""
    budget = Budget.from_zip(FILE, make_zip(database, metadata), key)
    OPENED.append(budget)
    return budget


def database_with(sql: str, *params: object) -> bytes:
    """Return the test database after a change."""
    connection = sqlite3.connect(":memory:")
    connection.deserialize(make_database())
    connection.execute(sql, params)
    connection.commit()
    data = connection.serialize()
    connection.close()
    return data


async def test_envelope_month(snapshot: SnapshotAssertion) -> None:
    """Test the figures of an envelope budget."""
    budget = load()
    month = await budget.get_month(DECEMBER)
    assert month == snapshot
    assert month.budget_type is BudgetType.ENVELOPE
    assert month.currency == "EUR"
    assert list(month.accounts) == ["checking", "savings", "mortgage"]
    assert month.accounts["checking"].balance == Decimal(9750)
    assert month.accounts["savings"].closed
    assert month.accounts["mortgage"].off_budget
    assert month.accounts["mortgage"].balance == Decimal(-198800)

    categories = month.categories
    assert "removed" not in categories
    # The split and the merged category count, the off-budget account not.
    assert categories["food"].spent == Decimal(-160)
    assert categories["food"].budgeted == Decimal(250)
    # A negative balance without rollover does not carry to the next month.
    assert categories["food"].balance == Decimal(90)
    # A negative balance with rollover carries to the next month.
    assert categories["general"].balance == Decimal(150)
    assert categories["bills"].balance == Decimal(10)
    assert categories["bills"].budgeted == Decimal(0)
    assert categories["gifts"].hidden
    assert categories["holiday"].hidden
    assert not categories["food"].hidden
    assert categories["income"].budgeted is None
    assert categories["income"].balance is None
    assert categories["income"].spent == Decimal(3100)


@pytest.mark.parametrize("budget_type", ["tracking", "report"])
async def test_tracking_month(budget_type: str, snapshot: SnapshotAssertion) -> None:
    """Test the figures of a tracking budget."""
    budget = load(make_database(budget_type=budget_type))
    month = await budget.get_month(DECEMBER)
    assert month == snapshot
    assert month.budget_type is BudgetType.TRACKING
    categories = month.categories
    assert categories["food"].balance == Decimal(90)
    assert categories["general"].balance == Decimal(50)
    assert categories["bills"].balance == Decimal(0)
    assert categories["income"].budgeted == Decimal(3000)
    assert categories["income"].balance == Decimal(-100)


@pytest.mark.parametrize("budget_type", ["rollover", "unknown"])
async def test_envelope_budget_types(budget_type: str) -> None:
    """Test the legacy envelope type and an unknown type."""
    budget = load(make_database(budget_type=budget_type))
    assert (await budget.get_month(DECEMBER)).budget_type is BudgetType.ENVELOPE


async def test_old_schema() -> None:
    """Test a budget file without the preferences table."""
    budget = load(make_database(with_preferences=False))
    month = await budget.get_month(DECEMBER)
    assert month.budget_type is BudgetType.ENVELOPE
    assert month.currency is None


async def test_month_before_first_transaction() -> None:
    """Test a month before the first transaction."""
    budget = load()
    month = await budget.get_month(date(2026, 1, 1))
    assert month.categories["food"].spent == Decimal(0)
    assert month.categories["food"].balance == Decimal(0)


async def test_empty_budget() -> None:
    """Test a budget without transactions."""
    budget = load(database_with("DELETE FROM transactions"))
    month = await budget.get_month(DECEMBER)
    assert month.accounts["checking"].balance == Decimal(0)
    # The budget starts 3 months before the month, so the budgets of
    # September and October count.
    assert month.categories["food"].balance == Decimal(850)


async def test_apply_messages() -> None:
    """Test applying the messages of other clients."""
    budget = load()
    assert (
        budget.last_synced_timestamp == "2026-12-01T10:00:00.000Z-0001-aaaaaaaaaaaaaaaa"
    )
    await budget.async_apply(
        [
            # A new account.
            envelope(ts(1), "accounts", "cash", "name", "S:Cash"),
            envelope(ts(2), "accounts", "cash", "offbudget", "N:0"),
            envelope(ts(3), "accounts", "cash", "closed", "N:0"),
            envelope(ts(4), "accounts", "cash", "tombstone", "N:0"),
            envelope(ts(5), "transactions", "cash1", "acct", "S:cash"),
            envelope(ts(6), "transactions", "cash1", "amount", "N:1234"),
            envelope(ts(7), "transactions", "cash1", "date", "N:20261202"),
            envelope(ts(8), "transactions", "cash1", "category", "S:food"),
            # A changed budget amount and a renamed category.
            envelope(ts(9), "zero_budgets", "202612-food", "amount", "N:30000"),
            envelope(ts(10), "categories", "food", "name", "S:Groceries"),
            # A cleared value.
            envelope(ts(11), "categories", "bills", "hidden", "0:"),
        ]
    )
    month = await budget.get_month(DECEMBER)
    assert month.accounts["cash"].balance == Decimal("12.34")
    assert month.categories["food"].name == "Groceries"
    assert month.categories["food"].budgeted == Decimal(300)
    assert month.categories["food"].spent == Decimal("-147.66")
    assert budget.last_synced_timestamp == ts(11)
    assert budget.merkle["hash"] != 0


async def test_apply_old_and_duplicate_messages() -> None:
    """Test that old and known messages do not change the budget."""
    newer = ts(30)
    budget = load(
        make_database(
            messages=[
                (SNAPSHOT_TIMESTAMP, "accounts", "checking", "name", "S:Checking"),
                (newer, "accounts", "savings", "name", "S:Savings"),
            ]
        ),
        metadata={"lastSyncedTimestamp": newer},
    )
    merkle = orjson.loads(orjson.dumps(budget.merkle))
    await budget.async_apply(
        [
            # Already applied.
            envelope(SNAPSHOT_TIMESTAMP, "accounts", "checking", "name", "S:Checking"),
            # Older than the applied message of the cell.
            envelope(ts(1), "accounts", "savings", "name", "S:Old name"),
        ]
    )
    month = await budget.get_month(DECEMBER)
    assert month.accounts["savings"].name == "Savings"
    # The old message goes into the merkle trie, the known message not.
    assert budget.merkle != merkle
    # A later sync time stays.
    assert budget.last_synced_timestamp == newer


async def test_apply_unknown_schema() -> None:
    """Test messages for tables and columns of newer Actual versions."""
    budget = load()
    await budget.async_apply(
        [
            envelope(ts(1), "new_table", "row", "value", "S:new"),
            envelope(ts(2), "accounts", "checking", "new_column", "N:1.5"),
            envelope(ts(3), "accounts", "checking", "name", "X:unknown format"),
            envelope(ts(4), "accounts", "checking", "name", "N16:12"),
            envelope(ts(5), "prefs", "budgetName", "value", "S:Ignored"),
            envelope(ts(6), "spreadsheet_cells", "cell", "expr", "S:1"),
            envelope(ts(7), "accounts; DROP TABLE accounts", "checking", "name", "S:x"),
            envelope(ts(8), "accounts", "checking", 'name" = 1; --', "S:x"),
        ]
    )
    month = await budget.get_month(DECEMBER)
    assert month.accounts["checking"].name == "Checking"
    connection = budget._connection  # pylint: disable=protected-access
    assert connection.execute("SELECT value FROM new_table").fetchall() == [("new",)]
    assert connection.execute(
        "SELECT new_column FROM accounts WHERE id = 'checking'"
    ).fetchall() == [(1.5,)]
    assert connection.execute("SELECT COUNT(*) FROM messages_crdt").fetchone() == (9,)


async def test_apply_nothing() -> None:
    """Test applying no messages."""
    budget = load()
    merkle = budget.merkle
    await budget.async_apply([])
    assert budget.merkle is merkle


async def test_apply_encrypted_messages() -> None:
    """Test applying encrypted messages."""
    key = derive_key("password", "salt")
    budget = load(key=key)
    iv = b"0" * 12
    encrypted = AESGCM(key).encrypt(
        iv, Message("accounts", "checking", "name", "S:Main").encode(), None
    )
    content = EncryptedData(
        iv=iv, auth_tag=encrypted[-16:], data=encrypted[:-16]
    ).encode()
    await budget.async_apply([MessageEnvelope(ts(1), True, content)])
    month = await budget.get_month(DECEMBER)
    assert month.accounts["checking"].name == "Main"


async def test_encrypted_message_without_key() -> None:
    """Test an encrypted message for a budget without a key."""
    budget = load()
    with pytest.raises(ActualBudgetEncryptionError):
        await budget.async_apply([MessageEnvelope(ts(1), True, b"")])


@pytest.mark.parametrize(
    ("is_encrypted", "content"),
    [(False, b"\x0a\x05ab"), (True, b"\x0a\x05ab")],
    ids=["message", "encrypted_data"],
)
async def test_invalid_messages(is_encrypted: bool, content: bytes) -> None:  # noqa: FBT001
    """Test messages that are not valid protobuf."""
    budget = load(key=derive_key("password", "salt"))
    with pytest.raises(ActualBudgetError):
        await budget.async_apply([MessageEnvelope(ts(1), is_encrypted, content)])


@pytest.mark.parametrize(
    "clock",
    [None, "not json", orjson.dumps({"timestamp": SNAPSHOT_TIMESTAMP}).decode()],
    ids=["no_clock", "invalid_clock", "no_merkle"],
)
def test_missing_clock(clock: str | None) -> None:
    """Test a budget without a valid clock."""
    budget = load(database_with("UPDATE messages_clock SET clock = ?", clock), {})
    assert budget.merkle == {}
    assert budget.last_synced_timestamp is None


def test_missing_tables() -> None:
    """Test a budget without the tables that the client needs."""
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE accounts (id TEXT PRIMARY KEY)")
    budget = load(connection.serialize())
    connection.close()
    assert budget.merkle == {}


@pytest.mark.parametrize(
    "data",
    [b"not a zip", make_zip(b"not a database")],
    ids=["zip", "database"],
)
def test_invalid_file(data: bytes) -> None:
    """Test an invalid budget file."""
    with pytest.raises(ActualBudgetError):
        Budget.from_zip(FILE, data, None)
