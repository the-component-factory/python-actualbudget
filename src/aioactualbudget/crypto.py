"""Encryption of Actual budgets.

An encrypted budget uses AES-256-GCM. The key comes from the encryption
password and a salt that the server stores.
"""

from __future__ import annotations

import base64
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
import orjson

from .exceptions import ActualBudgetEncryptionError

KEY_ITERATIONS = 10_000


def derive_key(password: str, salt: str) -> bytes:
    """Return the key of an encryption password."""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA512(),
        length=32,
        salt=salt.encode(),
        iterations=KEY_ITERATIONS,
    )
    return kdf.derive(password.encode())


def decrypt(key: bytes, iv: bytes, auth_tag: bytes, data: bytes) -> bytes:
    """Decrypt data and check its authentication tag."""
    try:
        return AESGCM(key).decrypt(iv, data + auth_tag, None)
    except (InvalidTag, ValueError) as err:
        msg = "Unable to decrypt the budget. Is the encryption password correct?"
        raise ActualBudgetEncryptionError(msg) from err


def decrypt_with_meta(key: bytes, data: bytes, meta: dict[str, Any]) -> bytes:
    """Decrypt data with the base64 IV and tag of its metadata."""
    try:
        iv = base64.b64decode(meta["iv"])
        auth_tag = base64.b64decode(meta["authTag"])
    except (KeyError, TypeError, ValueError) as err:
        msg = "The encryption metadata of the budget is not valid"
        raise ActualBudgetEncryptionError(msg) from err
    return decrypt(key, iv, auth_tag, data)


def verify_key(key: bytes, test: str) -> None:
    """Check a key with the test message that the server stores.

    Raise ActualBudgetEncryptionError when the key is wrong.
    """
    try:
        payload = orjson.loads(test)
        value = base64.b64decode(payload["value"])
        meta = payload["meta"]
    except (orjson.JSONDecodeError, KeyError, TypeError, ValueError) as err:
        msg = "The encryption test of the budget is not valid"
        raise ActualBudgetEncryptionError(msg) from err
    decrypt_with_meta(key, value, meta)
