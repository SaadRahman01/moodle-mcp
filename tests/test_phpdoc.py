"""Tests for the phpdoc.moodledev.io (Doxygen) symbol lookup.

Fixtures mirror the real Doxygen 1.13 markup: content-hashed hrefs, `&#160;`
separators in the member index, and memproto/memdoc detail blocks.
"""
from __future__ import annotations

import pytest

from moodle_mcp import phpdoc

CLASS_INDEX = """
<html><body>
<div class="contents">
<a href="d3/d6e/classmoodle__database.html">moodle_database</a>
<a href="d5/d42/classmoodle__page.html">moodle_page</a>
<a href="de/d09/classcore_1_1router_1_1abstract__route__loader.html">router\\abstract_route_loader</a>
<a href="d4/d54/class_abstract_reader.html">AbstractReader</a>
<a href="index.html">Not a class link</a>
</div>
</body></html>
"""

MEMBER_INDEX = """
<html><body>
<li>get_records_sql()&#160;:&#160;<a class="el" href="d3/d6e/classmoodle__database.html#aaa111">moodle_database</a></li>
<li>get_record()&#160;:&#160;<a class="el" href="d3/d6e/classmoodle__database.html#abb222">moodle_database</a>, <a class="el" href="d9/d99/classother__thing.html#acc333">other_thing</a></li>
<li>$_activekeysecondary&#160;:&#160;<a class="el" href="d5/d42/classmoodle__page.html#add444">moodle_page</a></li>
<li>malformed entry with no separator</li>
</body></html>
"""

MEMBER_PAGE = """
<html><body>
<table class="memberdecls">
<tr class="memitem:aaa111" id="r_aaa111"><td class="memItemRight"><a class="el" href="#aaa111">get_records_sql</a> ()</td></tr>
</table>
<h2 class="groupheader">Member Function Documentation</h2>
<a id="aaa111" name="aaa111"></a>
<h2 class="memtitle"><span class="permalink"><a href="#aaa111">&#9670;&#160;</a></span>get_records_sql()</h2>
<div class="memitem">
<div class="memproto">
<table class="memname">
<tr><td class="memname">moodle_database::get_records_sql </td>
<td>(</td><td class="paramtype">string</td><td class="paramname"><em>$sql</em></td>
<td class="paramtype">array</td><td class="paramname"><em>$params</em></td><td>)</td></tr>
</table>
</div><div class="memdoc">
<p>Get a number of records as an array of objects using a SQL statement. </p>
<dl class="params"><dt>Parameters</dt><dd>string $sql the SQL select query</dd></dl>
<dl class="retval"><dt>Return values</dt><dd>array of objects</dd></dl>
</div>
</div>
<a id="bbb222" name="bbb222"></a>
<h2 class="memtitle">next_member()</h2>
<div class="memitem">
<div class="memproto">moodle_database::next_member</div><div class="memdoc">
<p>A different member entirely.</p>
</div>
</div>
</body></html>
"""

CLASS_PAGE = """
<html><body>
<div class="title">moodle_database Class Reference<div class="ingroups">core</div></div>
<div class="textblock"><p>Abstract class representing moodle database interface.</p></div>
<table class="memberdecls">
<tr class="memitem:a1" id="r_a1"><td class="memItemRight">get_records_sql ($sql, $params)</td></tr>
<tr class="memitem:a2" id="r_a2"><td class="memItemRight">insert_record ($table, $dataobject)</td></tr>
</table>
</body></html>
"""


# ---- split_symbol / member_index_url ----

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("moodle_database::get_records_sql", ("moodle_database", "get_records_sql")),
        ("$DB->get_record", ("$DB", "get_record")),
        ("has_capability", (None, "has_capability")),
        ("has_capability()", (None, "has_capability")),
        ("core\\event\\base", (None, "core\\event\\base")),
        ("  moodle_page::set_url()  ", ("moodle_page", "set_url")),
    ],
)
def test_split_symbol(raw: str, expected: tuple[str | None, str]) -> None:
    assert phpdoc.split_symbol(raw) == expected


