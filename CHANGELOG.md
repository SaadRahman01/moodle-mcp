# Changelog

All notable changes to this project are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.4.1] — 2026-12-09

### Fixed

- Cache: an entry with `ttl=0` could count as fresh when written and read in
  the same clock tick (seen on Windows). A zero TTL now always revalidates.
- Release workflow can be re-run: skips the MCP Registry publish when the
  version is already listed, and passes `skip-existing` to the PyPI upload.

### Changed

- **PyPI package renamed to `moodle-devtools-mcp`.** `moodle-mcp` on PyPI is an
  unrelated project; `pip install moodle-mcp` never installed this server.
  The console command stays `moodle-mcp`, the import package stays `moodle_mcp`.

### Added

- `server.json` for the official MCP Registry
  (`io.github.SaadRahman01/moodle-mcp`) + README ownership marker.
- Release workflow publishes to the MCP Registry after PyPI (gated by
  `vars.PUBLISH_TO_MCP_REGISTRY`).

### Fixed

- `get_version_info`: "Current LTS" no longer names an LTS whose release date
  is still in the future (new `pick_current_lts()` helper).
- `get_version_info` fallback parser now detects LTS rows rendered as
  `5.3 (LTS)` without a "Moodle" prefix, instead of reporting `lts: false`.

## [0.4.0] — 2026-08-17

### Added

- **`lookup_php_api(symbol, component?, limit=5)`** — real PHP signatures and
  docblocks from `phpdoc.moodledev.io`. Resolves classes, interfaces, traits,
  class methods, and Moodle's global functions. Accepts `has_capability`,
  `moodle_database::get_records_sql`, `$DB->get_record`, or `core\event\base`.
  The site is Doxygen output with content-hashed URLs, so lookups go through the
  published `classes.html` / `functions_func_<letter>.html` indexes (cached for
  a week); global functions, which appear in neither, resolve via a group map
  derived from the crawl index.
- **`get_tracker_issue(issue_key, include_comments=True)`** — one tracker issue
  by key with description, fix versions, and recent comments. Exact, unlike
  free-text `search_tracker`.
- **`list_upcoming_deadlines(days=30, overdue_days=7, limit=50)`** — read-only
  list of pending activities from the user's Dashboard timeline (PR #1).
- **Version support matrix** — `get_version_info` now parses the full release
  table: status, release date, bug-fix and security end dates, and whether each
  version is supported today.
- **Pagination for `fetch_moodle_page`** — an `offset` argument plus `truncated`
  / `next_offset` in the payload, so pages longer than one chunk are fully
  readable instead of silently cut at 8,000 characters.
- **Filtering for `list_ws_functions`** — `name_contains` and `limit`, and a
  column flagging which functions write.
- **Structured tool output** — payloads ship as `structuredContent` on SDKs that
  support it, replacing the duplicated fenced-JSON text block.
- **Streamable HTTP transport** — `moodle-mcp --http --host … --port …`, so one
  instance can back a team. Implemented as a bare ASGI app rather than a
  Starlette mount, which would answer `POST /mcp` with a 307 to `/mcp/`; both
  forms are now served directly. An `http` extra pins `uvicorn` explicitly,
  though the MCP SDK already provides it.
- **`docs.moodle.org` and `phpdoc.moodledev.io`** added to the `fetch_moodle_page`
  host allowlist.
- **New prompts** — `explain-php-api`, `check-version-support`.
- **`version` argument** on `get_capability_docs` and `lookup_db_xmldb`.
- **Disk cache ceiling** — `MOODLE_MCP_CACHE_MAX_BYTES` (default 256 MB), oldest
  entries evicted first, pruned periodically on write.

### Changed

- **Search relevance: reranking now sees a wider window.** Candidates were
  previously sliced to `limit` *before* pages were fetched, so the
  trigram-cosine reranker could only reorder an already-final list and could
  never promote a page the lexical stage ranked below the cut. The window is now
  `min(2 × (offset + limit), MOODLE_MCP_RERANK_FETCH_MAX)`, reranked, then
  sliced. `offset` now pages through ranked results.
- `call_ws_function` is **read-only by default**: functions that are not
  recognisably reads are refused before any request is sent. Opt in with
  `MOODLE_WS_ALLOW_WRITES=1`, or grant specific functions via
  `MOODLE_WS_ALLOWLIST`. Refusals surface as a distinct `WSPolicyError`.
- `get_version_info` output is now a support matrix rather than a version list.
- `MoodleDocs` exposes `ensure_open()` and a `client` property; callers no
  longer reach into `_client` or call `__aenter__` by hand.

### Fixed

- **`search_tracker` broken by the Jira Cloud move.** `tracker.moodle.org` now
  redirects to `moodle.atlassian.net`, where `/rest/api/2/search` returns 410
  Gone. Search now uses `/rest/api/3/search/jql` (PR #2).
- **JQL injection in `search_tracker`.** The query and version filters were
  interpolated unescaped into a quoted JQL string literal, so a `"` let the
  caller close the literal and append arbitrary clauses to the search. Values
  are now escaped.
- **DNS rebinding in the WS SSRF guard.** The guard resolved the host, then
  httpx resolved it again at request time — two lookups a rebinding resolver can
  answer differently. The validated address is now pinned for the request, with
  `Host` and SNI preserved.
- **Non-HTTP URLs bypassed the scheme check in `fetch_moodle_page`.** Anything
  not starting with `http` was treated as a relative path, so
  `file:///etc/passwd` was silently rewritten into a `moodledev.io` URL instead
  of being refused. Relative-vs-absolute is now decided on the parsed scheme.
- `README` no longer claims `call_ws_function` has a function allowlist without
  one existing — it now does.
- Dead branch in `DiskCache.get` where both sides of the TTL comparison returned
  an identical entry.

## [0.3.0]

- Web Services tools (`list_ws_functions`, `call_ws_function`) with SSRF guard.
- Algolia DocSearch fast-path.
- Trigram-cosine reranker.
- `Retry-After` header support.
- Five common-flow prompts.

## [0.2.0]

- MCP resources, prompts, tool annotations, progress notifications.
- Disk cache with conditional GET.

## [0.1.0]

- Initial release: sitemap-backed `moodledev.io` search and page fetch.
