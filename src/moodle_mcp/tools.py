"""High-level tools that build on top of MoodleDocs.

Each function here corresponds to one MCP tool exposed in server.py. They
return a dict shaped { "markdown": str, "data": Any } so server.py can ship
both human-readable and structured payloads.
"""
from __future__ import annotations

import re
import time
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx

from . import phpdoc, ws
from .config import (
    ALLOWED_DOC_HOSTS,
    BASE_URL,
    MAX_QUERY_LEN,
    RELEASES_URL,
    TRACKER_BASE,
    TRACKER_ISSUE,
    TRACKER_SEARCH,
)
from .docs import (
    DocHit,
    MoodleDocs,
    extract_page,
    format_results,
    hits_to_dicts,
)

# ---- search_moodle_docs ----

async def tool_search_docs(
    docs: MoodleDocs,
    query: str,
    limit: int = 5,
    offset: int = 0,
    version: str | None = None,
) -> dict[str, Any]:
    query = (query or "")[:MAX_QUERY_LEN]
    hits = await docs.search(query, limit=limit, offset=offset, version=version)
    return {
        "markdown": format_results(hits),
        "data": {
            "hits": hits_to_dicts(hits),
            "offset": offset,
            "limit": limit,
            "version": version,
        },
    }


# ---- fetch_moodle_page ----