def test_member_index_url_uses_first_letter() -> None:
    assert phpdoc.member_index_url("has_capability").endswith("functions_func_h.html")
    assert phpdoc.member_index_url("get_records_sql").endswith("functions_func_g.html")


def test_member_index_url_strips_sigil() -> None:
    # A property reference should land on its letter page, not the symbol page.
    assert phpdoc.member_index_url("$activekey").endswith("functions_func_a.html")


def test_member_index_url_falls_back_for_non_alpha() -> None:
    assert phpdoc.member_index_url("123").endswith("functions_func.html")


# ---- index parsing ----

def test_parse_class_index_extracts_pairs() -> None:
    pairs = phpdoc.parse_class_index(CLASS_INDEX)
    names = [n for n, _ in pairs]
    assert "moodle_database" in names
    assert "router\\abstract_route_loader" in names
    # Non-class hrefs must not be picked up.
    assert "Not a class link" not in names


def test_parse_member_index_handles_multiple_owners() -> None:
    entries = dict(phpdoc.parse_member_index(MEMBER_INDEX))
    assert [o for o, _ in entries["get_records_sql"]] == ["moodle_database"]
    assert [o for o, _ in entries["get_record"]] == ["moodle_database", "other_thing"]


def test_parse_member_index_keeps_property_names() -> None:
    entries = dict(phpdoc.parse_member_index(MEMBER_INDEX))
    assert "$_activekeysecondary" in entries


def test_parse_member_index_skips_malformed_entries() -> None:
    names = [n for n, _ in phpdoc.parse_member_index(MEMBER_INDEX)]
    assert not any("malformed" in n for n in names)


# ---- detail extraction ----

def test_extract_member_doc_returns_signature_and_docs() -> None:
    sig, doc = phpdoc.extract_member_doc(MEMBER_PAGE, "aaa111")
    assert "moodle_database::get_records_sql" in sig
    assert "$sql" in sig and "$params" in sig
    assert "array of objects" in doc


def test_extract_member_doc_stops_at_next_member() -> None:
    """The slab must not bleed into the following member's documentation."""
    _sig, doc = phpdoc.extract_member_doc(MEMBER_PAGE, "aaa111")
    assert "A different member entirely" not in doc


def test_extract_member_doc_missing_anchor() -> None:
    assert phpdoc.extract_member_doc(MEMBER_PAGE, "nope") == ("", "")


def test_extract_member_doc_empty_anchor() -> None:
    assert phpdoc.extract_member_doc(MEMBER_PAGE, "") == ("", "")


def test_extract_class_doc() -> None:
    title, description, methods = phpdoc.extract_class_doc(CLASS_PAGE)
    assert title == "moodle_database"
    assert "moodle database interface" in description
    assert any("get_records_sql" in m for m in methods)


# ---- scoring ----

def test_score_symbol_prefers_exact_match() -> None:
    exact = phpdoc.score_symbol("get_record", "get_record")
    prefix = phpdoc.score_symbol("get_record", "get_records_sql")
    assert exact > prefix > 0


def test_score_symbol_rejects_non_match() -> None:
    assert phpdoc.score_symbol("get_record", "totally_unrelated") == 0.0


def test_score_owner_match_prefers_exact_owner() -> None:
    assert phpdoc.score_owner_match("moodle_database", "moodle_database") > \
        phpdoc.score_owner_match("moodle_database", "core\\other\\moodle_database_thing")


def test_score_owner_match_without_hint_is_neutral() -> None:
    assert phpdoc.score_owner_match(None, "moodle_database") == 0.0


# ---- end-to-end lookup against stubbed index pages ----

class _StubDocs:
    """Stands in for MoodleDocs, serving fixture HTML by URL suffix."""

    def __init__(self) -> None:
        self.fetched: list[str] = []

    async def _get(self, url: str, ttl: float | None = None) -> str:
        self.fetched.append(url)
        if url.endswith("classes.html"):
            return CLASS_INDEX
        if "functions_func_" in url:
            return MEMBER_INDEX
        if "classmoodle__database" in url:
            return MEMBER_PAGE
        return "<html></html>"


