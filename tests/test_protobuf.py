"""Tests for the protobuf messages."""

from __future__ import annotations

import pytest

from aioactualbudget.protobuf import (
    EncryptedData,
    Message,
    MessageEnvelope,
    ProtobufError,
    SyncRequest,
    SyncResponse,
)


def test_message() -> None:
    """Test encoding and decoding a message."""
    message = Message("accounts", "id", "name", "S:Ünïcode " + "x" * 200)
    assert Message.decode(message.encode()) == message


def test_encrypted_data() -> None:
    """Test encoding and decoding encrypted data."""
    data = EncryptedData(iv=b"iv", auth_tag=b"tag", data=b"\x00\xff")
    assert EncryptedData.decode(data.encode()) == data


def test_sync_response() -> None:
    """Test encoding and decoding a sync response."""
    response = SyncResponse(
        messages=[
            MessageEnvelope(
                "2026-12-01T10:00:00.000Z-0000-aaaaaaaaaaaaaaaa", True, b"x"
            ),
            MessageEnvelope(
                "2026-12-01T10:00:01.000Z-0000-aaaaaaaaaaaaaaaa", False, b""
            ),
        ],
        merkle='{"hash":0}',
    )
    assert SyncResponse.decode(response.encode()) == response


def test_sync_request() -> None:
    """Test encoding a sync request."""
    request = SyncRequest(file_id="f", group_id="g", key_id=None, since="s")
    assert request.encode() == b"\x12\x01f\x1a\x01g\x32\x01s"
    request = SyncRequest(file_id="f", group_id="g", key_id="k", since="s")
    assert request.encode() == b"\x12\x01f\x1a\x01g\x2a\x01k\x32\x01s"


def test_unknown_fields() -> None:
    """Test that unknown fields are skipped."""
    data = (
        b"\x28\x01"  # field 5, varint
        b"\x31"
        + b"\x00" * 8  # field 6, fixed64
        + b"\x3d"
        + b"\x00" * 4  # field 7, fixed32
        + b"\x0a\x01a"  # field 1, string
    )
    assert Message.decode(data) == Message("a", "", "", "")
    # A varint over more than one byte.
    assert MessageEnvelope.decode(b"\x10\x81\x01").is_encrypted


@pytest.mark.parametrize(
    "data",
    [
        b"\x0a\x05ab",  # Truncated string
        b"\x0a",  # Truncated length
        b"\x31\x00",  # Truncated fixed64
        b"\x0b",  # Unsupported wire type
        b"\x08\x01",  # A varint for a string field
        b"\x0a\x02\xff\xfe",  # Not UTF-8
    ],
)
def test_invalid(data: bytes) -> None:
    """Test invalid protobuf data."""
    with pytest.raises(ProtobufError):
        Message.decode(data)


def test_invalid_bytes_field() -> None:
    """Test a varint for a bytes field."""
    with pytest.raises(ProtobufError):
        EncryptedData.decode(b"\x08\x01")
