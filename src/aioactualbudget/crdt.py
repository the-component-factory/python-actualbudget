"""The timestamps and the merkle trie of the Actual sync protocol.

This follows packages/crdt/src/crdt in the Actual repository. Actual compares
its merkle trie with the trie of the server to find the oldest message that a
client is missing.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

# A trie node has the keys "0", "1" and "2" for its children, and "hash".
type TrieNode = dict[str, Any]

# The number of base 3 digits of the time in minutes, as Actual uses it.
KEY_LENGTH = 16
TRIE_KEYS = ("0", "1", "2")


def murmurhash3(data: bytes, seed: int = 0) -> int:
    """Return the 32-bit MurmurHash3 of the data, as an unsigned integer."""
    c1, c2 = 0xCC9E2D51, 0x1B873593
    h1 = seed
    end = len(data) & ~3
    for i in range(0, end, 4):
        k1 = int.from_bytes(data[i : i + 4], "little")
        k1 = (k1 * c1) & 0xFFFFFFFF
        k1 = ((k1 << 15) | (k1 >> 17)) & 0xFFFFFFFF
        k1 = (k1 * c2) & 0xFFFFFFFF
        h1 ^= k1
        h1 = ((h1 << 13) | (h1 >> 19)) & 0xFFFFFFFF
        h1 = (h1 * 5 + 0xE6546B64) & 0xFFFFFFFF
    k1 = 0
    tail = data[end:]
    if len(tail) >= 3:
        k1 ^= tail[2] << 16
    if len(tail) >= 2:
        k1 ^= tail[1] << 8
    if tail:
        k1 ^= tail[0]
        k1 = (k1 * c1) & 0xFFFFFFFF
        k1 = ((k1 << 15) | (k1 >> 17)) & 0xFFFFFFFF
        k1 = (k1 * c2) & 0xFFFFFFFF
        h1 ^= k1
    h1 ^= len(data)
    h1 ^= h1 >> 16
    h1 = (h1 * 0x85EBCA6B) & 0xFFFFFFFF
    h1 ^= h1 >> 13
    h1 = (h1 * 0xC2B2AE35) & 0xFFFFFFFF
    h1 ^= h1 >> 16
    return h1


def _int32(value: int) -> int:
    # The XOR in JavaScript returns a signed 32-bit integer. The hashes must
    # match the hashes of the server.
    value &= 0xFFFFFFFF
    return value - 0x1_0000_0000 if value & 0x8000_0000 else value


def timestamp_millis(timestamp: str) -> int:
    """Return the time of a timestamp in milliseconds since the epoch.

    A timestamp has the format 2015-04-24T22:23:42.123Z-0000-0123456789ABCDEF.
    """
    moment = datetime.strptime(timestamp[:23], "%Y-%m-%dT%H:%M:%S.%f").replace(
        tzinfo=UTC
    )
    return int(moment.timestamp() * 1000 + 0.5)


def make_timestamp(millis: int) -> str:
    """Return a timestamp at a time, with counter 0 and node 0."""
    moment = datetime.fromtimestamp(millis // 1000, UTC)
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{millis % 1000:03d}Z-0000-0000000000000000"


def _base3(value: int) -> str:
    digits = ""
    while value:
        value, digit = divmod(value, 3)
        digits = str(digit) + digits
    return digits or "0"


def insert(trie: TrieNode, timestamp: str) -> None:
    """Add a message timestamp to a trie."""
    hash_ = murmurhash3(timestamp.encode())
    key = _base3(timestamp_millis(timestamp) // 1000 // 60)
    node = trie
    node["hash"] = _int32(node.get("hash", 0) ^ hash_)
    for char in key:
        node = node.setdefault(char, {})
        node["hash"] = _int32(node.get("hash", 0) ^ hash_)


def prune(trie: TrieNode, n: int = 2) -> TrieNode:
    """Return the trie with only the newest n children of each node."""
    if not trie.get("hash"):
        return trie
    keys = sorted(key for key in trie if key in TRIE_KEYS)
    pruned: TrieNode = {"hash": trie["hash"]}
    for key in keys[-n:]:
        pruned[key] = prune(trie[key], n)
    return pruned


def _key_to_millis(key: str) -> int:
    return int(key.ljust(KEY_LENGTH, "0"), 3) * 1000 * 60


def diff(trie1: TrieNode, trie2: TrieNode) -> int | None:
    """Return the time in milliseconds from where two tries differ.

    Return None when the tries are the same.
    """
    if trie1.get("hash") == trie2.get("hash"):
        return None
    node1, node2 = trie1, trie2
    key = ""
    while True:
        keys = sorted({k for k in (*node1, *node2) if k in TRIE_KEYS})
        diff_key = None
        for k in keys:
            next1, next2 = node1.get(k), node2.get(k)
            # Pruning drops old children, so a missing child stops the search.
            if not next1 or not next2:
                break
            if next1.get("hash") != next2.get("hash"):
                diff_key = k
                break
        if diff_key is None:
            return _key_to_millis(key)
        key += diff_key
        node1 = node1.get(diff_key) or {"hash": 0}
        node2 = node2.get(diff_key) or {"hash": 0}
