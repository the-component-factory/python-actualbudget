"""Tests for the Actual Budget client."""

from __future__ import annotations

import asyncio
import base64
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp.hdrs import METH_GET, METH_POST
from aiointercept import CallbackResult, aiointercept
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import orjson
import pytest

from aioactualbudget import (
    ActualBudgetAuthenticationError,
    ActualBudgetClient,
    ActualBudgetConnectionError,
    ActualBudgetEncryptionError,
    ActualBudgetError,
    ActualBudgetNotFoundError,
    ActualBudgetResetError,
    BudgetFile,
    crdt,
)
from aioactualbudget.crypto import derive_key
from aioactualbudget.protobuf import Message, MessageEnvelope, SyncRequest, SyncResponse

from . import SNAPSHOT_TIMESTAMP, SYNCED_TIMESTAMP, make_zip
from .const import API_KEY, HEADERS, URL

if TYPE_CHECKING:
    from syrupy import SnapshotAssertion

FILE_ID = "file-1"
GROUP_ID = "group-1"
KEY_ID = "key-1"
FILES = {
    "status": "ok",
    "data": [
        {
            "deleted": 0,
            "fileId": FILE_ID,
            "groupId": GROUP_ID,
            "name": "My Budget",
            "encryptKeyId": None,
            "owner": "user",
            "usersWithAccess": [],
        },
        {
            "deleted": 1,
            "fileId": "file-2",
            "groupId": "group-2",
            "name": "Deleted",
            "encryptKeyId": None,
        },
    ],
}
NEW_MESSAGE = "2026-12-02T10:00:00.000Z-0000-bbbbbbbbbbbbbbbb"
LATE_MESSAGE = "2026-11-20T10:00:00.000Z-0000-cccccccccccccccc"


def envelope(timestamp: str, value: str) -> MessageEnvelope:
    """Return a message that renames the checking account."""
    return MessageEnvelope(
        timestamp,
        False,
        Message("accounts", "checking", "name", value).encode(),
    )


def server_merkle(*timestamps: str) -> str:
    """Return the merkle trie of the server with the snapshot and messages."""
    trie: crdt.TrieNode = {}
    for timestamp in (SNAPSHOT_TIMESTAMP, *timestamps):
        crdt.insert(trie, timestamp)
    return orjson.dumps(trie).decode()


def sync_body(*messages: MessageEnvelope, merkle: str | None = None) -> bytes:
    """Return the body of a sync response."""
    if merkle is None:
        merkle = server_merkle(*(message.timestamp for message in messages))
    return SyncResponse(list(messages), merkle).encode()


def mock_files(responses: aiointercept, files: dict[str, Any] | None = None) -> None:
    """Mock the list of budget files."""
    responses.get(
        f"{URL}/sync/list-user-files",
        body=orjson.dumps(FILES if files is None else files).decode(),
        repeat=True,
    )


async def test_get_info(
    responses: aiointercept, client: ActualBudgetClient, snapshot: SnapshotAssertion
) -> None:
    """Test retrieving the server information."""
    responses.get(
        f"{URL}/info",
        payload={
            "build": {
                "name": "@actual-app/sync-server",
                "description": "actual syncing server",
                "version": "26.12.0",
            }
        },
    )
    assert await client.get_info() == snapshot
    responses.assert_called_once_with(f"{URL}/info", METH_GET, headers=HEADERS)


async def test_get_budget_files(
    responses: aiointercept, client: ActualBudgetClient, snapshot: SnapshotAssertion
) -> None:
    """Test retrieving the budget files."""
    mock_files(responses)
    files = await client.get_budget_files()
    assert files == snapshot
    assert not files[0].encrypted


async def test_get_budget_file_not_found(
    responses: aiointercept, client: ActualBudgetClient
) -> None:
    """Test retrieving a budget file that does not exist."""
    mock_files(responses)
    with pytest.raises(ActualBudgetNotFoundError):
        await client.get_budget_file("file-2")