_MD_LINK_RE = re.compile(r"<a[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_CODE_BLOCK_RE = re.compile(r"<pre[^>]*>(.*?)</pre>", re.IGNORECASE | re.DOTALL)


PAGE_CHUNK = 8000


def _normalize_doc_url(url: str) -> tuple[str, str | None]:
    """Return (normalized_url, error_code).

    Rejects hosts outside ALLOWED_DOC_HOSTS, non-http(s) schemes, and path
    traversal.
    """
    if not url:
        return "", "empty-url"
    # Decide relative-vs-absolute on whether a scheme is present, not on an
    # "http" prefix: treating `file:///etc/passwd` as a relative path silently
    # rewrites it to a moodledev.io URL instead of refusing it.
    scheme = urlparse(url).scheme
    if not scheme:
        url = BASE_URL.rstrip("/") + "/" + url.lstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return url, "bad-scheme"
    if parsed.hostname not in ALLOWED_DOC_HOSTS:
        return url, "out-of-scope-host"
    # Reject path traversal — Docusaurus URLs are simple, no '..' segments.
    if ".." in parsed.path.split("/"):
        return url, "path-traversal"
    # Drop fragments and reassemble.
    cleaned = urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", parsed.query, ""))
    return cleaned, None


async def tool_fetch_page(docs: MoodleDocs, url: str, offset: int = 0) -> dict[str, Any]:
    normalized, err = _normalize_doc_url(url)
    if err:
        hint = (
            f" Allowed hosts: {', '.join(sorted(ALLOWED_DOC_HOSTS))}."
            if err == "out-of-scope-host" else ""
        )
        return {
            "markdown": f"Error: {err} ({url}).{hint}",
            "data": {"error": err, "url": url},
        }
    try:
        html = await docs.fetch_full(normalized)
    except httpx.HTTPError as e:
        return {
            "markdown": f"Error fetching {normalized}: {e}",
            "data": {"error": str(e), "url": normalized},
        }
    # Extract the whole body, then window it — a page longer than one chunk is
    # readable across successive calls instead of being silently cut off.
    title, full_text, headings = extract_page(html, excerpt_len=10_000_000)
    offset = max(0, offset)
    total = len(full_text)
    body = full_text[offset : offset + PAGE_CHUNK]
    next_offset = offset + len(body)
    truncated = next_offset < total

    md_lines = [f"# {title or normalized}", "", normalized, ""]
    if headings and offset == 0:
        md_lines.append("## Sections")
        md_lines.extend(f"- {h}" for h in headings)
        md_lines.append("")
    if offset:
        md_lines.append(f"_(resuming at character {offset:,} of {total:,})_")
        md_lines.append("")
    md_lines.append(body)
    if truncated:
        md_lines.append("")
        md_lines.append(
            f"_Truncated at {next_offset:,} of {total:,} characters. "
            f"Call fetch_moodle_page again with offset={next_offset} for the rest._"
        )
    return {
        "markdown": "\n".join(md_lines).rstrip(),
        "data": {
            "url": normalized,
            "title": title,
            "headings": list(headings),
            "body": body,
            "offset": offset,
            "next_offset": next_offset if truncated else None,
            "total_length": total,
            "truncated": truncated,
        },
    }


# ---- lookup_php_api ----

def _render_global(
    symbol: str,
    member: str,
    global_result: tuple[phpdoc.SymbolHit, str, str],
    hits: list[phpdoc.SymbolHit],
) -> dict[str, Any]:
    """Render a global-function hit, noting any same-named class methods."""
    hit, signature, documentation = global_result
    md = [f"# `{hit.name}()`", "", f"Global function in `{hit.owner}`.", "", hit.url, ""]
    if signature:
        md.extend(["```php", signature, "```", ""])
    if documentation:
        md.extend([documentation, ""])
    same_name = [h for h in hits if h.name.lower() == member.lower()]
    if same_name:
        md.append("## Methods with the same name")
        md.extend(f"- `{h.display}` — {h.url}" for h in same_name[:5])
    return {
        "markdown": "\n".join(md).rstrip(),
        "data": {
            "symbol": symbol,
            "best": {
                "name": hit.name, "kind": "function", "owner": hit.owner,
                "url": hit.url, "signature": signature, "documentation": documentation,
            },
            "hits": [
                {"name": h.name, "kind": h.kind, "owner": h.owner, "url": h.url}
                for h in hits
            ],
        },
    }


async def tool_lookup_php_api(
    docs: MoodleDocs, symbol: str, limit: int = 5, component: str | None = None,
) -> dict[str, Any]:
    """Resolve a PHP symbol to its signature and docblock on phpdoc.moodledev.io."""
    symbol = (symbol or "").strip()[:MAX_QUERY_LEN]
    if not symbol:
        return {"markdown": "Error: symbol is required.", "data": {"error": "empty-symbol"}}
    _owner_hint, member = phpdoc.split_symbol(symbol)
    hits = await phpdoc.find_symbol(docs, symbol, limit=limit)

    # Moodle's procedural API (has_capability, get_string, …) lives on component
    # group pages that no member index covers, so it needs a separate lookup.
    # Class members that merely share the name would otherwise win outright.
    global_result = None
    components = [component] if component else []
    if not components:
        known = phpdoc.COMMON_GLOBALS.get(member)
        if known:
            components = [known]
        elif not any(h.name.lower() == member.lower() for h in hits):
            # Nothing matched the name exactly, so the catch-all group is worth
            # the larger fetch.
            components = list(phpdoc.GLOBAL_FALLBACK_COMPONENTS)
    for comp in components:
        global_result = await phpdoc.find_global(docs, member, comp)
        if global_result is not None:
            break

    if global_result is not None:
        return _render_global(symbol, member, global_result, hits)

    if not hits:
        hint = (
            ""
            if component
            else (
                " If it is one of Moodle's global functions, pass `component` "
                "(e.g. component='core_access' for has_capability) — those are "
                "documented per component, not in the class index."
            )
        )
        return {
            "markdown": (
                f"No PHP symbol matching `{symbol}` in the Moodle phpdoc index.\n\n"
                "Tips: methods are indexed by their own name (`get_records_sql`, "
                "not `$DB->get_records_sql`); classes by their short or fully "
                "qualified name. Only Moodle core and its bundled libraries are "
                f"documented — third-party plugins are not.{hint}"
            ),
            "data": {"symbol": symbol, "hits": []},
        }
    best = hits[0]
    detail = await phpdoc.describe(docs, best)

    md: list[str] = [f"# `{best.display}`", "", best.url, ""]
    if best.kind == "member":
        signature = str(detail.get("signature") or "")
        documentation = str(detail.get("documentation") or "")
        if signature:
            md.extend(["```php", signature, "```", ""])
        if documentation:
            md.extend([documentation, ""])
        if not signature and not documentation:
            md.append("_No signature published for this member; open the URL above._")
            md.append("")
    else:
        description = str(detail.get("description") or "")
        if description:
            md.extend([description, ""])
        methods = detail.get("methods") or []
        if isinstance(methods, list) and methods:
            md.append("## Members")
            md.extend(f"- `{m}`" for m in methods[:40])
            md.append("")

    others = hits[1:]
    if others:
        md.append("## Other matches")
        for h in others:
            md.append(f"- `{h.display}` — {h.url}")

    return {
        "markdown": "\n".join(md).rstrip(),
        "data": {
            "symbol": symbol,
            "best": {
                "name": best.name,
                "kind": best.kind,
                "owner": best.owner,
                "url": best.url,
                **detail,
            },
            "hits": [
                {"name": h.name, "kind": h.kind, "owner": h.owner, "url": h.url}
                for h in hits
            ],
        },
    }


# ---- get_hooks_api_listeners ----

HOOKS_INDEX = f"{BASE_URL}/docs/apis/core/hooks"


async def tool_hooks_listeners(docs: MoodleDocs) -> dict[str, Any]:
    candidates = [
        f"{BASE_URL}/docs/apis/core/hooks",
        f"{BASE_URL}/docs/apis/core/hooks/index",
        f"{BASE_URL}/docs/apis/core/hooks/coreHooks",
    ]
    last_err: Exception | None = None
    html = ""
    for u in candidates:
        try:
            html = await docs.fetch_full(u)
            break
        except httpx.HTTPError as e:
            last_err = e
    if not html:
        urls = await docs._load_sitemap()
        hook_urls = [u for u in urls if "/hooks" in u]
        return {
            "markdown": (
                "Hooks index page not directly reachable. "
                f"Last error: {last_err}. Try one of these:\n\n"
                + "\n".join(f"- {u}" for u in hook_urls[:20])
            ),
            "data": {"index_unavailable": True, "candidate_urls": hook_urls[:20]},
        }
    title, excerpt, headings = extract_page(html, excerpt_len=12000)
    hook_classes = sorted(set(re.findall(r"\\([A-Za-z_][A-Za-z0-9_\\]*hook[A-Za-z0-9_]*)",
                                          excerpt, re.IGNORECASE)))
    md = [f"# {title or 'Moodle Hooks API'}", "", *(
        ["Detected hook classes:", *(f"- `{h}`" for h in hook_classes), ""]
        if hook_classes else []
    ), "## Page excerpt", "", excerpt]
    return {
        "markdown": "\n".join(md).rstrip(),
        "data": {
            "title": title,
            "headings": list(headings),
            "hook_classes": hook_classes,
            "excerpt": excerpt,
        },
    }


# ---- get_capability_docs ----

async def tool_capability_docs(
    docs: MoodleDocs, component: str | None = None, version: str | None = None,
) -> dict[str, Any]:
    query = "access capability"
    if component:
        query = f"{component} access capability"
    hits = await docs.search(query, limit=6, version=version)
    md = ["# Capability documentation", ""]
    if component:
        md.append(f"Filtered for component: `{component}`")
        md.append("")
    if version:
        md.append(f"Docs version: `{version}`")
        md.append("")
    md.append(format_results(hits))
    md.append("")
    md.append("## Quick reference")
    md.append("- Declare capabilities in `db/access.php`.")
    md.append("- Check via `has_capability($cap, $context)` or `require_capability(...)`.")
    md.append("- Risk bitmask: `RISK_SPAM`, `RISK_PERSONAL`, `RISK_XSS`, `RISK_CONFIG`, `RISK_MANAGERS`, `RISK_DATALOSS`.")
    return {
        "markdown": "\n".join(md),
        "data": {
            "hits": hits_to_dicts(hits), "component": component, "version": version,
        },
    }


# ---- lookup_db_xmldb ----

async def tool_xmldb(
    docs: MoodleDocs, query: str, version: str | None = None,
) -> dict[str, Any]:
    q = f"xmldb database {query}"
    hits = await docs.search(q, limit=5, version=version)
    md = ["# XMLDB / database lookup", "", f"Query: `{query}`", ""]
    if version:
        md.extend([f"Docs version: `{version}`", ""])
    md.append(format_results(hits))
    return {
        "markdown": "\n".join(md),
        "data": {"hits": hits_to_dicts(hits), "version": version},
    }


# ---- list_plugin_types ----

PLUGIN_TYPE_HINTS = {
    "mod": "Activity modules (assignments, quizzes, forums).",
    "block": "Sidebar / dashboard blocks.",
    "local": "Catch-all for site-wide customisations.",
    "theme": "Visual themes.",
    "filter": "Text filters applied to content output.",
    "format": "Course formats (topics, weeks, grid, etc.).",
    "auth": "Authentication plugins.",
    "enrol": "Enrolment plugins.",
    "qtype": "Question types for the quiz module.",
    "qbehaviour": "Question behaviour plugins.",
    "qbank": "Question bank plugins.",
    "report": "Site / course reports.",
    "tool": "Admin tools (under admin/tool/...).",
    "repository": "File repository plugins.",
    "portfolio": "Portfolio export plugins.",
    "atto": "Atto editor plugins.",
    "tinymce": "TinyMCE editor plugins (legacy).",
    "editor": "Editor plugins (host).",
    "antivirus": "Antivirus scanners.",
    "availability": "Availability conditions.",
    "calendartype": "Calendar type plugins.",
    "cachestore": "MUC cache stores.",
    "cachelock": "MUC cache locks.",
    "communication": "Communication providers (Matrix, etc.).",
    "contentbank": "Content bank content types.",
    "customfield": "Custom field types.",
    "dataformat": "Data export formats.",
    "fileconverter": "File converters (PDF, etc.).",
    "h5plib": "H5P libraries.",
    "media": "Media players.",
    "message": "Message output plugins.",
    "mlbackend": "ML analytics backends.",
    "mnetservice": "MNet services (legacy).",
    "paygw": "Payment gateways.",
    "plagiarism": "Plagiarism detectors.",
    "profilefield": "User profile field types.",
    "search": "Global search engines.",
    "webservice": "Web-service protocols.",
    "workshopallocation": "Workshop allocators.",
    "workshopeval": "Workshop evaluators.",
    "workshopform": "Workshop grading strategies.",
}


async def tool_plugin_types(docs: MoodleDocs) -> dict[str, Any]:
    urls = await docs._load_sitemap()
    plugin_urls: dict[str, list[str]] = {}
    for u in urls:
        m = re.search(r"/docs/apis/plugintypes/([^/]+)", u)
        if m:
            plugin_urls.setdefault(m.group(1), []).append(u)
    rows = []
    seen = set()
    for ptype in sorted(set(list(PLUGIN_TYPE_HINTS) + list(plugin_urls))):
        seen.add(ptype)
        hint = PLUGIN_TYPE_HINTS.get(ptype, "")
        url = plugin_urls.get(ptype, [None])[0]
        rows.append({"type": ptype, "description": hint, "doc_url": url})
    md = ["# Moodle plugin types", "", "| Type | Description | Docs |", "| --- | --- | --- |"]
    for r in rows:
        link = f"[link]({r['doc_url']})" if r["doc_url"] else "—"
        md.append(f"| `{r['type']}` | {r['description']} | {link} |")
    return {"markdown": "\n".join(md), "data": {"plugin_types": rows}}


# ---- get_version_info ----

# Loose fallback: "Moodle 4.5 LTS" / "Moodle 4.5 (LTS)", or a bare "5.3 (LTS)"
# as the releases table renders it.
_VERSION_RE = re.compile(
    r"Moodle\s+(?P<v1>[0-9]+\.[0-9]+(?:\.[0-9]+)?)(?:[^A-Za-z0-9]+(?P<lts1>LTS))?"
    r"|(?P<v2>[0-9]+\.[0-9]+)\s*\((?P<lts2>LTS)\)",
    re.IGNORECASE,
)

_DATE = r"\d{1,2}\s+[A-Za-z]+\s+\d{4}"
# The "Version support" table, flattened to text by the extractor:
#   4.5 (LTS) Current security 7 October 2024 6 October 2025 4 October 2027
_SUPPORT_ROW_RE = re.compile(
    rf"(?P<version>\d+\.\d+)\s*(?P<lts>\(LTS\))?\s+"
    rf"(?P<status>Current stable|Current security|Future release|Future stable|"
    rf"Future security|Past stable|Past security)\s+"
    rf"(?P<released>{_DATE})\s+(?P<general_ends>{_DATE})\s+(?P<security_ends>{_DATE})",
    re.IGNORECASE,
)


def _parse_release_date(value: str) -> date | None:
    try:
        return datetime.strptime(value.strip(), "%d %B %Y").date()
    except ValueError:
        return None


def parse_support_table(text: str) -> list[dict[str, Any]]:
    """Extract the version-support rows from the releases page text."""
    today = date.today()
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in _SUPPORT_ROW_RE.finditer(text):
        version = m.group("version")
        if version in seen:
            continue
        seen.add(version)
        security_ends = _parse_release_date(m.group("security_ends"))
        general_ends = _parse_release_date(m.group("general_ends"))
        rows.append({
            "version": version,
            "lts": bool(m.group("lts")),
            "status": m.group("status").strip(),
            "released": m.group("released").strip(),
            "general_support_ends": m.group("general_ends").strip(),
            "security_support_ends": m.group("security_ends").strip(),
            "receives_bugfixes": bool(general_ends and general_ends >= today),
            "receives_security_fixes": bool(security_ends and security_ends >= today),
        })
    rows.sort(key=lambda r: [int(p) for p in r["version"].split(".")], reverse=True)
    return rows


def pick_current_lts(rows: list[dict[str, Any]], today: date | None = None) -> str | None:
    """Newest LTS that has been released and still gets security fixes."""
    today = today or date.today()
    for r in rows:  # rows are sorted newest first
        if not r["lts"]:
            continue
        released = _parse_release_date(r["released"])
        security_ends = _parse_release_date(r["security_support_ends"])
        if released and released <= today and security_ends and security_ends >= today:
            return r["version"]
    return None


async def tool_version_info(docs: MoodleDocs) -> dict[str, Any]:
    try:
        html = await docs.fetch_full(RELEASES_URL)
    except httpx.HTTPError as e:
        return {
            "markdown": f"Could not reach {RELEASES_URL}: {e}",
            "data": {"error": str(e)},
        }
    _, excerpt, _headings = extract_page(html, excerpt_len=20000)
    supported = parse_support_table(excerpt)

    md = ["# Moodle version support", "", f"Source: {RELEASES_URL}", ""]
    if supported:
        current_lts = pick_current_lts(supported)
        if current_lts:
            md.append(f"Current LTS: **{current_lts}**")
            md.append("")
        md.append("| Version | Status | Released | Bug fixes until | Security fixes until |")
        md.append("| --- | --- | --- | --- | --- |")
        for r in supported:
            label = f"{r['version']}{' (LTS)' if r['lts'] else ''}"
            md.append(
                f"| {label} | {r['status']} | {r['released']} | "
                f"{r['general_support_ends']} | {r['security_support_ends']} |"
            )
        md.append("")
        md.append(
            "Target the oldest version still receiving security fixes when setting "
            "`$plugin->requires`, unless you need a newer API."
        )
        return {
            "markdown": "\n".join(md),
            "data": {"versions": supported, "source": RELEASES_URL},
        }

    # Fall back to loose "Moodle X.Y" scraping if the table markup changed.
    versions: list[dict[str, Any]] = []
    seen_v: set[str] = set()
    for m in _VERSION_RE.finditer(excerpt):
        v = m.group("v1") or m.group("v2")
        if v in seen_v:
            continue
        seen_v.add(v)
        versions.append({"version": v, "lts": bool(m.group("lts1") or m.group("lts2"))})
        if len(versions) >= 8:
            break
    if versions:
        md.append("_Support table not parsed; listing version strings found on the page._")
        md.append("")
        md.append("| Version | LTS |")
        md.append("| --- | --- |")
        for v in versions:
            md.append(f"| {v['version']} | {'yes' if v['lts'] else ''} |")
    else:
        md.append("No version strings parsed — open the page directly: " + RELEASES_URL)
    return {"markdown": "\n".join(md), "data": {"versions": versions, "source": RELEASES_URL}}


# ---- search_tracker ----

def _jql_quote(value: str) -> str:
    """Escape a value for embedding in a double-quoted JQL string literal.

    Jira treats backslash and double-quote as special inside quoted strings; an
    unescaped quote breaks the query or lets the caller append JQL clauses.
    """
    return value.replace("\\", "\\\\").replace('"', '\\"')


async def tool_search_tracker(
    docs: MoodleDocs,
    query: str,
    limit: int = 5,
    affects_version: str | None = None,
    fix_version: str | None = None,
) -> dict[str, Any]:
    client = docs.client
    query = (query or "")[:MAX_QUERY_LEN]
    jql_parts = [f'text ~ "{_jql_quote(query)}"']
    if affects_version:
        jql_parts.append(f'affectedVersion = "{_jql_quote(affects_version)}"')
    if fix_version:
        jql_parts.append(f'fixVersion = "{_jql_quote(fix_version)}"')
    params = {
        "jql": " AND ".join(jql_parts) + " ORDER BY updated DESC",
        "fields": "summary,status,resolution,components,updated,versions,fixVersions",
        "maxResults": str(min(max(limit, 1), 25)),
    }
    try:
        resp = await client.get(TRACKER_SEARCH, params=params)
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        return {
            "markdown": f"Tracker search failed: {e}",
            "data": {"error": str(e)},
        }
    issues = payload.get("issues", [])
    rows: list[dict[str, Any]] = []
    for issue in issues:
        f = issue.get("fields", {})
        rows.append({
            "key": issue.get("key"),
            "url": f"{TRACKER_BASE}/browse/{issue.get('key')}",
            "summary": f.get("summary"),
            "status": (f.get("status") or {}).get("name"),
            "resolution": (f.get("resolution") or {}).get("name"),
            "updated": f.get("updated"),
            "affects_versions": [v.get("name") for v in (f.get("versions") or [])],
            "fix_versions": [v.get("name") for v in (f.get("fixVersions") or [])],
        })
    if not rows:
        return {
            "markdown": f"No tracker results for `{query}`.",
            "data": {"issues": [], "truncated": False},
        }
    md = [f"# Moodle tracker results for `{query}`", ""]
    for r in rows:
        md.append(f"### {r['key']} — {r['summary']}")
        md.append(r["url"])
        md.append(
            f"Status: {r['status']} · Resolution: {r['resolution'] or '—'} · "
            f"Updated: {r['updated']}"
        )
        if r["fix_versions"]:
            md.append(f"Fix versions: {', '.join(r['fix_versions'])}")
        md.append("")
    # /search/jql pages by nextPageToken and reports isLast instead of total.
    truncated = payload.get("isLast") is False or len(rows) >= int(params["maxResults"])
    return {
        "markdown": "\n".join(md).rstrip(),
        "data": {"issues": rows, "truncated": truncated},
    }


# ---- get_tracker_issue ----

_ISSUE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")


async def tool_get_tracker_issue(
    docs: MoodleDocs, issue_key: str, include_comments: bool = True,
) -> dict[str, Any]:
    """Fetch one tracker issue by key — description and comments, not a search."""
    key = (issue_key or "").strip().upper()
    if not _ISSUE_KEY_RE.match(key):
        return {
            "markdown": f"Error: {issue_key!r} is not a tracker issue key (e.g. MDL-12345).",
            "data": {"error": "bad-issue-key", "issue_key": issue_key},
        }
    fields = (
        "summary,status,resolution,description,components,created,updated,"
        "priority,versions,fixVersions,issuetype"
    )
    # Jira returns fields.comment only when "comment" is requested explicitly.
    if include_comments:
        fields += ",comment"
    params = {"fields": fields}
    try:
        resp = await docs.client.get(f"{TRACKER_ISSUE}/{key}", params=params)
        if resp.status_code == 404:
            return {
                "markdown": f"Tracker issue `{key}` not found.",
                "data": {"error": "not-found", "issue_key": key},
            }
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        return {
            "markdown": f"Could not fetch `{key}`: {e}",
            "data": {"error": str(e), "issue_key": key},
        }
    f = payload.get("fields", {}) or {}
    url = f"{TRACKER_BASE}/browse/{key}"
    status = (f.get("status") or {}).get("name")
    resolution = (f.get("resolution") or {}).get("name")
    fix_versions = [v.get("name") for v in (f.get("fixVersions") or [])]
    affects = [v.get("name") for v in (f.get("versions") or [])]
    components = [c.get("name") for c in (f.get("components") or [])]
    description = (f.get("description") or "").strip()

    comments: list[dict[str, Any]] = []
    if include_comments:
        raw = (payload.get("fields", {}).get("comment") or {}).get("comments") or []
        for c in raw[-5:]:
            comments.append({
                "author": ((c.get("author") or {}).get("displayName")),
                "created": c.get("created"),
                "body": (c.get("body") or "")[:1500],
            })

    md = [f"# {key} — {f.get('summary') or '(no summary)'}", "", url, ""]
    md.append(
        f"**Status:** {status or '—'} · **Resolution:** {resolution or 'unresolved'} · "
        f"**Type:** {(f.get('issuetype') or {}).get('name') or '—'} · "
        f"**Priority:** {(f.get('priority') or {}).get('name') or '—'}"
    )
    if affects:
        md.append(f"**Affects:** {', '.join(v for v in affects if v)}")
    if fix_versions:
        md.append(f"**Fix versions:** {', '.join(v for v in fix_versions if v)}")
    if components:
        md.append(f"**Components:** {', '.join(c for c in components if c)}")
    md.append(f"**Updated:** {f.get('updated') or '—'}")
    if description:
        md.extend(["", "## Description", "", description[:6000]])
    if comments:
        md.extend(["", "## Recent comments"])
        for c in comments:
            md.append(f"\n**{c['author'] or 'unknown'}** ({c['created']}):\n\n{c['body']}")
    return {
        "markdown": "\n".join(md).rstrip(),
        "data": {
            "key": key,
            "url": url,
            "summary": f.get("summary"),
            "status": status,
            "resolution": resolution,
            "affects_versions": affects,
            "fix_versions": fix_versions,
            "components": components,
            "updated": f.get("updated"),
            "created": f.get("created"),
            "description": description,
            "comments": comments,
        },
    }


# ---- Moodle Web Services tools (opt-in via MOODLE_URL + MOODLE_TOKEN) ----

async def tool_list_ws_functions(
    docs: MoodleDocs, name_contains: str | None = None, limit: int = 100,
) -> dict[str, Any]:
    if not ws.configured():
        return {
            "markdown": (
                "Moodle WS not configured. Set `MOODLE_URL` and `MOODLE_TOKEN` "
                "environment variables to enable."
            ),
            "data": {"error": "not-configured"},
        }
    try:
        functions = await ws.list_functions(docs.client)
    except (ws.WSConfigError, ws.WSCallError) as e:
        return {
            "markdown": f"WS error: {e}",
            "data": {"error": str(e)},
        }
    if not functions:
        return {
            "markdown": "No WS functions returned for this token.",
            "data": {"functions": []},
        }
    total = len(functions)
    needle = (name_contains or "").strip().lower()
    if needle:
        functions = [f for f in functions if needle in str(f.get("name", "")).lower()]
    matched = len(functions)
    limit = max(1, limit)
    shown = functions[:limit]

    md = ["# Moodle WS functions available to this token", ""]
    if needle:
        md.append(f"Matching `{needle}`: **{matched}** of {total} total.")
    else:
        md.append(f"Total: **{total}**")
    md.append("")
    if not shown:
        md.append(f"No function name contains `{needle}`.")
        return {
            "markdown": "\n".join(md),
            "data": {"functions": [], "total": total, "matched": 0},
        }
    md.append("| Function | Version | Writes |")
    md.append("| --- | --- | --- |")
    for fn in shown:
        name = str(fn.get("name") or "?")
        version = fn.get("version") or ""
        writes = "" if ws.is_read_only(name) else "yes"
        md.append(f"| `{name}` | {version} | {writes} |")
    if matched > len(shown):
        md.append("")
        md.append(f"_(showing {len(shown)} of {matched} — narrow with name_contains)_")
    return {
        "markdown": "\n".join(md),
        "data": {
            "functions": shown,
            "total": total,
            "matched": matched,
            "name_contains": name_contains,
        },
    }


async def tool_call_ws_function(
    docs: MoodleDocs, function: str, args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not ws.configured():
        return {
            "markdown": (
                "Moodle WS not configured. Set `MOODLE_URL` and `MOODLE_TOKEN` "
                "environment variables to enable."
            ),
            "data": {"error": "not-configured"},
        }
    try:
        payload = await ws.call(docs.client, function, args or {})
    except ws.WSPolicyError as e:
        return {
            "markdown": f"Refused: {e}",
            "data": {"error": str(e), "function": function, "refused_by": "policy"},
        }
    except (ws.WSConfigError, ws.WSCallError) as e:
        return {
            "markdown": f"WS call `{function}` failed: {e}",
            "data": {"error": str(e), "function": function},
        }
    summary = _summarize_ws_payload(payload)
    return {
        "markdown": f"# `{function}` result\n\n{summary}",
        "data": {"function": function, "result": payload},
    }


# ---- list_upcoming_deadlines ----

_DAY = 86400
_TIMELINE_PAGE = 50  # Moodle caps limitnum at 50 per call
_DEADLINES_MAX = 200


async def tool_upcoming_deadlines(
    docs: MoodleDocs,
    days: int = 30,
    overdue_days: int = 7,
    limit: int = 50,
    now: float | None = None,
) -> dict[str, Any]:
    """Pending activities from the user's Moodle timeline (read-only).

    Wraps core_calendar_get_action_events_by_timesort — the same source as
    the Dashboard "Timeline" block, so only items still actionable by the
    token's user (e.g. assignments not yet submitted) are returned. Pages
    through results with `aftereventid` when `limit` exceeds one page.
    """
    if not ws.configured():
        return {
            "markdown": (
                "Moodle WS not configured. Set `MOODLE_URL` and `MOODLE_TOKEN` "
                "environment variables to enable."
            ),
            "data": {"error": "not-configured"},
        }
    assert docs._client is not None
    days = max(1, min(int(days), 365))
    overdue_days = max(0, min(int(overdue_days), 365))
    limit = max(1, min(int(limit), _DEADLINES_MAX))
    now_ts = int(now if now is not None else time.time())
    args: dict[str, Any] = {
        "timesortfrom": now_ts - overdue_days * _DAY,
        "timesortto": now_ts + days * _DAY,
        "limittononsuspendedevents": True,
    }
    raw: list[dict[str, Any]] = []
    truncated = False
    try:
        while len(raw) < limit:
            page_size = min(_TIMELINE_PAGE, limit - len(raw))
            payload = await ws.call(
                docs._client,
                "core_calendar_get_action_events_by_timesort",
                {**args, "limitnum": page_size},
            )
            page = (payload.get("events") if isinstance(payload, dict) else None) or []
            raw.extend(page)
            last_id = payload.get("lastid") if isinstance(payload, dict) else None
            if len(page) < page_size or not last_id or last_id == args.get("aftereventid"):
                break
            args["aftereventid"] = last_id
        else:
            truncated = True
    except (ws.WSConfigError, ws.WSCallError) as e:
        return {
            "markdown": f"WS error: {e}",
            "data": {"error": str(e)},
        }
    events = [_deadline_from_event(ev, now_ts) for ev in raw[:limit]]
    events.sort(key=lambda d: d["timesort"])
    if not events:
        return {
            "markdown": (
                f"No pending deadlines in the next {days} day(s) "
                f"(or overdue in the last {overdue_days})."
            ),
            "data": {"deadlines": []},
        }
    md = ["# Upcoming Moodle deadlines", ""]
    md.append(f"**{len(events)}** pending item(s).")
    md.append("")
    md.append("| Due | Course | Activity | Status |")
    md.append("| --- | --- | --- | --- |")
    for d in events:
        due = datetime.fromtimestamp(d["timesort"]).astimezone().strftime("%a %Y-%m-%d %H:%M")
        activity = _md_cell(d["name"])
        if d["url"]:
            activity = f"[{activity}]({d['url']})"
        status = "**overdue**" if d["overdue"] else _md_cell(d["action"])
        md.append(f"| {due} | {_md_cell(d['course'])} | {activity} | {status} |")
    if truncated:
        md.append(f"\n_(limit of {limit} reached — narrow `days` or raise `limit`)_")
    return {
        "markdown": "\n".join(md),
        "data": {"deadlines": events, "truncated": truncated},
    }


def _deadline_from_event(ev: dict[str, Any], now_ts: int) -> dict[str, Any]:
    course = ev.get("course") or {}
    action = ev.get("action") or {}
    timesort = int(ev.get("timesort") or ev.get("timestart") or 0)
    return {
        "id": ev.get("id"),
        "name": ev.get("activityname") or ev.get("name") or "?",
        "event": ev.get("name") or "",
        "module": ev.get("modulename") or "",
        "course": course.get("fullname") or course.get("shortname") or "",
        "timesort": timesort,
        "due": datetime.fromtimestamp(timesort, tz=timezone.utc).isoformat(),
        "overdue": bool(ev.get("overdue", timesort < now_ts)),
        "action": action.get("name") or "",
        "url": ev.get("url") or "",
    }


def _md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _summarize_ws_payload(payload: Any) -> str:
    if payload is None:
        return "_null_"
    if isinstance(payload, list):
        return f"List of {len(payload)} item(s)."
    if isinstance(payload, dict):
        keys = ", ".join(f"`{k}`" for k in list(payload.keys())[:12])
        return f"Object with keys: {keys}"
    return f"Scalar: `{payload}`"


__all__ = [
    "DocHit",
    "parse_support_table",
    "tool_call_ws_function",
    "tool_capability_docs",
    "tool_fetch_page",
    "tool_get_tracker_issue",
    "tool_hooks_listeners",
    "tool_list_ws_functions",
    "tool_lookup_php_api",
    "tool_plugin_types",
    "tool_search_docs",
    "tool_search_tracker",
    "tool_upcoming_deadlines",
    "tool_version_info",
    "tool_xmldb",
]
