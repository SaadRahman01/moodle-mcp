# moodle-mcp

<!-- mcp-name: io.github.SaadRahman01/moodle-mcp -->

> Model Context Protocol server for Moodle development. Plug into Claude Code, Claude Desktop, Cursor, Continue, Cline, or any MCP-capable assistant — real PHP API signatures, live `moodledev.io` docs, tracker issues, version support dates, and read-only access to your own Moodle instance, right in your editor.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-compatible-8A2BE2.svg)](https://modelcontextprotocol.io)

Companion to [`claude-moodle-dev`](https://github.com/SaadRahman01/claude-moodle-dev) — that plugin teaches AI assistants the Moodle conventions; this server gives them live access to the canonical docs.

## What you get

Thirteen MCP tools, hardened to survive site redesigns.

**The one that changes your day:** `lookup_php_api` returns the *real* PHP
signature and docblock from `phpdoc.moodledev.io` — 12,000+ classes, every
method, and Moodle's global functions. `moodledev.io` explains concepts; it
does not tell you what `moodle_database::get_records_sql` actually takes.

```
> what does get_records_sql take?

moodle_database::get_records_sql($sql, ?array $params = null,
                                 $limitfrom = 0, $limitnum = 0)  abstract

Get a number of records as an array of objects using a SQL statement.
  string $sql        the SQL select query to execute. The first column of this
                     SELECT statement must be a unique value...
  array  $params     array of sql parameters
  int    $limitfrom  return a subset of records, starting at this point
  int    $limitnum   return a subset comprising this many records in total
Returns: array of objects indexed by first column
```

### Documentation & API reference

| Tool | Purpose |
|------|---------|
| `lookup_php_api(symbol, component?, limit=5)` | **Real PHP signatures + docblocks** from `phpdoc.moodledev.io`. Accepts `has_capability`, `moodle_database::get_records_sql`, `$DB->get_record`, or `core\event\base`. Resolves classes, methods, and global functions. |
| `search_moodle_docs(query, limit=5, offset=0, version?)` | Search `moodledev.io`. Synonym expansion, quoted-phrase boost, BM25 + trigram-cosine rerank over a widened candidate window, pagination, optional version filter. Optional Algolia DocSearch fast-path. |
| `fetch_moodle_page(url, offset=0)` | Pull a page in full — body text + headings, chunked so long pages are fully readable. Accepts `moodledev.io`, `docs.moodle.org`, and `phpdoc.moodledev.io`. |
| `get_hooks_api_listeners()` | Core Hooks API index + detected hook classes. |
| `get_capability_docs(component?, version?)` | Access API lookup with a `RISK_*` quick-reference card. |
| `lookup_db_xmldb(query, version?)` | Focused XMLDB / database schema search. |
| `list_plugin_types()` | Every Moodle plugin type with one-line hints + docs URL. |

### Versions & the tracker

| Tool | Purpose |
|------|---------|
| `get_version_info()` | Full support matrix — release status, release date, when bug-fix and security support end, and whether each version is still supported **today**. Answers "is 4.4 EOL?" and "what should `$plugin->requires` be?" |
| `get_tracker_issue(issue_key, include_comments=True)` | One issue by key, with description, fix versions, and recent comments. Exact — use it whenever you know the MDL number. |
| `search_tracker(query, limit=5, affects_version?, fix_version?)` | Free-text issue search against the Moodle tracker (`moodle.atlassian.net`, formerly `tracker.moodle.org`). |

### Your live Moodle instance

| Tool | Purpose |
|------|---------|
| `list_ws_functions(name_contains?, limit=100)` | Web Services functions available to your token, flagging which ones write. |
| `list_upcoming_deadlines(days=30, overdue_days=7, limit=50)` | Your pending activities (Dashboard timeline): due date, course, activity, link, overdue flag. Read-only. |
| `call_ws_function(function, args)` | Invoke a WS function against a real instance. **Read-only by default** — see below. |

Plus MCP **resources** (`moodle://docs/apis/...`), ten **prompts**
(`moodle-plugin-skeleton`, `explain-php-api`, `check-version-support`,
`diagnose-mdl`, `xmldb-upgrade`, `explain-capability`, `find-endpoint`,
`explain-plugin-type`, `moodle-capability-review`, `moodle-hooks-migration`),
**tool annotations** (`readOnlyHint`, `destructiveHint`), **structured tool
output** (`structuredContent`, so clients get machine-readable data without
paying for a duplicate JSON blob), and **progress notifications**.

No API keys required for docs. Pulls the public sitemap, caches it on disk
(`~/.cache/moodle-mcp/`, size-capped), fetches pages concurrently with retry,
conditional GET, and `Retry-After` support.

## Install

```bash
pipx install moodle-devtools-mcp    # PyPI package name; the command is still `moodle-mcp`
# or, no install step:
uvx --from moodle-devtools-mcp moodle-mcp
```

> **Package name:** the PyPI name `moodle-mcp` belongs to an unrelated project.
> This server is published as **`moodle-devtools-mcp`**. Don't `pip install moodle-mcp`.

Not on PyPI yet? Install straight from GitHub:

```bash
pipx install git+https://github.com/SaadRahman01/moodle-mcp
```

## Wire it up to your assistant

### Claude Desktop

Edit `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or `%APPDATA%\Claude\claude_desktop_config.json` (Windows):

```json
{
  "mcpServers": {
    "moodle": {
      "command": "moodle-mcp"
    }
  }
}
```

Restart Claude Desktop, then try one of these:

- *"What arguments does `moodle_database::get_records_sql` take?"*
- *"Is Moodle 4.4 still supported? What should my plugin require?"*
- *"Scaffold a `local_helloworld` plugin, citing the docs page for each file."*
- *"Triage MDL-79999 for me."*

### Claude Code

```bash
claude mcp add moodle moodle-mcp
```

### Cursor

`~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "moodle": { "command": "moodle-mcp" }
  }
}
```

### Continue.dev

`~/.continue/config.yaml`:

```yaml
mcpServers:
  - name: moodle
    command: moodle-mcp