async def test_download_budget(
    responses: aiointercept, client: ActualBudgetClient
) -> None:
    """Test downloading a budget and syncing it."""
    mock_files(responses)
    responses.get(f"{URL}/sync/download-user-file", body=make_zip())
    responses.post(f"{URL}/sync/sync", body=sync_body(envelope(NEW_MESSAGE, "S:Main")))
    budget = await client.download_budget(FILE_ID)
    month = await budget.get_month(date(2026, 12, 1))
    assert month.accounts["checking"].name == "Main"
    assert month.accounts["checking"].balance == Decimal("9750.00")
    responses.assert_called_with(
        f"{URL}/sync/download-user-file",
        METH_GET,
        headers={**HEADERS, "X-ACTUAL-FILE-ID": FILE_ID},
    )
    responses.assert_called_with(
        f"{URL}/sync/sync",
        METH_POST,
        headers={**HEADERS, "Content-Type": "application/actual-sync"},
        data=SyncRequest(FILE_ID, GROUP_ID, None, SYNCED_TIMESTAMP).encode(),
    )
    budget.close()


async def test_sync_late_messages(
    responses: aiointercept, client: ActualBudgetClient
) -> None:
    """Test that the merkle trie finds the late messages of offline clients."""
    mock_files(responses)
    responses.get(f"{URL}/sync/download-user-file", body=make_zip())
    responses.post(
        f"{URL}/sync/sync",
        body=sync_body(merkle=server_merkle()),
    )
    budget = await client.download_budget(FILE_ID)

    merkle = server_merkle(NEW_MESSAGE, LATE_MESSAGE)
    requests: list[str] = []

    async def sync(_url: object, **kwargs: Any) -> CallbackResult:
        since = kwargs["data"][-46:].decode()
        requests.append(since)
        # The first request asks for the messages after the last sync. The
        # late message is older, so only the merkle trie shows that it is
        # missing.
        if len(requests) == 1:
            return CallbackResult(
                body=sync_body(envelope(NEW_MESSAGE, "S:New"), merkle=merkle)
            )
        return CallbackResult(
            body=sync_body(
                envelope(LATE_MESSAGE, "S:Late"),
                envelope(NEW_MESSAGE, "S:New"),
                merkle=merkle,
            )
        )

    responses.post(f"{URL}/sync/sync", callback=sync, repeat=True)
    await client.sync_budget(budget)
    assert requests[0] == SYNCED_TIMESTAMP
    assert requests[1] < LATE_MESSAGE
    month = await budget.get_month(date(2026, 12, 1))
    # The late message is older than the new message, so it is not applied.
    assert month.accounts["checking"].name == "New"
    assert budget.last_synced_timestamp == NEW_MESSAGE
    budget.close()


async def test_sync_without_sync_time(
    responses: aiointercept, client: ActualBudgetClient
) -> None:
    """Test syncing a budget that has no sync time."""
    mock_files(responses)
    responses.get(f"{URL}/sync/download-user-file", body=make_zip(metadata={}))
    responses.post(f"{URL}/sync/sync", body=sync_body())
    budget = await client.download_budget(FILE_ID)
    assert budget.last_synced_timestamp is None
    budget.close()


async def test_sync_out_of_sync(
    responses: aiointercept, client: ActualBudgetClient
) -> None:
    """Test a budget that never matches the server."""
    mock_files(responses)
    responses.get(f"{URL}/sync/download-user-file", body=make_zip())
    responses.post(
        f"{URL}/sync/sync",
        body=sync_body(merkle=server_merkle(LATE_MESSAGE)),
        repeat=True,
    )
    with pytest.raises(ActualBudgetError, match="does not match"):
        await client.download_budget(FILE_ID)


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (b"\x0b", ActualBudgetError),
        (SyncResponse([], "not json").encode(), ActualBudgetError),
    ],
    ids=["protobuf", "merkle"],
)
async def test_sync_invalid_response(
    responses: aiointercept,
    client: ActualBudgetClient,
    body: bytes,
    error: type[Exception],
) -> None:
    """Test an invalid sync response."""
    mock_files(responses)
    responses.get(f"{URL}/sync/download-user-file", body=make_zip())
    responses.post(f"{URL}/sync/sync", body=body)
    with pytest.raises(error):
        await client.download_budget(FILE_ID)


