"""Centralized URLs, constants, and environment-variable config.

Keeps URL strings in one place so changes to upstream hosts don't ripple
through the codebase. Reads optional environment variables for Moodle
Web Services integration and Algolia DocSearch.
"""
from __future__ import annotations

import os

BASE_URL = "https://moodledev.io"
SITEMAP_URL = f"{BASE_URL}/sitemap.xml"
RELEASES_URL = f"{BASE_URL}/general/releases"
# The Moodle tracker moved to Jira Cloud; tracker.moodle.org now 301s here.
# Jira Cloud removed /rest/api/2/search (410 Gone) in favour of /rest/api/3/search/jql.
TRACKER_BASE = "https://moodle.atlassian.net"
TRACKER_SEARCH = f"{TRACKER_BASE}/rest/api/3/search/jql"
TRACKER_ISSUE = f"{TRACKER_BASE}/rest/api/2/issue"
USER_AGENT = "moodle-mcp/0.4 (+https://github.com/SaadRahman01/moodle-mcp)"

# phpdoc.moodledev.io — Doxygen-generated PHP API reference for Moodle core.
# Only a `main` tree is published; there are no per-release trees.
PHPDOC_BASE = "https://phpdoc.moodledev.io/main"
PHPDOC_CLASS_INDEX = f"{PHPDOC_BASE}/classes.html"
# Doxygen's crawl helper lists every generated page. It is the only published
# route to the group ("topic") pages that hold Moodle's global functions —
# their hashed URLs cannot be derived from the symbol name. Large, so only the
# extracted group map is cached, never the raw document.
PHPDOC_CRAWL = f"{PHPDOC_BASE}/doxygen_crawl.html"

# Hosts fetch_moodle_page will retrieve. Everything else is refused.
ALLOWED_DOC_HOSTS = frozenset({
    "moodledev.io",
    "www.moodledev.io",
    "docs.moodle.org",
    "phpdoc.moodledev.io",
})

def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


DEFAULT_TIMEOUT = _float_env("MOODLE_MCP_TIMEOUT", 15.0)
EXCERPT_LEN = 320
PAGE_TTL = _float_env("MOODLE_MCP_PAGE_TTL", 86400.0)  # 1 day default (was 7)
SITEMAP_TTL = _float_env("MOODLE_MCP_SITEMAP_TTL", 86400.0)
MAX_CONCURRENT_FETCHES = _int_env("MOODLE_MCP_MAX_CONCURRENT", 6)
MAX_RETRIES = _int_env("MOODLE_MCP_MAX_RETRIES", 3)
MAX_QUERY_LEN = 512
PHPDOC_TTL = _float_env("MOODLE_MCP_PHPDOC_TTL", 604800.0)  # 7 days — tied to a build
# Upper bound on pages fetched per search. The reranker can only reorder what
# was fetched, so this is the width of the window it gets to work with.
RERANK_FETCH_MAX = _int_env("MOODLE_MCP_RERANK_FETCH_MAX", 12)
CACHE_MAX_BYTES = _int_env("MOODLE_MCP_CACHE_MAX_BYTES", 256 * 1024 * 1024)


def _bool_env(name: str) -> bool:
    return os.environ.get(name, "").lower() in {"1", "true", "yes"}


# Moodle instance WS settings — opt-in via env.
MOODLE_URL = os.environ.get("MOODLE_URL", "").rstrip("/")
MOODLE_TOKEN = os.environ.get("MOODLE_TOKEN", "")
MOODLE_WS_ALLOW_INSECURE = _bool_env("MOODLE_WS_ALLOW_INSECURE")

# Write policy for call_ws_function. Default is read-only: only functions whose
# names look like reads (see ws.READ_ONLY_PATTERNS) may be invoked. Pointing an
# assistant at a live LMS should not be able to mutate it without an explicit
# opt-in.
MOODLE_WS_ALLOW_WRITES = _bool_env("MOODLE_WS_ALLOW_WRITES")

# Optional explicit allowlist, comma-separated. When set it is authoritative:
# only these function names may be called, regardless of the write policy.
MOODLE_WS_ALLOWLIST = frozenset(
    fn.strip() for fn in os.environ.get("MOODLE_WS_ALLOWLIST", "").split(",") if fn.strip()
)

# Algolia DocSearch fast-path (optional). Falls back to sitemap BM25 if unset.
ALGOLIA_APP_ID = os.environ.get("MOODLE_DOCS_ALGOLIA_APP_ID", "")
ALGOLIA_API_KEY = os.environ.get("MOODLE_DOCS_ALGOLIA_API_KEY", "")
ALGOLIA_INDEX = os.environ.get("MOODLE_DOCS_ALGOLIA_INDEX", "moodledev")
