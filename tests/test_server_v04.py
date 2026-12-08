"""Tests for the 0.4 server surface: new tools, prompts, structured content."""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx
from mcp.types import (
    CallToolRequest,
    CallToolRequestParams,
    GetPromptRequest,
    GetPromptRequestParams,
)

from moodle_mcp.cache import DiskCache
from moodle_mcp.server import _SUPPORTS_OUTPUT_SCHEMA, PROMPTS, TOOLS, build_server

SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://moodledev.io/docs/apis/subsystems/access</loc></url>
</urlset>"""

PAGE_HTML = """<html><head><title>Access</title></head>
<body><main><h1>Access</h1><p>capability body text</p></main></body></html>"""

CLASS_INDEX = '<a href="d3/d6e/classmoodle__database.html">moodle_database</a>'
MEMBER_INDEX = (
    '<li>get_records_sql()&#160;:&#160;'
    '<a class="el" href="d3/d6e/classmoodle__database.html#aaa111">moodle_database</a></li>'
)
MEMBER_PAGE = """<html><body>
<a id="aaa111" name="aaa111"></a>
<h2 class="memtitle">get_records_sql()</h2>
<div class="memitem"><div class="memproto">
<td class="memname">moodle_database::get_records_sql</td><td>(</td>
<td class="paramtype">string</td><td class="paramname"><em>$sql</em></td><td>)</td>
</div><div class="memdoc"><p>Get records using SQL.</p></div></div>
</body></html>"""


async def _call(server, name: str, arguments: dict):
    handler = server.request_handlers[CallToolRequest]
    req = CallToolRequest(
        method="tools/call",
        params=CallToolRequestParams(name=name, arguments=arguments),
    )
    return await handler(req)


async def _prompt(server, name: str, arguments: dict):
    handler = server.request_handlers[GetPromptRequest]
    req = GetPromptRequest(
        method="prompts/get",
        params=GetPromptRequestParams(name=name, arguments=arguments),
    )
    return await handler(req)


def _fresh(tmp_path: Path):
    server, docs = build_server()
    docs._cache = DiskCache(tmp_path / "c", default_ttl=60.0)
    return server, docs


# ---- registry ----

def test_new_tools_registered() -> None:
    names = {t.name for t in TOOLS}
    assert "lookup_php_api" in names
    assert "get_tracker_issue" in names


def test_all_tools_have_descriptions_and_object_schemas() -> None:
    for t in TOOLS:
        assert t.description and len(t.description) > 40, t.name
        assert t.inputSchema["type"] == "object", t.name


def test_tool_names_are_unique() -> None:
    names = [t.name for t in TOOLS]
    assert len(names) == len(set(names))


def test_new_prompts_registered() -> None:
    names = {p.name for p in PROMPTS}
    assert "explain-php-api" in names
    assert "check-version-support" in names


def test_prompt_names_are_unique() -> None:
    names = [p.name for p in PROMPTS]
    assert len(names) == len(set(names))


def test_search_tool_declares_output_schema_without_required() -> None:
    """A `required` key would hard-fail every error payload sent on this channel."""
    tool = next(t for t in TOOLS if t.name == "search_moodle_docs")
    if not _SUPPORTS_OUTPUT_SCHEMA:
        pytest.skip("installed mcp SDK has no outputSchema")
    assert tool.outputSchema is not None
    assert "required" not in tool.outputSchema


def test_ws_tools_document_the_read_only_default() -> None:
    tool = next(t for t in TOOLS if t.name == "call_ws_function")
    assert "MOODLE_WS_ALLOW_WRITES" in (tool.description or "")


# ---- dispatch ----

@pytest.mark.asyncio
@respx.mock
async def test_search_dispatch_emits_structured_content(tmp_path: Path) -> None:
    server, docs = _fresh(tmp_path)
    respx.get("https://moodledev.io/sitemap.xml").mock(
        return_value=httpx.Response(200, text=SITEMAP_XML))
    respx.get(url__regex=r"https://moodledev\.io/docs/.*").mock(
        return_value=httpx.Response(200, text=PAGE_HTML))
    try:
        result = await _call(server, "search_moodle_docs", {"query": "capability"})
    finally:
        await docs.aclose()
    payload = result.root
    if _SUPPORTS_OUTPUT_SCHEMA:
        assert payload.structuredContent is not None
        assert "hits" in payload.structuredContent
        # The markdown must not be duplicated as a JSON blob in content.
        assert len(payload.content) == 1
    else:
        assert payload.content


@pytest.mark.asyncio
@respx.mock
async def test_empty_query_error_still_validates_against_schema(tmp_path: Path) -> None:
    """An error payload must not trip outputSchema validation."""
    server, docs = _fresh(tmp_path)
    try:
        result = await _call(server, "search_moodle_docs", {"query": "   "})
    finally:
        await docs.aclose()
    payload = result.root
    assert payload.isError is not True
    assert "required" in payload.content[0].text


@pytest.mark.asyncio
@respx.mock
async def test_bad_version_rejected(tmp_path: Path) -> None:
    """Rejected either by the SDK's schema validation or by the handler's own check."""
    server, docs = _fresh(tmp_path)
    try:
        result = await _call(
            server, "search_moodle_docs", {"query": "x", "version": "nonsense"},
        )
    finally:
        await docs.aclose()
    text = result.root.content[0].text
    assert "nonsense" in text
    assert "validation error" in text or "version must look like" in text


@pytest.mark.asyncio
@respx.mock
async def test_lookup_php_api_dispatch(tmp_path: Path) -> None:
    server, docs = _fresh(tmp_path)
    respx.get("https://phpdoc.moodledev.io/main/classes.html").mock(
        return_value=httpx.Response(200, text=CLASS_INDEX))
    respx.get(url__regex=r".*functions_func_g\.html").mock(
        return_value=httpx.Response(200, text=MEMBER_INDEX))
    respx.get(url__regex=r".*classmoodle__database\.html").mock(
        return_value=httpx.Response(200, text=MEMBER_PAGE))
    try:
        result = await _call(
            server, "lookup_php_api", {"symbol": "moodle_database::get_records_sql"},
        )
    finally:
        await docs.aclose()
    text = result.root.content[0].text
    assert "get_records_sql" in text
    assert "Get records using SQL" in text


@pytest.mark.asyncio
@respx.mock
async def test_lookup_php_api_unknown_symbol_is_helpful(tmp_path: Path) -> None:
    server, docs = _fresh(tmp_path)
    respx.get(url__regex=r"https://phpdoc\.moodledev\.io/.*").mock(
        return_value=httpx.Response(200, text="<html></html>"))
    try:
        result = await _call(server, "lookup_php_api", {"symbol": "nonexistent_thing"})
    finally:
        await docs.aclose()
    assert "No PHP symbol matching" in result.root.content[0].text


@pytest.mark.asyncio
@respx.mock
async def test_fetch_page_offset_dispatch(tmp_path: Path) -> None:
    server, docs = _fresh(tmp_path)
    long_body = " ".join(f"w{i}" for i in range(6000))
    respx.get(url__regex=r"https://moodledev\.io/docs/.*").mock(
        return_value=httpx.Response(
            200, text=f"<html><body><main>{long_body}</main></body></html>"))
    try:
        result = await _call(
            server, "fetch_moodle_page", {"url": "/docs/x", "offset": 100},
        )
    finally:
        await docs.aclose()
    assert "resuming at character 100" in result.root.content[0].text


@pytest.mark.asyncio
async def test_unknown_tool_reports_error(tmp_path: Path) -> None:
    server, docs = _fresh(tmp_path)
    try:
        result = await _call(server, "no_such_tool", {})
    finally:
        await docs.aclose()
    assert "Unknown tool" in result.root.content[0].text


# ---- prompts ----

@pytest.mark.asyncio
async def test_explain_php_api_prompt_directs_to_the_tool(tmp_path: Path) -> None:
    server, _docs = _fresh(tmp_path)
    result = await _prompt(server, "explain-php-api", {"symbol": "has_capability"})
    text = result.root.messages[0].content.text
    assert "lookup_php_api" in text
    assert "has_capability" in text


@pytest.mark.asyncio
async def test_check_version_support_prompt_includes_target(tmp_path: Path) -> None:
    server, _docs = _fresh(tmp_path)
    result = await _prompt(server, "check-version-support", {"target": "4.4"})
    text = result.root.messages[0].content.text
    assert "get_version_info" in text
    assert "4.4" in text


@pytest.mark.asyncio
async def test_check_version_support_prompt_without_target(tmp_path: Path) -> None:
    server, _docs = _fresh(tmp_path)
    result = await _prompt(server, "check-version-support", {})
    assert "get_version_info" in result.root.messages[0].content.text


@pytest.mark.asyncio
async def test_diagnose_mdl_prompt_uses_direct_issue_tool(tmp_path: Path) -> None:
    server, _docs = _fresh(tmp_path)
    result = await _prompt(server, "diagnose-mdl", {"issue_key": "MDL-1"})
    assert "get_tracker_issue" in result.root.messages[0].content.text