async def test_sync_reset(responses: aiointercept, client: ActualBudgetClient) -> None:
    """Test syncing a budget that was reset on the server."""
    mock_files(responses)
    responses.get(f"{URL}/sync/download-user-file", body=make_zip())
    responses.post(f"{URL}/sync/sync", status=400, body="file-has-reset")
    with pytest.raises(ActualBudgetResetError):
        await client.download_budget(FILE_ID)


async def test_sync_without_group(
    responses: aiointercept, client: ActualBudgetClient
) -> None:
    """Test syncing a budget file that waits for an upload."""
    files = orjson.loads(orjson.dumps(FILES))
    files["data"][0]["groupId"] = None
    mock_files(responses, files)
    responses.get(f"{URL}/sync/download-user-file", body=make_zip())
    with pytest.raises(ActualBudgetResetError):
        await client.download_budget(FILE_ID)


def encrypted_files() -> dict[str, Any]:
    """Return the budget files with an encrypted budget."""
    files: dict[str, Any] = orjson.loads(orjson.dumps(FILES))
    files["data"][0]["encryptKeyId"] = KEY_ID
    return files


def encrypt(key: bytes, data: bytes) -> tuple[bytes, dict[str, str]]:
    """Encrypt data as Actual does and return it with its metadata."""
    iv = b"1" * 12
    encrypted = AESGCM(key).encrypt(iv, data, None)
    return encrypted[:-16], {
        "keyId": KEY_ID,
        "algorithm": "aes-256-gcm",
        "iv": base64.b64encode(iv).decode(),
        "authTag": base64.b64encode(encrypted[-16:]).decode(),
    }


def mock_key(responses: aiointercept, key: bytes, salt: str = "salt") -> None:
    """Mock the encryption key of the budget."""
    value, meta = encrypt(key, b"test")
    test = orjson.dumps(
        {"value": base64.b64encode(value).decode(), "meta": meta}
    ).decode()
    responses.post(
        f"{URL}/sync/user-get-key",
        payload={"status": "ok", "data": {"id": KEY_ID, "salt": salt, "test": test}},
    )


async def test_download_encrypted_budget(
    responses: aiointercept, client: ActualBudgetClient
) -> None:
    """Test downloading an encrypted budget."""
    key = derive_key("password", "salt")
    mock_files(responses, encrypted_files())
    mock_key(responses, key)
    data, meta = encrypt(key, make_zip())
    responses.get(f"{URL}/sync/download-user-file", body=data)
    responses.get(
        f"{URL}/sync/get-user-file-info",
        payload={"status": "ok", "data": {"fileId": FILE_ID, "encryptMeta": meta}},
    )
    responses.post(f"{URL}/sync/sync", body=sync_body())
    budget = await client.download_budget(FILE_ID, "password")
    assert budget.file.encrypted
    responses.assert_called_with(
        f"{URL}/sync/user-get-key",
        METH_POST,
        headers={**HEADERS, "X-ACTUAL-FILE-ID": FILE_ID},
        json={"fileId": FILE_ID, "token": API_KEY},
    )
    responses.assert_called_with(
        f"{URL}/sync/sync",
        METH_POST,
        headers={**HEADERS, "Content-Type": "application/actual-sync"},
        data=SyncRequest(FILE_ID, GROUP_ID, KEY_ID, SYNCED_TIMESTAMP).encode(),
    )
    budget.close()


async def test_download_encrypted_budget_without_password(
    responses: aiointercept, client: ActualBudgetClient
) -> None:
    """Test downloading an encrypted budget without the password."""
    mock_files(responses, encrypted_files())
    with pytest.raises(ActualBudgetEncryptionError):
        await client.download_budget(FILE_ID)


