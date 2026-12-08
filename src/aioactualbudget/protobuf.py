"""The protobuf messages of the Actual sync protocol.

Actual defines them in packages/crdt/src/proto/sync.proto. The protocol only
uses strings, bytes and booleans, so a small codec is enough.
"""

from __future__ import annotations

from dataclasses import dataclass

WIRE_VARINT = 0
WIRE_FIXED64 = 1
WIRE_LENGTH = 2
WIRE_FIXED32 = 5


class ProtobufError(ValueError):
    """The data is not a valid protobuf message."""


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _decode_varint(data: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if pos >= len(data):
            msg = "Truncated varint"
            raise ProtobufError(msg)
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


def _encode_bytes(number: int, value: bytes) -> bytes:
    return (
        _encode_varint(number << 3 | WIRE_LENGTH) + _encode_varint(len(value)) + value
    )


def _fields(data: bytes) -> list[tuple[int, int | bytes]]:
    """Return the field numbers and the values of a message.

    Fields of other wire types than varint and length-delimited are skipped.
    """
    fields: list[tuple[int, int | bytes]] = []
    pos = 0
    while pos < len(data):
        key, pos = _decode_varint(data, pos)
        number, wire_type = key >> 3, key & 0x07
        if wire_type == WIRE_VARINT:
            value, pos = _decode_varint(data, pos)
            fields.append((number, value))
        elif wire_type == WIRE_LENGTH:
            length, pos = _decode_varint(data, pos)
            if pos + length > len(data):
                msg = "Truncated field"
                raise ProtobufError(msg)
            fields.append((number, data[pos : pos + length]))
            pos += length
        elif wire_type == WIRE_FIXED64:
            pos += 8
        elif wire_type == WIRE_FIXED32:
            pos += 4
        else:
            msg = f"Unsupported wire type {wire_type}"
            raise ProtobufError(msg)
    if pos != len(data):
        msg = "Truncated field"
        raise ProtobufError(msg)
    return fields


def _bytes(value: int | bytes) -> bytes:
    if not isinstance(value, bytes):
        msg = "Expected a length-delimited field"
        raise ProtobufError(msg)
    return value


def _str(value: int | bytes) -> str:
    try:
        return _bytes(value).decode()
    except UnicodeDecodeError as err:
        raise ProtobufError(str(err)) from err


@dataclass(frozen=True)
class Message:
    """A change of one column of one row."""

    dataset: str
    row: str
    column: str
    value: str

    @classmethod
    def decode(cls, data: bytes) -> Message:
        """Decode a message."""
        values = {1: "", 2: "", 3: "", 4: ""}
        for number, value in _fields(data):
            if number in values:
                values[number] = _str(value)
        return cls(values[1], values[2], values[3], values[4])

    def encode(self) -> bytes:
        """Encode the message."""
        return b"".join(
            _encode_bytes(number, value.encode())
            for number, value in enumerate(
                (self.dataset, self.row, self.column, self.value), start=1
            )
        )


@dataclass(frozen=True)
class EncryptedData:
    """The AES-GCM encrypted content of a message envelope."""

    iv: bytes
    auth_tag: bytes
    data: bytes

    @classmethod
    def decode(cls, data: bytes) -> EncryptedData:
        """Decode encrypted data."""
        values = {1: b"", 2: b"", 3: b""}
        for number, value in _fields(data):
            if number in values:
                values[number] = _bytes(value)
        return cls(values[1], values[2], values[3])

    def encode(self) -> bytes:
        """Encode the encrypted data."""
        return (
            _encode_bytes(1, self.iv)
            + _encode_bytes(2, self.auth_tag)
            + _encode_bytes(3, self.data)
        )


@dataclass(frozen=True)
class MessageEnvelope:
    """A message with its timestamp."""

    timestamp: str
    is_encrypted: bool
    content: bytes

    @classmethod
    def decode(cls, data: bytes) -> MessageEnvelope:
        """Decode a message envelope."""
        timestamp = ""
        is_encrypted = False
        content = b""
        for number, value in _fields(data):
            if number == 1:
                timestamp = _str(value)
            elif number == 2:
                is_encrypted = bool(value)
            elif number == 3:
                content = _bytes(value)
        return cls(timestamp, is_encrypted, content)

    def encode(self) -> bytes:
        """Encode the message envelope."""
        return (
            _encode_bytes(1, self.timestamp.encode())
            + _encode_varint(2 << 3 | WIRE_VARINT)
            + _encode_varint(int(self.is_encrypted))
            + _encode_bytes(3, self.content)
        )


@dataclass(frozen=True)
class SyncRequest:
    """A request for the messages since a time.

    This client only reads, so it never sends messages.
    """

    file_id: str
    group_id: str
    key_id: str | None
    since: str

    def encode(self) -> bytes:
        """Encode the request."""
        data = _encode_bytes(2, self.file_id.encode()) + _encode_bytes(
            3, self.group_id.encode()
        )
        if self.key_id is not None:
            data += _encode_bytes(5, self.key_id.encode())
        return data + _encode_bytes(6, self.since.encode())


@dataclass(frozen=True)
class SyncResponse:
    """The messages since a time and the merkle trie of the server."""

    messages: list[MessageEnvelope]
    # The JSON of the merkle trie of all messages on the server.
    merkle: str

    @classmethod
    def decode(cls, data: bytes) -> SyncResponse:
        """Decode a response."""
        messages: list[MessageEnvelope] = []
        merkle = ""
        for number, value in _fields(data):
            if number == 1:
                messages.append(MessageEnvelope.decode(_bytes(value)))
            elif number == 2:
                merkle = _str(value)
        return cls(messages, merkle)

    def encode(self) -> bytes:
        """Encode the response, as the Actual server does."""
        return b"".join(
            _encode_bytes(1, message.encode()) for message in self.messages
        ) + _encode_bytes(2, self.merkle.encode())
