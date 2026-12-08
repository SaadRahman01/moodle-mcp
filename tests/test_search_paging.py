"""Tests for the widened rerank window, pagination, and cache pruning."""
from __future__ import annotations

from pathlib import Path

import pytest

from moodle_mcp import docs as docs_mod
from moodle_mcp.cache import DiskCache
from moodle_mcp.docs import MoodleDocs

_LOCS = "\n".join(
    f"<url><loc>https://moodledev.io/docs/apis/capability/page{i}</loc></url>"
    for i in range(20)
)
SITEMAP = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    f"{_LOCS}\n</urlset>\n"
)


class _RecordingDocs(MoodleDocs):
    """MoodleDocs with the network replaced by fixture bodies."""

    def __init__(self, bodies: dict[str, str], cache: DiskCache) -> None:
        super().__init__(client=object(), cache=cache)  # type: ignore[arg-type]
        self.bodies = bodies
        self.fetched: list[str] = []

    async def _get(self, url: str, ttl: float | None = None) -> str:
        self.fetched.append(url)
        if url.endswith("sitemap.xml"):
            return SITEMAP
        return self.bodies.get(url, "<html><body><main>nothing</main></body></html>")


def _doc(title: str, body: str) -> str:
    return (
        f"<html><head><title>{title}</title></head>"
        f"<body><main><h1>{title}</h1><p>{body}</p></main></body></html>"
    )


@pytest.fixture()
def cache(tmp_path: Path) -> DiskCache:
    return DiskCache(root=tmp_path / "c")


@pytest.mark.asyncio
async def test_rerank_can_promote_a_page_outside_the_first_slice(cache: DiskCache) -> None:
    """A page the lexical stage ranked low must still be able to win.

    Before the window widened, only `limit` pages were ever fetched, so the
    reranker could not see — let alone promote — anything below that cut.
    """
    # Every slug scores identically, so the lexical stage orders them page0..N
    # and page4 lands below a limit of 3 — inside the fetch window, outside the
    # result slice. Its text is the only exact match for the query.
    bodies = {
        f"https://moodledev.io/docs/apis/capability/page{i}": _doc(f"Page {i}", "unrelated filler")
        for i in range(20)
    }
    target = "https://moodledev.io/docs/apis/capability/page4"
    bodies[target] = _doc(
        "Add a capability to a plugin",
        "Add a capability to a plugin using db/access.php and has_capability.",
    )
    d = _RecordingDocs(bodies, cache)
    hits = await d.search("add a capability to a plugin", limit=3)
    assert hits
    assert hits[0].url == target


@pytest.mark.asyncio
async def test_search_fetches_more_than_limit(cache: DiskCache) -> None:
    bodies = {
        f"https://moodledev.io/docs/apis/capability/page{i}": _doc(f"Page {i}", "capability text")
        for i in range(20)
    }
    d = _RecordingDocs(bodies, cache)
    await d.search("capability", limit=3)
    page_fetches = [u for u in d.fetched if "/page" in u]
    assert len(page_fetches) > 3


@pytest.mark.asyncio
async def test_search_respects_limit(cache: DiskCache) -> None:
    bodies = {
        f"https://moodledev.io/docs/apis/capability/page{i}": _doc(f"Page {i}", "capability text")
        for i in range(20)
    }
    d = _RecordingDocs(bodies, cache)
    hits = await d.search("capability", limit=4)
    assert len(hits) == 4


@pytest.mark.asyncio
async def test_offset_pages_through_ranked_results(cache: DiskCache) -> None:
    bodies = {
        f"https://moodledev.io/docs/apis/capability/page{i}": _doc(f"Page {i}", "capability text")
        for i in range(20)
    }
    d = _RecordingDocs(bodies, cache)
    first = await d.search("capability", limit=2, offset=0)
    second = await d.search("capability", limit=2, offset=2)
    assert {h.url for h in first}.isdisjoint({h.url for h in second})


@pytest.mark.asyncio
async def test_search_never_exceeds_fetch_ceiling(
    cache: DiskCache, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(docs_mod, "RERANK_FETCH_MAX", 5)
    bodies = {
        f"https://moodledev.io/docs/apis/capability/page{i}": _doc(f"Page {i}", "capability text")
        for i in range(20)
    }
    d = _RecordingDocs(bodies, cache)
    await d.search("capability", limit=4)
    assert len([u for u in d.fetched if "/page" in u]) <= 5


@pytest.mark.asyncio
async def test_empty_sitemap_returns_no_hits(cache: DiskCache) -> None:
    class _Empty(_RecordingDocs):
        async def _get(self, url: str, ttl: float | None = None) -> str:
            return "<urlset></urlset>"

    d = _Empty({}, cache)
    assert await d.search("anything") == []


# ---- cache ----

def test_get_returns_stale_entry_for_revalidation(tmp_path: Path) -> None:
    """A stale entry must still be returned so its ETag can be reused."""
    c = DiskCache(root=tmp_path, default_ttl=0.0)
    c.set("k", "body", etag='W/"abc"')
    entry = c.get("k")
    assert entry is not None
    assert entry.etag == 'W/"abc"'
    assert c.is_fresh(entry, ttl=0.0) is False


def test_is_fresh_within_ttl(tmp_path: Path) -> None:
    c = DiskCache(root=tmp_path)
    c.set("k", "body")
    entry = c.get("k")
    assert entry is not None and c.is_fresh(entry, ttl=3600) is True


def test_prune_evicts_oldest_until_under_budget(tmp_path: Path) -> None:
    c = DiskCache(root=tmp_path, max_bytes=10_000)
    for i in range(20):
        c.set(f"key{i}", "x" * 2000)
    assert c.total_bytes() > 10_000
    removed = c.prune()
    assert removed > 0
    assert c.total_bytes() <= 10_000


def test_prune_noop_when_under_budget(tmp_path: Path) -> None:
    c = DiskCache(root=tmp_path, max_bytes=10_000_000)
    c.set("k", "small")
    assert c.prune() == 0
    assert c.get("k") is not None


def test_prune_disabled_when_budget_zero(tmp_path: Path) -> None:
    c = DiskCache(root=tmp_path, max_bytes=0)
    c.set("k", "x" * 1000)
    assert c.prune() == 0
    assert c.get("k") is not None


def test_writes_trigger_automatic_pruning(tmp_path: Path) -> None:
    c = DiskCache(root=tmp_path, max_bytes=20_000, prune_every=5)
    for i in range(40):
        c.set(f"key{i}", "x" * 2000)
    # The periodic prune keeps growth bounded without an explicit call.
    assert c.total_bytes() <= 20_000 * 2


def test_missing_key_returns_none(tmp_path: Path) -> None:
    assert DiskCache(root=tmp_path).get("absent") is None


def test_corrupt_entry_returns_none(tmp_path: Path) -> None:
    c = DiskCache(root=tmp_path)
    c.set("k", "body")
    c._key_path("k").write_text("{not json", encoding="utf-8")
    assert c.get("k") is None
