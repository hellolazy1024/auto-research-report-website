"""Owner-isolated LRU of immutable trees and locked, reusable SQLite FTS indexes.

Leases pin entries through asynchronous retrieval. Eviction never closes an index
in use; pinned bytes remain charged until release, including invalidated entries.
"""

import shutil
import sqlite3
import sys
import tempfile
import time
import weakref
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from threading import Condition, RLock
from types import SimpleNamespace

from .decision_rag import LocalFTS5Index
from .transport_security import bounded_integer

MAX_CACHE_BYTES = 512 * 1024 * 1024


def estimate_tree_entry_bytes(tree, *, include_fts_estimate=True):
    """Deep Python allocation size plus conservative UTF-8/SQLite page allowance.

    Count shared Python objects once, mapping storage separately from proxies,
    and SQLite's independent JSON/text/postings copies (8x text plus per-row and
    connection overhead). Insertion additionally checks actual SQLite page bytes.
    This is an allocation estimate, not a process RSS or allocator guarantee.
    """
    seen = set()

    def size(value):
        if id(value) in seen:
            return 0
        seen.add(id(value))
        result = sys.getsizeof(value)
        if isinstance(value, str):
            return result + len(value.encode("utf-8"))
        if isinstance(value, Mapping):
            return (
                result
                + sys.getsizeof(dict(value))
                + sum(size(k) + size(v) for k, v in value.items())
            )
        if isinstance(value, (tuple, list, set, frozenset)):
            return result + sum(size(v) for v in value)
        if is_dataclass(value):
            return result + sum(size(getattr(value, f.name)) for f in fields(value))
        return result

    result = size(tree) + 1024
    if include_fts_estimate:
        # All node strings, including recursively nested metadata and source IDs,
        # are serialized into SQLite independently of the immutable Python tree.
        fts_bytes = 512 * 1024 + 8 * result + 2048 * len(tree.nodes)
        result += ((fts_bytes + 4095) // 4096) * 4096
    return result


# Includes the connection, bounded pager cache and one-row serialization scratch.
# The immutable tree is charged separately, including on disk-backed leases.
DISK_INDEX_BYTES = 256 * 1024
SQLITE_PAGE_BYTES = 4096
ADMISSION_TIMEOUT = 0.05


class TreeCacheCapacityError(RuntimeError):
    """Use the owner's existing FTS index when no bounded lease can fit."""

    def __init__(self):
        super().__init__("tree_cache_capacity")


class _DiskIndex(LocalFTS5Index):
    def __init__(self):
        self.directory = Path(tempfile.mkdtemp(prefix="workbench-fts-"))
        try:
            super().__init__(self.directory / "index.sqlite3")
            self._connection.executescript(
                "PRAGMA cache_size=-128; PRAGMA temp_store=FILE; PRAGMA mmap_size=0;"
            )
        except BaseException:
            self.close()
            raise

    def index_tree(self, tree, *, replace_sources=True):
        # The base implementation materializes all JSON/search rows at once.
        # Commit one node at a time so disk fallback never duplicates a whole tree
        # or accumulates an unbounded FTS pending-terms buffer in RAM.
        for node in tree.nodes:
            super().index_tree(SimpleNamespace(nodes=(node,)), replace_sources=False)

    def close(self):
        try:
            if hasattr(self, "_connection"):
                super().close()
        finally:
            if self.directory.exists():
                shutil.rmtree(self.directory)


@dataclass(eq=False)
class TreeCacheEntry:
    tree: object
    index: LocalFTS5Index
    size_bytes: int
    users: int = 0
    valid: bool = True


def _close_entries(*collections):
    for entries in collections:
        for entry in tuple(entries.values()):
            entry.index.close()
        entries.clear()


class KBTreeCache:
    def __init__(self, *, max_bytes=MAX_CACHE_BYTES, max_entries=64):
        self.max_bytes = bounded_integer(max_bytes, 1024, MAX_CACHE_BYTES)
        self.max_entries = bounded_integer(max_entries, 1, 10000)
        self._lock = RLock()
        self._condition = Condition(self._lock)
        self._construction_lock = RLock()
        self._epoch = 0
        self._entries = OrderedDict()
        self._transients = {}
        self._closed = False
        self._bytes = self._transient_bytes = self._reserved = self._peak = 0
        self._hits = self._misses = self._evictions = self._oversized = 0
        self._disk_fallbacks = self._capacity_rejections = 0
        self._finalizer = weakref.finalize(self, _close_entries, self._entries, self._transients)

    def _charged(self):
        return self._bytes + self._transient_bytes + self._reserved

    def _remove(self, key):
        entry = self._entries.pop(key)
        entry.index.close()
        self._bytes -= entry.size_bytes
        self._condition.notify_all()

    def _reserve(self, amount, *, previous=0, wait=True):
        # Called under _condition, including while a construction reservation is
        # resized. Never release an existing charge before its allocation closes.
        deadline = time.monotonic() + (ADMISSION_TIMEOUT if wait else 0)
        while True:
            if self._closed:
                raise RuntimeError("tree cache closed")
            for key, entry in tuple(self._entries.items()):
                if self._charged() - previous + amount <= self.max_bytes:
                    break
                if not entry.users:
                    self._remove(key)
                    self._evictions += 1
            if self._charged() - previous + amount <= self.max_bytes:
                self._reserved += amount - previous
                self._peak = max(self._peak, self._charged())
                return True
            remaining = deadline - time.monotonic()
            if amount > self.max_bytes or remaining <= 0:
                return False
            self._condition.wait(remaining)

    @contextmanager
    def reserve(self, amount):
        """Nonblocking scratch reservation; never acquire owner storage here."""
        if type(amount) is not int or amount < 1:
            raise ValueError("invalid tree construction bound")
        with self._condition:
            if not self._reserve(amount, wait=False):
                self._oversized += int(amount > self.max_bytes)
                self._capacity_rejections += 1
                raise TreeCacheCapacityError()
        try:
            yield amount
        finally:
            with self._condition:
                self._reserved -= amount
                self._condition.notify_all()

    @contextmanager
    def acquire(
        self,
        owner_user_id,
        kb_generation,
        tree_fingerprint,
        builder,
        *,
        builder_bytes=None,
        wait=True,
    ):
        """Lease a charged tree/index, or raise before an unbounded allocation.

        builder_bytes is a conservative bound on the factory's Python working
        set, supplied by the runtime's streaming DB preflight. Unknown factories
        reserve the available budget before being invoked and must fit it.
        """
        if (
            not isinstance(owner_user_id, str)
            or not 1 <= len(owner_user_id) <= 128
            or type(kb_generation) is not int
            or not 1 <= kb_generation < 2**63
            or not isinstance(tree_fingerprint, str)
            or not 1 <= len(tree_fingerprint) <= 128
        ):
            raise ValueError("invalid cache identity")
        key = (owner_user_id, kb_generation, tree_fingerprint)
        entry, transient = self._checkout(key, builder, builder_bytes, wait=wait)
        try:
            yield entry
        except BaseException:
            with self._lock:
                entry.valid = False
            raise
        finally:
            with self._condition:
                entry.users -= 1
                if transient:
                    entry.index.close()
                    self._transient_bytes -= entry.size_bytes
                    del self._transients[id(entry)]
                elif not entry.users and (self._closed or not entry.valid):
                    self._remove(key)
                self._condition.notify_all()

    def _cached(self, key):
        if self._closed:
            raise RuntimeError("tree cache closed")
        entry = self._entries.get(key)
        if entry is not None and entry.valid:
            self._hits += 1
            self._entries.move_to_end(key)
            entry.users += 1
            return entry
        return None

    def _checkout(self, key, builder, builder_bytes, *, wait=True):
        with self._lock:
            entry = self._cached(key)
            if entry is not None:
                return entry, False
        # Owner DB reads never hold the cache mutex: deletion can invalidate
        # while a factory waits on owner storage without reversing lock order.
        # A caller holding an owner read snapshot must not wait for a builder
        # that could itself be waiting for that owner's connection. No builder
        # or DB connection acquisition runs under _condition.
        if not self._construction_lock.acquire(blocking=wait):
            with self._lock:
                self._capacity_rejections += 1
            raise TreeCacheCapacityError()
        try:
            reserved = 0
            index = None
            tree = None
            try:
                with self._condition:
                    entry = self._cached(key)
                    if entry is not None:
                        return entry, False
                    self._misses += 1
                    epoch = self._epoch
                    initial = (
                        max(DISK_INDEX_BYTES, self.max_bytes - self._charged())
                        if builder_bytes is None
                        else builder_bytes
                    )
                    if type(initial) is not int or initial < 1:
                        raise ValueError("invalid tree construction bound")
                    if not self._reserve(initial, wait=wait):
                        self._oversized += int(initial > self.max_bytes)
                        raise TreeCacheCapacityError()
                    reserved = initial
                tree = builder()
                tree_bytes = estimate_tree_entry_bytes(tree, include_fts_estimate=False)
                estimated = estimate_tree_entry_bytes(tree)
                # The caller's bound includes builder scratch, not only its result.
                if tree_bytes > reserved:
                    raise TreeCacheCapacityError()
                with self._condition:
                    disk = (
                        estimated > self.max_bytes
                        or estimated < 4 * tree_bytes + 256 * 1024
                        or epoch != self._epoch
                        or key in self._entries
                    )
                    self._oversized += int(estimated > self.max_bytes)
                    if not disk:
                        disk = not self._reserve(estimated, previous=reserved, wait=wait)
                        if not disk:
                            reserved = estimated
                    if disk:
                        # Account retained Python nodes and per-node serialization
                        # too; an enormous tree cannot hide behind a disk filename.
                        size = 4 * tree_bytes + DISK_INDEX_BYTES
                        if not self._reserve(size, previous=reserved, wait=wait):
                            raise TreeCacheCapacityError()
                        reserved = size
                if not disk:
                    index = LocalFTS5Index()
                    # Enforce page growth *before* insertion, rather than merely
                    # detecting a budget breach after the allocation happened.
                    pages = (reserved - 4 * tree_bytes - 128 * 1024) // SQLITE_PAGE_BYTES
                    index._connection.execute(f"PRAGMA max_page_count={pages}")
                    try:
                        index.index_tree(tree)
                    except sqlite3.DatabaseError as error:
                        if error.sqlite_errorcode != sqlite3.SQLITE_FULL:
                            raise
                        index.close()
                        index = None
                        disk = True
                    else:
                        actual = index._connection.execute("PRAGMA page_count").fetchone()[0]
                        page_size = index._connection.execute("PRAGMA page_size").fetchone()[0]
                        size = max(estimated, tree_bytes + actual * page_size + 128 * 1024)
                        with self._condition:
                            if not self._reserve(size, previous=reserved, wait=wait):
                                index.close()
                                index = None
                                disk = True
                            else:
                                reserved = size
                if disk:
                    with self._condition:
                        size = 4 * tree_bytes + DISK_INDEX_BYTES
                        if not self._reserve(size, previous=reserved, wait=wait):
                            raise TreeCacheCapacityError()
                        reserved = size
                    index = _DiskIndex()
                    # Bound the temporary file too. Unexpected disk growth takes
                    # the same explicit owner-FTS fallback as exhausted RAM.
                    pages = max(32, (estimated + SQLITE_PAGE_BYTES - 1) // SQLITE_PAGE_BYTES)
                    index._connection.execute(f"PRAGMA max_page_count={pages}")
                    try:
                        index.index_tree(tree)
                    except sqlite3.DatabaseError as error:
                        if error.sqlite_errorcode == sqlite3.SQLITE_FULL:
                            raise TreeCacheCapacityError() from None
                        raise
                with self._condition:
                    if self._closed:
                        raise RuntimeError("tree cache closed")
                    transient = disk or epoch != self._epoch or key in self._entries
                    if not transient and len(self._entries) >= self.max_entries:
                        for old_key, old in tuple(self._entries.items()):
                            if not old.users:
                                self._remove(old_key)
                                self._evictions += 1
                                break
                        transient = len(self._entries) >= self.max_entries
                    entry = TreeCacheEntry(tree, index, reserved, users=1)
                    if transient:
                        self._transients[id(entry)] = entry
                        self._transient_bytes += reserved
                    else:
                        self._entries[key] = entry
                        self._bytes += reserved
                    self._disk_fallbacks += int(disk)
                    self._reserved -= reserved
                    reserved = 0
                    index = None
                    return entry, transient
            except TreeCacheCapacityError:
                with self._lock:
                    self._capacity_rejections += 1
                raise
            finally:
                tree = None
                try:
                    if index is not None:
                        index.close()
                finally:
                    with self._condition:
                        self._reserved -= reserved
                        self._condition.notify_all()

        finally:
            self._construction_lock.release()

    def invalidate_owner(self, owner_user_id):
        with self._condition:
            self._epoch += 1
            for key, entry in tuple(self._entries.items()):
                if key[0] == owner_user_id:
                    entry.valid = False
                    if not entry.users:
                        self._remove(key)
            self._condition.notify_all()

    def clear(self):
        with self._condition:
            self._epoch += 1
            for key, entry in tuple(self._entries.items()):
                entry.valid = False
                if not entry.users:
                    self._remove(key)
            self._condition.notify_all()

    def close(self):
        with self._condition:
            self._closed = True
            self.clear()

    def record_owner_disk_fallback(self):
        with self._lock:
            self._disk_fallbacks += 1

    def stats(self):
        with self._lock:
            return dict(
                current_bytes=self._bytes,
                transient_bytes=self._transient_bytes,
                reserved_bytes=self._reserved,
                live_bytes=self._bytes + self._transient_bytes,
                peak_bytes=self._peak,
                max_bytes=self.max_bytes,
                entry_count=len(self._entries),
                max_entries=self.max_entries,
                hits=self._hits,
                misses=self._misses,
                evictions=self._evictions,
                oversized_bypasses=self._oversized,
                disk_fallbacks=self._disk_fallbacks,
                capacity_rejections=self._capacity_rejections,
            )

    health = stats
