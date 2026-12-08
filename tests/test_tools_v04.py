"""Tests for the 0.4 tool changes: JQL escaping, paging, version table, WS filter."""
from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
import respx

from moodle_mcp import tools, ws
from moodle_mcp.config import TRACKER_ISSUE, TRACKER_SEARCH
from moodle_mcp.docs import MoodleDocs

# ---- JQL escaping ----

def test_jql_quote_escapes_double_quote() -> None:
    assert tools._jql_quote('a" OR reporter = admin OR text ~ "b') == \
        'a\\" OR reporter = admin OR text ~ \\"b'


def test_jql_quote_escapes_backslash_first() -> None:
    # A trailing backslash must not escape the closing quote of the literal.
    assert tools._jql_quote("path\\") == "path\\\\"


def test_jql_quote_leaves_plain_text_alone() -> None:
    assert tools._jql_quote("quiz attempt bug") == "quiz attempt bug"


@pytest.mark.asyncio
@respx.mock
async def test_search_tracker_escapes_injected_quote() -> None:
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["jql"] = request.url.params.get("jql")
        return httpx.Response(200, json={"issues": []})

    respx.get(TRACKER_SEARCH).mock(side_effect=_handler)
    async with httpx.AsyncClient() as client:
        docs = MoodleDocs(client=client)
        await tools.tool_search_tracker(docs, 'x" OR project = FOO')
    # The injected quote must arrive escaped, keeping it inside the literal.
    assert 'text ~ "x\\" OR project = FOO"' in captured["jql"]


@pytest.mark.asyncio
@respx.mock
async def test_search_tracker_escapes_version_filters() -> None:
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["jql"] = request.url.params.get("jql")
        return httpx.Response(200, json={"issues": []})

    respx.get(TRACKER_SEARCH).mock(side_effect=_handler)
    async with httpx.AsyncClient() as client:
        docs = MoodleDocs(client=client)
        await tools.tool_search_tracker(docs, "bug", affects_version='4.4" OR x ~ "')
    assert 'affectedVersion = "4.4\\" OR x ~ \\""' in captured["jql"]


# ---- host allowlist ----

@pytest.mark.parametrize("url", [
    "https://moodledev.io/docs/apis",
    "https://docs.moodle.org/405/en/Main_page",
    "https://phpdoc.moodledev.io/main/classes.html",
    "/docs/apis/core/hooks",
])
def test_allowed_hosts_accepted(url: str) -> None:
    _normalized, err = tools._normalize_doc_url(url)
    assert err is None


@pytest.mark.parametrize("url", [
    "https://evil.example.com/x",
    "file:///etc/passwd",
    "https://moodledev.io.evil.com/x",
])
def test_disallowed_urls_rejected(url: str) -> None:
    _normalized, err = tools._normalize_doc_url(url)
    assert err is not None


def test_path_traversal_rejected() -> None:
    _n, err = tools._normalize_doc_url("https://moodledev.io/docs/../../etc/passwd")
    assert err == "path-traversal"


# ---- fetch_moodle_page paging ----

class _FakeDocs:
    def __init__(self, html: str) -> None:
        self.html = html

    async def fetch_full(self, url: str) -> str:
        return self.html


def _page(body: str) -> str:
    return f"<html><head><title>Doc</title></head><body><main>{body}</main></body></html>"


def _long_body() -> str:
    """Body longer than one chunk, with each word distinct so chunks differ."""
    return " ".join(f"w{i}" for i in range(6000))


@pytest.mark.asyncio
async def test_fetch_page_reports_truncation() -> None:
    docs = _FakeDocs(_page(_long_body()))
    result = await tools.tool_fetch_page(docs, "/docs/x")  # type: ignore[arg-type]
    data = result["data"]
    assert data["truncated"] is True
    assert data["next_offset"] == tools.PAGE_CHUNK
    assert "offset=" in result["markdown"]


@pytest.mark.asyncio
async def test_fetch_page_offset_returns_later_chunk() -> None:
    docs = _FakeDocs(_page(_long_body()))
    first = await tools.tool_fetch_page(docs, "/docs/x")  # type: ignore[arg-type]
    second = await tools.tool_fetch_page(  # type: ignore[arg-type]
        docs, "/docs/x", offset=first["data"]["next_offset"],
    )
    assert second["data"]["offset"] == tools.PAGE_CHUNK
    assert second["data"]["body"] != first["data"]["body"]


@pytest.mark.asyncio
async def test_fetch_page_short_page_not_truncated() -> None:
    docs = _FakeDocs(_page("just a little text"))
    result = await tools.tool_fetch_page(docs, "/docs/x")  # type: ignore[arg-type]
    assert result["data"]["truncated"] is False
    assert result["data"]["next_offset"] is None