async def test_wrong_encryption_password(
    responses: aiointercept, client: ActualBudgetClient
) -> None:
    """Test a wrong encryption password."""
    mock_files(responses, encrypted_files())
    mock_key(responses, derive_key("password", "salt"))
    with pytest.raises(ActualBudgetEncryptionError):
        await client.download_budget(FILE_ID, "wrong")


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({"status": "ok"}, ActualBudgetError),
        (
            {"status": "ok", "data": {"salt": None, "test": None}},
            ActualBudgetEncryptionError,
        ),
    ],
    ids=["invalid", "no_key"],
)
async def test_invalid_encryption_key(
    responses: aiointercept,
    client: ActualBudgetClient,
    payload: dict[str, Any],
    error: type[Exception],
) -> None:
    """Test an invalid encryption key response."""
    mock_files(responses, encrypted_files())
    responses.post(f"{URL}/sync/user-get-key", payload=payload)
    with pytest.raises(error):
        await client.download_budget(FILE_ID, "password")


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({"status": "ok"}, ActualBudgetError),
        ({"status": "ok", "data": {"encryptMeta": None}}, ActualBudgetEncryptionError),
    ],
    ids=["invalid", "no_meta"],
)
async def test_invalid_file_info(
    responses: aiointercept,
    client: ActualBudgetClient,
    payload: dict[str, Any],
    error: type[Exception],
) -> None:
    """Test an invalid file information response."""
    mock_files(responses, encrypted_files())
    mock_key(responses, derive_key("password", "salt"))
    responses.get(f"{URL}/sync/download-user-file", body=b"data")
    responses.get(f"{URL}/sync/get-user-file-info", payload=payload)
    with pytest.raises(error):
        await client.download_budget(FILE_ID, "password")


@pytest.mark.parametrize(
    ("status", "kwargs", "error"),
    [
        (
            401,
            {"payload": {"status": "error", "reason": "unauthorized"}},
            ActualBudgetAuthenticationError,
        ),
        (403, {"body": "file-access-not-allowed"}, ActualBudgetNotFoundError),
        (
            400,
            {"payload": {"status": "error", "reason": "file-not-found"}},
            ActualBudgetNotFoundError,
        ),
        (400, {"body": "file-has-new-key"}, ActualBudgetResetError),
        (
            500,
            {"payload": {"status": "error", "reason": "internal-error"}},
            ActualBudgetError,
        ),
        (500, {"body": '["unexpected"]'}, ActualBudgetError),
        (200, {"body": "not json"}, ActualBudgetError),
        (200, {"body": "[]"}, ActualBudgetError),
        (200, {"payload": {"status": "ok"}}, ActualBudgetError),
        (
            200,
            {"payload": {"status": "ok", "data": [{"fileId": 1}]}},
            ActualBudgetError,
        ),
    ],
)
async def test_errors(
    responses: aiointercept,
    client: ActualBudgetClient,
    status: int,
    kwargs: dict[str, Any],
    error: type[Exception],
) -> None:
    """Test that failed requests raise the right error."""
    responses.get(f"{URL}/sync/list-user-files", status=status, **kwargs)
    with pytest.raises(error):
        await client.get_budget_files()


async def test_invalid_info(
    responses: aiointercept, client: ActualBudgetClient
) -> None:
    """Test invalid server information."""
    responses.get(f"{URL}/info", payload={"build": {}})
    with pytest.raises(ActualBudgetError):
        await client.get_info()


async def test_connection_error(
    responses: aiointercept, client: ActualBudgetClient
) -> None:
    """Test that a connection error raises ActualBudgetConnectionError."""
    responses.get(f"{URL}/info", exception=True)
    with pytest.raises(ActualBudgetConnectionError):
        await client.get_info()


async def test_timeout(responses: aiointercept) -> None:
    """Test that a timeout raises ActualBudgetConnectionError."""

    async def slow_response(*_args: object, **_kwargs: object) -> CallbackResult:
        await asyncio.sleep(1)
        return CallbackResult(body="{}")

    responses.get(f"{URL}/info", callback=slow_response)
    async with (
        aiohttp.ClientSession() as session,
        ActualBudgetClient(URL, API_KEY, session=session, request_timeout=0) as client,
    ):
        with pytest.raises(ActualBudgetConnectionError):
            await client.get_info()


async def test_url_with_path(responses: aiointercept) -> None:
    """Test an Actual server behind a reverse proxy path."""
    responses.get(
        f"{URL}/actual/info", payload={"build": {"name": "a", "version": "1"}}
    )
    async with ActualBudgetClient(f"{URL}/actual/", API_KEY) as client:
        assert (await client.get_info()).version == "1"
    assert client.session is not None
    assert client.session.closed


def test_budget_file_encrypted() -> None:
    """Test the encrypted property."""
    assert BudgetFile(file_id="f", name="n", group_id="g", encrypt_key_id="k").encrypted
