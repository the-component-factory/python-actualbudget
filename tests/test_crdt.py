"""Tests for the timestamps and the merkle trie."""

from __future__ import annotations

import pytest

from aioactualbudget import crdt

# The test vectors come from packages/crdt/src/crdt/merkle.test.ts of Actual.
FIRST = "2018-11-12T13:21:40.122Z-0000-0123456789ABCDEF"
SECOND = "2018-11-13T13:21:40.122Z-0000-0123456789ABCDEF"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"", 0),
        (b"a", 0x3C2569B2),
        (b"ab", 0x9BBFD75F),
        (b"abc", 0xB3DD93FA),
        (b"hello", 0x248BFA47),
        (FIRST.encode(), 1983295247),
        (SECOND.encode(), 1469038940),
    ],
)
def test_murmurhash3(data: bytes, expected: int) -> None:
    """Test the hash of the merkle trie."""
    assert crdt.murmurhash3(data) == expected


def test_insert() -> None:
    """Test that the trie hash matches the trie of Actual."""
    trie: crdt.TrieNode = {}
    crdt.insert(trie, FIRST)
    crdt.insert(trie, SECOND)
    assert trie["hash"] == 565800531
    assert list(trie) == ["hash", "1"]


def test_signed_hash() -> None:
    """Test that the hashes are signed 32-bit integers, as in JavaScript."""
    timestamp = next(
        timestamp
        for second in range(60)
        if crdt.murmurhash3(
            (
                timestamp := f"2018-11-12T13:21:{second:02d}.122Z-0000-0123456789ABCDEF"
            ).encode()
        )
        >= 2**31
    )
    trie: crdt.TrieNode = {}
    crdt.insert(trie, timestamp)
    assert trie["hash"] == crdt.murmurhash3(timestamp.encode()) - 2**32


def test_diff() -> None:
    """Test the time from where two tries differ."""
    trie1: crdt.TrieNode = {}
    trie2: crdt.TrieNode = {}
    assert crdt.diff(trie1, trie2) is None
    crdt.insert(trie2, "2009-01-02T10:17:37.789Z-0000-0000testinguuid1")
    assert crdt.diff(trie1, trie2) == 0


def test_diff_actual_vectors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test the diff test of Actual, which sets the hash of each message."""
    hashes = {
        "2018-11-13T13:20:40.122Z-0000-0123456789ABCDEF": 1000,
        "2018-11-14T13:05:35.122Z-0000-0123456789ABCDEF": 1100,
        "2018-11-15T22:19:00.122Z-0000-0123456789ABCDEF": 1200,
        "2018-11-20T13:19:40.122Z-0000-0123456789ABCDEF": 1300,
        "2018-11-25T13:19:40.122Z-0000-0123456789ABCDEF": 1400,
    }
    monkeypatch.setattr(crdt, "murmurhash3", lambda data: hashes[data.decode()])
    first, second = list(hashes)[:3], list(hashes)[3:]
    trie1: crdt.TrieNode = {}
    trie2: crdt.TrieNode = {}
    for timestamp in first:
        crdt.insert(trie1, timestamp)
    for timestamp in second:
        crdt.insert(trie2, timestamp)
    assert trie1["hash"] == 788
    assert trie2["hash"] == 108
    assert crdt.make_timestamp(crdt.diff(trie1, trie2) or 0).startswith(
        "2018-11-02T17:15:00.000Z"
    )
    for timestamp in second:
        crdt.insert(trie1, timestamp)
    for timestamp in first:
        crdt.insert(trie2, timestamp)
    assert trie1["hash"] == trie2["hash"] == 888
    assert crdt.diff(trie1, trie2) is None


def test_diff_pruned() -> None:
    """Test that a pruned child stops the search."""
    trie1: crdt.TrieNode = {"hash": 1, "0": {"hash": 1}}
    trie2: crdt.TrieNode = {"hash": 2, "1": {"hash": 2}}
    assert crdt.diff(trie1, trie2) == 0


def test_prune() -> None:
    """Test that pruning keeps the two newest children and the hashes."""
    trie: crdt.TrieNode = {}
    for day in range(1, 10):
        crdt.insert(trie, f"2018-11-{day:02d}T13:21:40.122Z-0000-0123456789ABCDEF")
    pruned = crdt.prune(trie)
    assert pruned["hash"] == trie["hash"]
    node = pruned
    while children := [key for key in crdt.TRIE_KEYS if key in node]:
        assert len(children) <= 2
        node = node[children[-1]]
    assert crdt.prune({"hash": 0}) == {"hash": 0}


def test_timestamps() -> None:
    """Test the conversion between timestamps and milliseconds."""
    millis = crdt.timestamp_millis(FIRST)
    assert millis == 1542028900122
    assert crdt.make_timestamp(millis) == (
        "2018-11-12T13:21:40.122Z-0000-0000000000000000"
    )