```

### Cline / Windsurf / any MCP client

Spawn `moodle-mcp` as a stdio MCP server. No extra arguments required.

## Connect it to your own Moodle site

This is the part no other Moodle tooling gives you: your assistant can query a
real instance — list courses, inspect enrolments, check what your new external
function actually returns.

**1. Create a token in Moodle.** As an admin:

- *Site administration → Server → Web services → Overview* and follow the steps
  to enable web services and the REST protocol.
- *Site administration → Server → Web services → Manage tokens → Create token*.
  Pick a user whose permissions you are comfortable exposing — the token can do
  exactly what that user can do, and no more.

**2. Point the server at it:**

```json
{
  "mcpServers": {
    "moodle": {
      "command": "moodle-mcp",
      "env": {
        "MOODLE_URL": "https://moodle.example.edu",
        "MOODLE_TOKEN": "your-token-here"
      }
    }
  }
}
```

**3. Ask for things:**

- *"List the Web Services functions on my instance that mention quiz."*
- *"Fetch course 42 from my Moodle and show me its sections."*
- *"Call my new `local_foo_get_items` function and show the return shape."*

### Writes are off by default

`call_ws_function` refuses anything that is not recognisably a read
(`*_get_*`, `*_search_*`, `core_webservice_get_site_info`, …). Pointing an AI
assistant at a live LMS should not be able to mutate it because of a
misunderstanding.

To allow more, choose the narrowest option that works:

| Setting | Effect |
|---------|--------|
| *(default)* | Read-only. Writes are refused before any request is sent. |
| `MOODLE_WS_ALLOWLIST=core_course_get_courses,core_user_create_users` | Only these functions, reads included. Authoritative — the safest way to grant one specific write. |
| `MOODLE_WS_ALLOW_WRITES=1` | Any function the token can call. Use on a dev site. |

The server also refuses `http://` and any host resolving to a private,
loopback, or cloud-metadata address, and pins the validated IP for the actual
request so a rebinding resolver cannot redirect it. Override for local
development with `MOODLE_WS_ALLOW_INSECURE=1`.

### Environment variables

All optional — the documentation tools need no configuration at all.

