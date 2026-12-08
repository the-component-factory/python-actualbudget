"""Asynchronous Python client for Actual Budget."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from http import HTTPStatus
import time
from typing import TYPE_CHECKING, Any, Self

from aiohttp import ClientError, ClientSession
from aiohttp.hdrs import METH_GET, METH_POST
from mashumaro.exceptions import InvalidFieldValue, MissingField
import orjson
from yarl import URL

from . import crdt
from .budget import Budget
from .crypto import decrypt_with_meta, derive_key, verify_key
from .exceptions import (
    ActualBudgetAuthenticationError,
    ActualBudgetConnectionError,
    ActualBudgetEncryptionError,
    ActualBudgetError,
    ActualBudgetNotFoundError,
    ActualBudgetResetError,
)
from .models import BudgetFile, ServerInfo
from .protobuf import ProtobufError, SyncRequest, SyncResponse

if TYPE_CHECKING:
    from collections.abc import Mapping

VERSION = "1"

# Actual syncs from 5 minutes ago when a budget has no sync time.
DEFAULT_SYNC_WINDOW = 5 * 60 * 1000
# Actual stops a sync after this many rounds, or after 10 rounds that end at
# the same time.
MAX_SYNC_ROUNDS = 100
MAX_SAME_DIFF_ROUNDS = 10

NOT_FOUND_ERRORS = frozenset(
    {"file-not-found", "User or file not found", "file-access-not-allowed"}
)
RESET_ERRORS = frozenset({"file-has-reset", "file-has-new-key"})


@dataclass
class ActualBudgetClient:
    """Main class for handling connections with an Actual server.

    The URL is the address of the Actual server, for example
    http://192.168.1.2:5006. The API key is a budget API key of Actual 26.12.0
    or newer.
    """

    url: URL | str
    api_key: str
    session: ClientSession | None = None
    request_timeout: int = 60
    _close_session: bool = False

    async def _request(
        self,
        path: str,
        *,
        method: str = METH_GET,
        file_id: str | None = None,
        json: dict[str, Any] | None = None,
        data: bytes | None = None,
    ) -> bytes:
        """Handle a request to the Actual server and return the body."""
        url = URL(self.url)
        url = url.with_path(f"{url.path.rstrip('/')}/{path}")
        if self.session is None:
            self.session = ClientSession()
            self._close_session = True

        headers = {
            "User-Agent": f"python-actualbudget/{VERSION}",
            "X-ACTUAL-TOKEN": self.api_key,
        }
        if file_id is not None:
            headers["X-ACTUAL-FILE-ID"] = file_id
        if data is not None:
            headers["Content-Type"] = "application/actual-sync"

        try:
            async with asyncio.timeout(self.request_timeout):
                response = await self.session.request(
                    method, url, headers=headers, json=json, data=data
                )
                body = await response.read()
        except TimeoutError as err:
            msg = f"Timeout occurred while connecting to {url}"
            raise ActualBudgetConnectionError(msg) from err
        except ClientError as err:
            msg = f"Error occurred while communicating with {url}: {err}"
            raise ActualBudgetConnectionError(msg) from err

        if response.status < HTTPStatus.BAD_REQUEST:
            return body

        reason = body.decode(errors="replace")
        try:
            payload = orjson.loads(body)
        except orjson.JSONDecodeError:
            pass
        else:
            if isinstance(payload, dict):
                reason = str(payload.get("reason", reason))
        msg = f"Request to {url} failed (status {response.status}): {reason}"
        if response.status == HTTPStatus.UNAUTHORIZED:
            raise ActualBudgetAuthenticationError(msg)
        if reason in NOT_FOUND_ERRORS:
            raise ActualBudgetNotFoundError(msg)
        if reason in RESET_ERRORS:
            raise ActualBudgetResetError(msg)
        raise ActualBudgetError(msg)

    async def _request_json(
        self,
        path: str,
        *,
        method: str = METH_GET,
        file_id: str | None = None,
        json: dict[str, Any] | None = None,
    ) -> Any:
        """Return the data of a JSON response."""
        body = await self._request(path, method=method, file_id=file_id, json=json)
        try:
            payload = orjson.loads(body)
        except orjson.JSONDecodeError as err:
            msg = f"Unexpected response from the Actual server: {body[:100]!r}"
            raise ActualBudgetError(msg) from err
        if not isinstance(payload, dict):
            msg = f"Unexpected response from the Actual server: {payload}"
            raise ActualBudgetError(msg)
        return payload

    async def get_info(self) -> ServerInfo:
        """Return the name and the version of the Actual server."""
        payload = await self._request_json("info")
        try:
            return ServerInfo.from_dict(payload["build"])
        except (KeyError, TypeError, MissingField, InvalidFieldValue) as err:
            msg = f"Unable to parse the server information: {err}"
            raise ActualBudgetError(msg) from err

    async def get_budget_files(self) -> list[BudgetFile]:
        """Return the budget files that the API key has access to."""
        payload = await self._request_json("sync/list-user-files")
        try:
            files = [BudgetFile.from_dict(item) for item in payload["data"]]
        except (KeyError, TypeError, MissingField, InvalidFieldValue) as err:
            msg = f"Unable to parse the budget files: {err}"
            raise ActualBudgetError(msg) from err
        return [file for file in files if not file.deleted]

    async def get_budget_file(self, file_id: str) -> BudgetFile:
        """Return a budget file."""
        for file in await self.get_budget_files():
            if file.file_id == file_id:
                return file
        msg = f"The budget file {file_id} does not exist"
        raise ActualBudgetNotFoundError(msg)

    async def get_encryption_key(
        self, file: BudgetFile, encryption_password: str
    ) -> bytes:
        """Return the key of an encrypted budget.

        Raise ActualBudgetEncryptionError when the password is wrong.
        """
        payload = await self._request_json(
            "sync/user-get-key",
            method=METH_POST,
            file_id=file.file_id,
            json={"fileId": file.file_id, "token": self.api_key},
        )
        try:
            salt = payload["data"]["salt"]
            test = payload["data"]["test"]
        except (KeyError, TypeError) as err:
            msg = f"Unable to parse the encryption key: {err}"
            raise ActualBudgetError(msg) from err
        if not isinstance(salt, str) or not isinstance(test, str):
            msg = "The Actual server has no encryption key for the budget"
            raise ActualBudgetEncryptionError(msg)
        key = await asyncio.to_thread(derive_key, encryption_password, salt)
        verify_key(key, test)
        return key

    async def download_budget(
        self, file_id: str, encryption_password: str | None = None
    ) -> Budget:
        """Download a budget and apply the changes since its upload."""
        file = await self.get_budget_file(file_id)
        key = None
        if file.encrypted:
            if encryption_password is None:
                msg = "The budget is encrypted, but no encryption password is set"
                raise ActualBudgetEncryptionError(msg)
            key = await self.get_encryption_key(file, encryption_password)
        data = await self._request("sync/download-user-file", file_id=file_id)
        if key is not None:
            info = await self._request_json("sync/get-user-file-info", file_id=file_id)
            try:
                meta = info["data"]["encryptMeta"]
            except (KeyError, TypeError) as err:
                msg = f"Unable to parse the budget file information: {err}"
                raise ActualBudgetError(msg) from err
            if not isinstance(meta, dict):
                msg = "The budget file has no encryption metadata"
                raise ActualBudgetEncryptionError(msg)
            data = decrypt_with_meta(key, data, meta)
        budget = await asyncio.to_thread(Budget.from_zip, file, data, key)
        try:
            await self.sync_budget(budget)
        except ActualBudgetError:
            budget.close()
            raise
        return budget

    async def _sync(self, file: BudgetFile, since: str) -> SyncResponse:
        if file.group_id is None:
            msg = "The budget file was reset and has no group"
            raise ActualBudgetResetError(msg)
        request = SyncRequest(
            file_id=file.file_id,
            group_id=file.group_id,
            key_id=file.encrypt_key_id,
            since=since,
        )
        body = await self._request("sync/sync", method=METH_POST, data=request.encode())
        try:
            return SyncResponse.decode(body)
        except ProtobufError as err:
            msg = f"Unable to decode the sync response: {err}"
            raise ActualBudgetError(msg) from err

    async def sync_budget(self, budget: Budget) -> None:
        """Apply the changes on the server to a budget.

        This compares the merkle tries of the budget and the server, as
        Actual does, so that it also gets the late messages of clients that
        were offline.

        Raise ActualBudgetResetError when the budget was reset on the server.
        Download the budget again in that case.
        """
        since = budget.last_synced_timestamp or crdt.make_timestamp(
            int(time.time() * 1000) - DEFAULT_SYNC_WINDOW
        )
        previous_diff = None
        for round_number in range(MAX_SYNC_ROUNDS):
            response = await self._sync(budget.file, since)
            await budget.async_apply(response.messages)
            try:
                server_merkle: Mapping[str, Any] = orjson.loads(response.merkle)
            except orjson.JSONDecodeError as err:
                msg = f"Unable to parse the merkle trie of the server: {err}"
                raise ActualBudgetError(msg) from err
            diff = crdt.diff(dict(server_merkle), budget.merkle)
            if diff is None:
                return
            if round_number >= MAX_SAME_DIFF_ROUNDS and diff == previous_diff:
                break
            previous_diff = diff
            since = crdt.make_timestamp(diff)
        msg = "The budget does not match the server after syncing"
        raise ActualBudgetError(msg)

    async def close(self) -> None:
        """Close open client session."""
        if self.session and self._close_session:
            await self.session.close()

    async def __aenter__(self) -> Self:
        """Async enter."""
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        """Async exit."""
        await self.close()
