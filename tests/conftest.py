"""Asynchronous Python client for Actual Budget."""

from collections.abc import AsyncGenerator

import aiohttp
from aiointercept import aiointercept
import pytest

from aioactualbudget import ActualBudgetClient
from syrupy import SnapshotAssertion

from .const import API_KEY, URL
from .syrupy import ActualBudgetSnapshotExtension


@pytest.fixture(name="snapshot")
def snapshot_assertion(snapshot: SnapshotAssertion) -> SnapshotAssertion:
    """Return snapshot assertion fixture with the Actual Budget extension."""
    return snapshot.use_extension(ActualBudgetSnapshotExtension)


@pytest.fixture
async def client() -> AsyncGenerator[ActualBudgetClient]:
    """Return an Actual Budget client."""
    async with (
        aiohttp.ClientSession() as session,
        ActualBudgetClient(URL, API_KEY, session=session) as actual_client,
    ):
        yield actual_client


@pytest.fixture(name="responses")
async def aiointercept_fixture() -> AsyncGenerator[aiointercept]:
    """Return aiointercept fixture."""
    async with aiointercept(mock_external_urls=True) as mocked_responses:
        yield mocked_responses