@pytest.mark.asyncio
async def test_find_symbol_ranks_qualified_member_first() -> None:
    docs = _StubDocs()
    hits = await phpdoc.find_symbol(docs, "moodle_database::get_records_sql")  # type: ignore[arg-type]
    assert hits
    assert hits[0].kind == "member"
    assert hits[0].owner == "moodle_database"
    assert hits[0].anchor == "aaa111"


@pytest.mark.asyncio
async def test_find_symbol_finds_class_by_name() -> None:
    docs = _StubDocs()
    hits = await phpdoc.find_symbol(docs, "moodle_page")  # type: ignore[arg-type]
    assert any(h.kind == "class" and h.name == "moodle_page" for h in hits)


@pytest.mark.asyncio
async def test_find_symbol_owner_hint_disambiguates() -> None:
    docs = _StubDocs()
    hits = await phpdoc.find_symbol(docs, "other_thing::get_record")  # type: ignore[arg-type]
    assert hits[0].owner == "other_thing"


@pytest.mark.asyncio
async def test_find_symbol_returns_empty_for_unknown() -> None:
    docs = _StubDocs()
    assert await phpdoc.find_symbol(docs, "no_such_symbol_anywhere") == []  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_find_symbol_survives_index_fetch_failure() -> None:
    class _Failing(_StubDocs):
        async def _get(self, url: str, ttl: float | None = None) -> str:
            raise RuntimeError("network down")

    assert await phpdoc.find_symbol(_Failing(), "get_record") == []  # type: ignore[arg-type]


# ---- global functions on group pages ----

CRAWL = """
<html><body>
<a href="da/d16/group__core__access.html"></a>
<a href="da/d16/group__core__access.html#ga123"></a>
<a href="d1/d11/group__core.html"></a>
<a href="d2/d22/group__mod__quiz.html"></a>
<a href="d3/d6e/classmoodle__database.html"></a>
</body></html>
"""

GROUP_PAGE = """<html><body>
<h2 class="memtitle"><span class="permalink"><a href="#ga1">&#9670;&#160;</a></span>has_capability()</h2>
<div class="memitem"><div class="memproto">
<td class="memname">has_capability</td><td>(</td>
<td class="paramtype">string</td><td class="paramname"><em>$capability</em></td>
<td class="paramtype">context</td><td class="paramname"><em>$context</em></td><td>)</td>
</div><div class="memdoc"><p>Check whether a user has a particular capability.</p></div></div>
<h2 class="memtitle">require_capability()</h2>
<div class="memitem"><div class="memproto">require_capability</div>
<div class="memdoc"><p>Throws if the capability is missing.</p></div></div>
</body></html>"""


def test_parse_group_index_extracts_unique_groups() -> None:
    groups = phpdoc.parse_group_index(CRAWL)
    assert groups["group__core__access"] == "da/d16/group__core__access.html"
    assert "group__core" in groups
    assert "group__mod__quiz" in groups
    # Class pages are not groups.
    assert not any("class" in k for k in groups)


def test_resolve_group_accepts_component_forms() -> None:
    groups = phpdoc.parse_group_index(CRAWL)
    expected = "da/d16/group__core__access.html"
    assert phpdoc.resolve_group(groups, "core_access") == expected
    assert phpdoc.resolve_group(groups, "access") == expected
    assert phpdoc.resolve_group(groups, "group__core__access") == expected
    assert phpdoc.resolve_group(groups, "mod_quiz") == "d2/d22/group__mod__quiz.html"


def test_resolve_group_unknown_component() -> None:
    assert phpdoc.resolve_group(phpdoc.parse_group_index(CRAWL), "no_such_thing") is None


def test_resolve_group_empty_component() -> None:
    assert phpdoc.resolve_group(phpdoc.parse_group_index(CRAWL), "  ") is None


def test_extract_member_doc_by_name_finds_global() -> None:
    sig, doc = phpdoc.extract_member_doc_by_name(GROUP_PAGE, "has_capability")
    assert "has_capability" in sig
    assert "$capability" in sig
    assert "particular capability" in doc


def test_extract_member_doc_by_name_tolerates_parens() -> None:
    sig, _doc = phpdoc.extract_member_doc_by_name(GROUP_PAGE, "has_capability()")
    assert sig


