"""Models for Actual Budget."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

from mashumaro import field_options
from mashumaro.mixins.orjson import DataClassORJSONMixin

if TYPE_CHECKING:
    from decimal import Decimal


class BudgetType(StrEnum):
    """The budgeting method of a budget."""

    # Each category keeps its unspent money for the next months.
    ENVELOPE = "envelope"
    # Each category only keeps its unspent money when rollover is on.
    TRACKING = "tracking"


@dataclass(frozen=True)
class ServerInfo(DataClassORJSONMixin):
    """Public information about the Actual server."""

    name: str
    version: str


@dataclass(frozen=True)
class BudgetFile(DataClassORJSONMixin):
    """A budget file on the Actual server."""

    file_id: str = field(metadata=field_options(alias="fileId"))
    name: str
    # A new group ID means that the file was reset. Sync messages of an old
    # group do not apply to the new file.
    group_id: str | None = field(metadata=field_options(alias="groupId"))
    # The ID of the encryption key, or None if the budget is not encrypted.
    encrypt_key_id: str | None = field(
        default=None, metadata=field_options(alias="encryptKeyId")
    )
    deleted: bool = False

    @property
    def encrypted(self) -> bool:
        """Return if the budget is encrypted."""
        return self.encrypt_key_id is not None


@dataclass(frozen=True)
class Account:
    """An account of a budget."""

    id: str
    name: str
    # An off-budget account, such as a mortgage, has no effect on the budget.
    off_budget: bool
    closed: bool
    balance: Decimal


@dataclass(frozen=True)
class Category:
    """A category of a budget, with its figures for one month.

    Spent is negative for expenses and positive for income. The budgeted
    amount and the balance are None for an income category of an envelope
    budget, because Actual does not budget income there.
    """

    id: str
    name: str
    group_id: str
    group_name: str
    is_income: bool
    hidden: bool
    budgeted: Decimal | None
    spent: Decimal
    balance: Decimal | None


@dataclass(frozen=True)
class BudgetMonth:
    """The accounts and the categories of a budget in one month."""

    budget_type: BudgetType
    # The ISO 4217 code that the user set in Actual, or None.
    currency: str | None
    accounts: dict[str, Account]
    categories: dict[str, Category]
