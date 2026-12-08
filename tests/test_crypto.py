"""Tests for the encryption of budgets."""

from __future__ import annotations

import base64

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import orjson
import pytest

from aioactualbudget import ActualBudgetEncryptionError
from aioactualbudget.crypto import decrypt_with_meta, derive_key, verify_key

IV = b"0" * 12


def make_test(key: bytes) -> str:
    """Return a test message as the Actual server stores it."""
    encrypted = AESGCM(key).encrypt(IV, b"test message", None)
    return orjson.dumps(
        {
            "value": base64.b64encode(encrypted[:-16]).decode(),
            "meta": {
                "keyId": "key",
                "algorithm": "aes-256-gcm",
                "iv": base64.b64encode(IV).decode(),
                "authTag": base64.b64encode(encrypted[-16:]).decode(),
            },
        }
    ).decode()


def test_derive_key() -> None:
    """Test the key of a password."""
    key = derive_key("password", "salt")
    assert len(key) == 32
    assert key != derive_key("password", "other salt")


def test_verify_key() -> None:
    """Test checking a key with the test message."""
    key = derive_key("password", "salt")
    test = make_test(key)
    verify_key(key, test)
    with pytest.raises(ActualBudgetEncryptionError):
        verify_key(derive_key("wrong", "salt"), test)


@pytest.mark.parametrize(
    "test",
    ["not json", "{}", '{"value": "!", "meta": {}}', '{"value": "", "meta": {}}'],
)
def test_invalid_test(test: str) -> None:
    """Test an invalid test message."""
    with pytest.raises(ActualBudgetEncryptionError):
        verify_key(derive_key("password", "salt"), test)


def test_invalid_meta() -> None:
    """Test invalid encryption metadata."""
    with pytest.raises(ActualBudgetEncryptionError):
        decrypt_with_meta(derive_key("password", "salt"), b"", {"iv": None})