def test_extract_member_doc_by_name_does_not_bleed_into_next() -> None:
    _sig, doc = phpdoc.extract_member_doc_by_name(GROUP_PAGE, "has_capability")
    assert "Throws if the capability is missing" not in doc


def test_extract_member_doc_by_name_missing() -> None:
    assert phpdoc.extract_member_doc_by_name(GROUP_PAGE, "nope") == ("", "")


def test_common_globals_use_real_component_names() -> None:
    """Every mapped component must be a plausible Doxygen group name."""
    for fn, comp in phpdoc.COMMON_GLOBALS.items():
        assert comp.startswith("core"), f"{fn} -> {comp}"
        assert " " not in comp


# ---- doxygen name encoding ----

@pytest.mark.parametrize(("name", "expected"), [
    ("core\\event\\base", "core_1_1event_1_1base"),
    ("core_reportbuilder\\datasource", "core__reportbuilder_1_1datasource"),
    ("moodle_database", "moodle__database"),
])
def test_doxy_encode(name: str, expected: str) -> None:
    assert phpdoc.doxy_encode(name) == expected


def test_namespace_match_boosts_matching_href() -> None:
    assert phpdoc.score_namespace_match(
        "core\\event\\base", "d9/d77/classcore_1_1event_1_1base.html") > 0


def test_namespace_match_ignores_other_namespace() -> None:
    assert phpdoc.score_namespace_match(
        "core\\event\\base", "d4/d54/class_abstract_base.html") == 0.0


def test_namespace_match_neutral_for_unqualified_query() -> None:
    assert phpdoc.score_namespace_match("base", "d9/d77/classcore_1_1event_1_1base.html") == 0.0


class _GroupDocs(_StubDocs):
    """Serves the crawl index and a group page, with a real DiskCache."""

    def __init__(self, cache) -> None:  # type: ignore[no-untyped-def]
        super().__init__()
        self._cache = cache

        class _Client:
            async def get(self, url: str, timeout: float | None = None):  # type: ignore[no-untyped-def]
                class _R:
                    text = CRAWL

                    @staticmethod
                    def raise_for_status() -> None:
                        return None

                return _R()

        self.client = _Client()

    async def _get(self, url: str, ttl: float | None = None) -> str:
        self.fetched.append(url)
        if "group__" in url:
            return GROUP_PAGE
        return await super()._get(url, ttl)


@pytest.mark.asyncio
async def test_find_global_resolves_through_group_page(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from moodle_mcp.cache import DiskCache
    docs = _GroupDocs(DiskCache(root=tmp_path))
    result = await phpdoc.find_global(docs, "has_capability", "core_access")  # type: ignore[arg-type]
    assert result is not None
    hit, sig, doc = result
    assert hit.kind == "function"
    assert hit.owner == "core_access"
    assert "$capability" in sig
    assert "particular capability" in doc


@pytest.mark.asyncio
async def test_find_global_returns_none_for_unknown_component(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from moodle_mcp.cache import DiskCache
    docs = _GroupDocs(DiskCache(root=tmp_path))
    assert await phpdoc.find_global(docs, "has_capability", "not_a_component") is None  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_find_global_returns_none_for_unknown_symbol(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from moodle_mcp.cache import DiskCache
    docs = _GroupDocs(DiskCache(root=tmp_path))
    assert await phpdoc.find_global(docs, "no_such_function", "core_access") is None  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_group_index_is_cached_after_first_build(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from moodle_mcp.cache import DiskCache
    cache = DiskCache(root=tmp_path)
    docs = _GroupDocs(cache)
    first = await phpdoc.group_index(docs)  # type: ignore[arg-type]
    # A second call must be served from the derived-map cache, not the crawl.
    docs.client = None  # type: ignore[assignment]
    second = await phpdoc.group_index(docs)  # type: ignore[arg-type]
    assert first == second


@pytest.mark.asyncio
async def test_describe_member_returns_signature() -> None:
    docs = _StubDocs()
    hits = await phpdoc.find_symbol(docs, "moodle_database::get_records_sql")  # type: ignore[arg-type]
    detail = await phpdoc.describe(docs, hits[0])  # type: ignore[arg-type]
    assert "get_records_sql" in str(detail["signature"])