| Variable | Purpose |
|----------|---------|
| `MOODLE_URL` | Base URL of a real Moodle instance (https). Enables the WS tools. |
| `MOODLE_TOKEN` | WS token for that instance. |
| `MOODLE_WS_ALLOWLIST` | Comma-separated function names. When set, only these may be called. |
| `MOODLE_WS_ALLOW_WRITES` | `1` to permit non-read functions. Off by default. |
| `MOODLE_WS_ALLOW_INSECURE` | `1` to permit `http://` or private/loopback hosts (local dev only). |
| `MOODLE_DOCS_ALGOLIA_APP_ID` | Algolia DocSearch app ID. Higher-precision recall than sitemap BM25. |
| `MOODLE_DOCS_ALGOLIA_API_KEY` | Algolia public search key. |
| `MOODLE_DOCS_ALGOLIA_INDEX` | Index name (default: `moodledev`). |
| `MOODLE_MCP_PAGE_TTL` | Page cache TTL in seconds (default 86400). |
| `MOODLE_MCP_SITEMAP_TTL` | Sitemap cache TTL (default 86400). |
| `MOODLE_MCP_PHPDOC_TTL` | phpdoc index TTL (default 604800 — it changes only on a docs rebuild). |
| `MOODLE_MCP_CACHE_MAX_BYTES` | Disk cache ceiling (default 256 MB). Oldest entries evicted first. |
| `MOODLE_MCP_RERANK_FETCH_MAX` | Pages fetched per search for reranking (default 12). |
| `MOODLE_MCP_MAX_CONCURRENT` | Fetch concurrency (default 6). |
| `MOODLE_MCP_TIMEOUT` | HTTP timeout in seconds (default 15). |

## CLI

```bash
moodle-mcp                    # stdio MCP server (what editors spawn)
moodle-mcp --version
moodle-mcp --check            # diagnostic: fetch sitemap + sample page, exit
moodle-mcp --clear-cache
moodle-mcp --log-level DEBUG
```

### Serving over HTTP

One instance can back a whole team instead of a per-editor install:

```bash
moodle-mcp --http --host 0.0.0.0 --port 8765
```

Clients connect to `http://your-host:8765/mcp` (with or without a trailing
slash — both are served directly, no redirect). The server needs `uvicorn`,
which the MCP SDK already installs; `pip install 'moodle-devtools-mcp[http]'` pins it
explicitly if you would rather not rely on that.

There is no authentication layer — run it behind whatever your network
already trusts.

## Docker

```bash
docker build -t moodle-mcp .
docker run --rm -i moodle-mcp
```

## How it works

`search_moodle_docs` — no external search index, no API key:

```
   query
     │
     ├── synonym expansion (cap→capability, ws→webservice, hook↔listener)
     ▼
┌──────────────────────────────────────────────────────────┐
│  sitemap.xml → slug/title BM25          (disk-cached)    │
│  …or Algolia DocSearch when credentials are configured   │
└──────────────────────────────────────────────────────────┘
     │  candidate window (wider than the requested limit)
     ▼
┌──────────────────────────────────────────────────────────┐
│  fetch candidates concurrently → extract main text       │
│  conditional GET · retry · Retry-After honoured          │
└──────────────────────────────────────────────────────────┘
     │
     ▼
┌──────────────────────────────────────────────────────────┐
│  trigram-cosine rerank + heading/phrase bonuses          │
│  then slice to offset:limit                              │
└──────────────────────────────────────────────────────────┘
     │
     ▼
   markdown + structuredContent
```

The rerank stage sees a window wider than `limit`, so a page the lexical stage
ranked below the cut can still win — which is where most of the relevance comes
from.

`lookup_php_api` works differently, because `phpdoc.moodledev.io` is Doxygen
output with content-hashed URLs (`d3/d6e/classmoodle__database.html`) that
cannot be derived from a symbol name. It reads the two plain-HTML indexes
Doxygen does publish — `classes.html` and `functions_func_<letter>.html` —
caches them for a week, and extracts the `memproto`/`memdoc` block for the
matched member. Moodle's *global* functions appear in neither index; they are
rendered only on their component's group page, so those are resolved via a
group map derived once from the crawl index and cached.

Only network dependencies: `moodledev.io`, `phpdoc.moodledev.io`, and
`moodle.atlassian.net` (the Moodle tracker).

## Roadmap

- `lookup_capability(name)` — resolve capability → metadata + risk bitmask
- `validate_version_php(path)` — local lint
- Deprecation lookup — "what replaced this in 4.5?"
- Per-release phpdoc trees, if upstream ever publishes them (only `main` exists today)

Vote / request: [open an issue](https://github.com/SaadRahman01/moodle-mcp/issues).

## Development

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest
ruff check .
```

## Contributing

PRs welcome. Add a new tool by:

1. Implementing the backend in `src/moodle_mcp/<your_module>.py`.
2. Registering the tool in `src/moodle_mcp/server.py`.
3. Adding tests in `tests/`.

## License

MIT.

## Credits

Built by [Saad Rahman](https://github.com/SaadRahman01). Companion of [`claude-moodle-dev`](https://github.com/SaadRahman01/claude-moodle-dev). Powered by the [Model Context Protocol](https://modelcontextprotocol.io) and the [Moodle Developer Documentation](https://moodledev.io).