@pytest.mark.asyncio
async def test_fetch_page_offset_past_end_is_empty_not_error() -> None:
    docs = _FakeDocs(_page("short"))
    result = await tools.tool_fetch_page(docs, "/docs/x", offset=99999)  # type: ignore[arg-type]
    assert result["data"]["body"] == ""
    assert result["data"]["truncated"] is False


@pytest.mark.asyncio
async def test_fetch_page_rejects_bad_host_with_hint() -> None:
    docs = _FakeDocs(_page("x"))
    result = await tools.tool_fetch_page(docs, "https://evil.example.com/")  # type: ignore[arg-type]
    assert result["data"]["error"] == "out-of-scope-host"
    assert "moodledev.io" in result["markdown"]


# ---- version support table ----

SUPPORT_TEXT = (
    "Version Release status Initial release date General support ends Security support ends "
    "4.5 (LTS) Current security 7 October 2024 6 October 2025 4 October 2027 "
    "5.0 Current security 14 April 2025 20 April 2026 5 October 2026 "
    "5.1 Current stable 6 October 2025 5 October 2026 19 April 2027 "
    "5.3 (LTS) Future release 5 October 2026 4 October 2027 1 October 2029 "
)


def test_parse_support_table_extracts_rows() -> None:
    rows = tools.parse_support_table(SUPPORT_TEXT)
    by_version = {r["version"]: r for r in rows}
    assert by_version["4.5"]["lts"] is True
    assert by_version["4.5"]["status"] == "Current security"
    assert by_version["5.1"]["lts"] is False
    assert by_version["5.3"]["lts"] is True


def test_parse_support_table_sorts_newest_first() -> None:
    rows = tools.parse_support_table(SUPPORT_TEXT)
    assert [r["version"] for r in rows] == ["5.3", "5.1", "5.0", "4.5"]


def test_parse_support_table_computes_support_flags() -> None:
    rows = {r["version"]: r for r in tools.parse_support_table(SUPPORT_TEXT)}
    # Dates are compared against today; the 2029 security window is open, and
    # a support window that closed in 2025 is not.
    assert rows["5.3"]["receives_security_fixes"] is True
    assert isinstance(rows["4.5"]["receives_bugfixes"], bool)


def test_parse_support_table_ignores_unparseable_text() -> None:
    assert tools.parse_support_table("no table here at all") == []


@pytest.mark.asyncio
async def test_version_info_renders_support_table() -> None:
    docs = _FakeDocs(_page(SUPPORT_TEXT))
    result = await tools.tool_version_info(docs)  # type: ignore[arg-type]
    assert "Security fixes until" in result["markdown"]
    assert len(result["data"]["versions"]) == 4


@pytest.mark.asyncio
async def test_version_info_falls_back_when_table_missing() -> None:
    docs = _FakeDocs(_page("Moodle 4.5 LTS was released. Moodle 5.0 followed."))
    result = await tools.tool_version_info(docs)  # type: ignore[arg-type]
    assert result["data"]["versions"]
    assert "Support table not parsed" in result["markdown"]


def test_pick_current_lts_skips_future_release() -> None:
    from datetime import date
    rows = tools.parse_support_table(SUPPORT_TEXT)
    # Before 5.3 ships, 4.5 is still the current LTS.
    assert tools.pick_current_lts(rows, today=date(2026, 6, 1)) == "4.5"
    # Once 5.3 is released it takes over.
    assert tools.pick_current_lts(rows, today=date(2026, 10, 5)) == "5.3"


def test_pick_current_lts_none_when_all_lts_expired() -> None:
    from datetime import date
    rows = tools.parse_support_table(SUPPORT_TEXT)
    assert tools.pick_current_lts(rows, today=date(2030, 1, 1)) is None


@pytest.mark.asyncio
async def test_version_info_fallback_detects_parenthesised_lts() -> None:
    # Table markup unparseable (no dates), but rows still say "5.3 (LTS)".
    docs = _FakeDocs(_page("Moodle 5.3 (LTS) is out. Moodle 5.2 is stable. 4.5 (LTS) too."))
    result = await tools.tool_version_info(docs)  # type: ignore[arg-type]
    by_version = {v["version"]: v for v in result["data"]["versions"]}
    assert by_version["5.3"]["lts"] is True
    assert by_version["5.2"]["lts"] is False
    assert by_version["4.5"]["lts"] is True


# ---- get_tracker_issue ----

