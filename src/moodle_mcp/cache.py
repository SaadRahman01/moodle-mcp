"""Disk cache for sitemap + fetched pages.

Survives MCP server restart — sitemap fetch ~200ms, doc pages ~150ms each.
TTL-based invalidation, atomic writes, safe to share across processes. Total
size is capped (`MOODLE_MCP_CACHE_MAX_BYTES`); oldest entries are evicted first.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .config import CACHE_MAX_BYTES


def default_cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "moodle-mcp"


@dataclass(frozen=True)
class CacheEntry:
    body: str
    fetched_at: float
    etag: str | None
    last_modified: str | None


class DiskCache:
    def __init__(
        self,
        root: Path | None = None,
        default_ttl: float = 86400.0,
        max_bytes: int | None = None,
        prune_every: int = 50,
    ) -> None:
        self.root = root or default_cache_dir()
        self.default_ttl = default_ttl
        self.max_bytes = CACHE_MAX_BYTES if max_bytes is None else max_bytes
        self._prune_every = max(1, prune_every)
        self._writes_since_prune = 0
        self.root.mkdir(parents=True, exist_ok=True)

    def _key_path(self, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.root / f"{digest}.json"

    def get(self, key: str, ttl: float | None = None) -> CacheEntry | None:
        """Return the stored entry, fresh or stale.

        Staleness is deliberately not an error here: a stale entry still carries
        the ETag used for a conditional revalidation, and is served as a
        last-resort fallback when the network is unreachable. Callers decide via
        `is_fresh`. The `ttl` argument is accepted for symmetry with `is_fresh`.
        """
        path = self._key_path(key)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text("utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        return CacheEntry(
            body=data.get("body", ""),
            fetched_at=float(data.get("fetched_at", 0)),
            etag=data.get("etag"),
            last_modified=data.get("last_modified"),
        )

    def is_fresh(self, entry: CacheEntry, ttl: float | None = None) -> bool:
        max_age = ttl if ttl is not None else self.default_ttl
        return (time.time() - entry.fetched_at) <= max_age

    def set(
        self,
        key: str,
        body: str,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> None:
        path = self._key_path(key)
        payload = {
            "key": key,
            "body": body,
            "fetched_at": time.time(),
            "etag": etag,
            "last_modified": last_modified,
        }
        fd, tmp_name = tempfile.mkstemp(dir=str(self.root), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            os.replace(tmp_name, path)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
        self._maybe_prune()

    def total_bytes(self) -> int:
        total = 0
        for p in self.root.glob("*.json"):
            with contextlib.suppress(OSError):
                total += p.stat().st_size
        return total

    def prune(self, max_bytes: int | None = None) -> int:
        """Evict least-recently-fetched entries until under `max_bytes`.

        Returns the number of files removed.
        """
        budget = self.max_bytes if max_bytes is None else max_bytes
        if budget <= 0:
            return 0
        entries: list[tuple[float, int, Path]] = []
        total = 0
        for p in self.root.glob("*.json"):
            try:
                st = p.stat()
            except OSError:
                continue
            entries.append((st.st_mtime, st.st_size, p))
            total += st.st_size
        if total <= budget:
            return 0
        entries.sort(key=lambda e: e[0])  # oldest first
        removed = 0
        for _mtime, size, path in entries:
            if total <= budget:
                break
            try:
                path.unlink()
            except OSError:
                continue
            total -= size
            removed += 1
        return removed

    def _maybe_prune(self) -> None:
        """Prune on roughly 1 in N writes — stat'ing the tree every write is wasteful."""
        self._writes_since_prune += 1
        if self._writes_since_prune < self._prune_every:
            return
        self._writes_since_prune = 0
        with contextlib.suppress(OSError):
            self.prune()

    def clear(self) -> None:
        for p in self.root.glob("*.json"):
            with contextlib.suppress(OSError):
                p.unlink()