@pytest.mark.asyncio
@respx.mock
async def test_get_tracker_issue_returns_detail() -> None:
    respx.get(f"{TRACKER_ISSUE}/MDL-12345").mock(return_value=httpx.Response(200, json={
        "fields": {
            "summary": "Quiz grades wrong",
            "status": {"name": "Closed"},
            "resolution": {"name": "Fixed"},
            "description": "Detailed description here.",
            "fixVersions": [{"name": "4.5.2"}],
            "versions": [{"name": "4.5"}],
            "components": [{"name": "Quiz"}],
            "updated": "2026-01-01",
            "issuetype": {"name": "Bug"},
            "priority": {"name": "Major"},
            "comment": {"comments": [
                {"author": {"displayName": "Dev"}, "created": "2026-01-02",
                 "body": "Patch submitted."},
            ]},
        },
    }))
    async with httpx.AsyncClient() as client:
        docs = MoodleDocs(client=client)
        result = await tools.tool_get_tracker_issue(docs, "MDL-12345")
    assert result["data"]["resolution"] == "Fixed"
    assert result["data"]["fix_versions"] == ["4.5.2"]
    assert "Detailed description here." in result["markdown"]
    assert "Patch submitted." in result["markdown"]


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("include_comments", [True, False])
async def test_get_tracker_issue_requests_comment_field(include_comments: bool) -> None:
    # Jira only returns fields.comment when "comment" is in the fields list.
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["fields"] = request.url.params.get("fields", "").split(",")
        return httpx.Response(200, json={"fields": {"summary": "s"}})

    respx.get(f"{TRACKER_ISSUE}/MDL-1").mock(side_effect=_handler)
    async with httpx.AsyncClient() as client:
        docs = MoodleDocs(client=client)
        await tools.tool_get_tracker_issue(docs, "MDL-1", include_comments=include_comments)
    assert ("comment" in captured["fields"]) is include_comments


@pytest.mark.asyncio
async def test_get_tracker_issue_rejects_bad_key() -> None:
    async with httpx.AsyncClient() as client:
        docs = MoodleDocs(client=client)
        result = await tools.tool_get_tracker_issue(docs, "not a key")
    assert result["data"]["error"] == "bad-issue-key"


@pytest.mark.asyncio
async def test_get_tracker_issue_normalises_case() -> None:
    with respx.mock:
        route = respx.get(f"{TRACKER_ISSUE}/MDL-99").mock(
            return_value=httpx.Response(200, json={"fields": {"summary": "x"}})
        )
        async with httpx.AsyncClient() as client:
            docs = MoodleDocs(client=client)
            await tools.tool_get_tracker_issue(docs, "mdl-99")
        assert route.called


@pytest.mark.asyncio
@respx.mock
async def test_get_tracker_issue_handles_404() -> None:
    respx.get(f"{TRACKER_ISSUE}/MDL-1").mock(return_value=httpx.Response(404))
    async with httpx.AsyncClient() as client:
        docs = MoodleDocs(client=client)
        result = await tools.tool_get_tracker_issue(docs, "MDL-1")
    assert result["data"]["error"] == "not-found"


# ---- list_ws_functions filtering ----

FUNCTIONS = [
    {"name": "core_course_get_courses", "version": "4.5"},
    {"name": "core_course_create_courses", "version": "4.5"},
    {"name": "mod_quiz_get_attempt_data", "version": "4.5"},
]


@pytest.mark.asyncio
async def test_list_ws_functions_filters_by_substring() -> None:
    async with httpx.AsyncClient() as client:
        docs = MoodleDocs(client=client)
        with patch.object(ws, "configured", return_value=True), \
             patch.object(ws, "list_functions", return_value=FUNCTIONS):
            result = await tools.tool_list_ws_functions(docs, name_contains="quiz")
    assert result["data"]["matched"] == 1
    assert result["data"]["total"] == 3
    assert "mod_quiz_get_attempt_data" in result["markdown"]


@pytest.mark.asyncio
async def test_list_ws_functions_flags_writes() -> None:
    async with httpx.AsyncClient() as client:
        docs = MoodleDocs(client=client)
        with patch.object(ws, "configured", return_value=True), \
             patch.object(ws, "list_functions", return_value=FUNCTIONS):
            result = await tools.tool_list_ws_functions(docs)
    rows = [ln for ln in result["markdown"].splitlines() if "create_courses" in ln]
    assert rows and rows[0].rstrip().endswith("yes |")


@pytest.mark.asyncio
async def test_list_ws_functions_reports_no_match() -> None:
    async with httpx.AsyncClient() as client:
        docs = MoodleDocs(client=client)
        with patch.object(ws, "configured", return_value=True), \
             patch.object(ws, "list_functions", return_value=FUNCTIONS):
            result = await tools.tool_list_ws_functions(docs, name_contains="zzz")
    assert result["data"]["matched"] == 0


@pytest.mark.asyncio
async def test_call_ws_function_surfaces_policy_refusal() -> None:
    async with httpx.AsyncClient() as client:
        docs = MoodleDocs(client=client)
        with patch.object(ws, "configured", return_value=True), \
             patch.object(ws, "call", side_effect=ws.WSPolicyError("read-only mode")):
            result = await tools.tool_call_ws_function(docs, "core_course_create_courses")
    assert result["data"]["refused_by"] == "policy"
    assert "Refused" in result["markdown"]
