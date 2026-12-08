"""PHP API reference lookup against phpdoc.moodledev.io.

moodledev.io explains concepts; it does not carry signatures. The question a
Moodle developer actually gets stuck on — "what arguments does
`moodle_database::get_records_sql` take, and what does it return?" — is only
answerable from the Doxygen build at phpdoc.moodledev.io. This module makes
that lookup available as a tool.

The site is Doxygen 1.13 output with content-hashed URLs
(`d7/d10/classcore__admin_1_1table_1_1plugin__management__table.html`), so
symbol names cannot be turned into URLs directly. Doxygen does publish two
plain-HTML indexes, which is what this module reads:

  * ``classes.html`` — every documented class/interface/trait.
  * ``functions_func_<letter>.html`` — every documented method *and* every
    global function (Moodle's globals are attached to ``group__*`` pages, and
    those group members appear in this index too).

Both are large but static and change only when the docs are rebuilt, so they
are cached on disk for a week. Only a ``main`` tree is published upstream —
there are no per-release trees to select between.
"""
from __future__ import annotations

import html as htmllib
import json
import logging
import re
from dataclasses import dataclass

from .config import PHPDOC_BASE, PHPDOC_CLASS_INDEX, PHPDOC_CRAWL, PHPDOC_TTL
from .docs import MoodleDocs

log = logging.getLogger("moodle_mcp.phpdoc")

# Doxygen emits hrefs as "<2 hex>/<3 hex>/<page>.html".
_CLASS_HREF_RE = re.compile(
    r'href="([0-9a-f]{2}/[0-9a-f]{3}/(?:class|interface|struct)[^"#]*\.html)"[^>]*>([^<]+)<',
    re.IGNORECASE,
)
_LI_RE = re.compile(r"<li>(.*?)</li>", re.DOTALL)
_MEMBER_LINK_RE = re.compile(
    r'<a[^>]*class="el"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.DOTALL,
)
_NBSP_SPLIT_RE = re.compile(r"&#160;\s*:\s*&#160;|&nbsp;\s*:\s*&nbsp;")

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_MEMPROTO_RE = re.compile(r'<div class="memproto">(.*?)</div>', re.DOTALL)
_MEMDOC_RE = re.compile(r'<div class="memdoc">(.*)', re.DOTALL)
_MEMTITLE_RE = re.compile(r'<h2 class="memtitle">', re.DOTALL)
_TITLE_DIV_RE = re.compile(r'<div class="title">(.*?)</div>', re.DOTALL)
_TEXTBLOCK_RE = re.compile(r'<div class="textblock">(.*?)</div>', re.DOTALL)
_MEMBERDECL_RE = re.compile(
    r'<tr class="memitem:[^"]*"[^>]*>(.*?)</tr>', re.DOTALL,
)

# A symbol reference the caller may pass: Foo::bar, Foo->bar, Foo.bar, or bar.
_QUALIFIED_RE = re.compile(r"^(?P<owner>.+?)\s*(?:::|->)\s*(?P<member>[A-Za-z_$][\w$]*)\(?\)?$")

_GROUP_HREF_RE = re.compile(
    r'href="([0-9a-f]{2}/[0-9a-f]{3}/(group__[^"#/]*)\.html)"', re.IGNORECASE,
)

# Moodle's global functions are not in any member index — they are only
# rendered on their component's group page. These mappings are verified against
# the live docs; they save a lookup of the 3 MB catch-all `core` group and, more
# importantly, make the global win over a same-named class method. The URL is
# still resolved from the live crawl, so a docs rebuild cannot invalidate them.
COMMON_GLOBALS: dict[str, str] = {
    "has_capability": "core_access",
    "require_capability": "core_access",
    "require_login": "core_access",
    "send_file": "core_files",
    "require_admin": "core",
    "is_enrolled": "core",
    "get_config": "core",
    "set_config": "core",
    "get_string": "core",
    "get_string_manager": "core",
    "format_string": "core",
    "format_text": "core",
    "clean_param": "core",
    "required_param": "core",
    "optional_param": "core",
    "get_file_storage": "core",
    "purge_all_caches": "core",
}

# Tried when a symbol is not in COMMON_GLOBALS and no class member matched it
# exactly. `core` is Moodle's catch-all group and holds most of the procedural
# API, but its page is large — hence only as a fallback.
GLOBAL_FALLBACK_COMPONENTS: tuple[str, ...] = ("core",)


@dataclass(frozen=True)
class SymbolHit:
    """One documented symbol found in a Doxygen index."""
    name: str
    kind: str          # "class" | "member"
    owner: str         # declaring class/namespace/group, "" for classes
    url: str           # absolute, may carry a #anchor
    score: float

    @property
    def anchor(self) -> str:
        _, _, frag = self.url.partition("#")
        return frag

    @property
    def display(self) -> str:
        if self.kind == "class":
            return self.name
        return f"{self.owner}::{self.name}" if self.owner else self.name


def _clean(fragment: str) -> str:
    return _WS_RE.sub(" ", htmllib.unescape(_TAG_RE.sub(" ", fragment))).strip()


def _absolute(href: str) -> str:
    if href.startswith("http"):
        return href
    return f"{PHPDOC_BASE}/{href.lstrip('/')}"


def split_symbol(symbol: str) -> tuple[str | None, str]:
    """Split 'moodle_database::get_records_sql' into ('moodle_database', 'get_records_sql').

    Returns (None, symbol) when the reference is unqualified. A trailing '()'
    is dropped; namespace separators inside the owner are preserved.
    """
    s = symbol.strip()
    m = _QUALIFIED_RE.match(s)
    if m:
        return m.group("owner").strip(), m.group("member").strip()
    return None, s.removesuffix("()").strip()


def member_index_url(member: str) -> str:
    """Index page holding members whose name starts with the same letter.

    Doxygen splits the member index by first letter; the unsuffixed page holds
    symbols that start with a non-letter (Moodle's ``$property`` entries).
    """
    stripped = member.lstrip("$_")
    first = stripped[:1].lower()
    if first.isalpha():
        return f"{PHPDOC_BASE}/functions_func_{first}.html"
    return f"{PHPDOC_BASE}/functions_func.html"


# ---- Pure parsers (no network) ----

def parse_class_index(html: str) -> list[tuple[str, str]]:
    """Return (class_name, href) pairs from classes.html."""
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for href, name in _CLASS_HREF_RE.findall(html):
        clean_name = htmllib.unescape(name).strip()
        if not clean_name:
            continue
        key = (clean_name, href)
        if key in seen:
            continue
        seen.add(key)
        out.append((clean_name, href))
    return out


def parse_member_index(html: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """Return (member_name, [(owner, href), ...]) from a functions_func_*.html page.

    Entries look like::

        <li>has_capability()&#160;:&#160;<a class="el" href="URL#anchor">owner</a>, ...</li>
    """
    out: list[tuple[str, list[tuple[str, str]]]] = []
    for block in _LI_RE.findall(html):
        head, tail = _partition_entry(block)
        if not head:
            continue
        name = _clean(head).removesuffix("()").strip()
        if not name:
            continue
        owners: list[tuple[str, str]] = []
        for href, label in _MEMBER_LINK_RE.findall(tail):
            owners.append((_clean(label), href))
        if owners:
            out.append((name, owners))
    return out


def _partition_entry(block: str) -> tuple[str, str]:
    """Split a member-index <li> into its name part and its links part."""
    m = _NBSP_SPLIT_RE.search(block)
    if not m:
        return "", ""
    return block[: m.start()], block[m.end():]


def extract_member_doc(html: str, anchor: str) -> tuple[str, str]:
    """Return (signature, documentation) for the member at `anchor`.

    Doxygen renders each member as an anchor followed by a ``memitem`` block
    holding ``memproto`` (the signature table) and ``memdoc`` (the docblock).
    """
    if not anchor:
        return "", ""
    idx = html.find(f'id="{anchor}"')
    if idx < 0:
        return "", ""
    # The anchor is followed by this member's own <h2 class="memtitle">, then
    # its memitem block. Start the slab at the memitem so the boundary search
    # below finds the *next* member's title rather than this one's.
    start = html.find('<div class="memitem">', idx)
    if start < 0:
        return "", ""
    rest = html[start:]
    nxt = _MEMTITLE_RE.search(rest)
    slab = rest[: nxt.start()] if nxt else rest[:20000]
    proto_m = _MEMPROTO_RE.search(slab)
    signature = _clean(proto_m.group(1)) if proto_m else ""
    signature = re.sub(r"\s+\(", "(", signature)
    signature = re.sub(r"\(\s+", "(", signature)
    signature = re.sub(r"\s+\)", ")", signature)
    doc_m = _MEMDOC_RE.search(slab)
    documentation = _clean(doc_m.group(1)) if doc_m else ""
    return signature, documentation


def parse_group_index(html: str) -> dict[str, str]:
    """Map group page names to their hashed hrefs, from the crawl document."""
    out: dict[str, str] = {}
    for href, name in _GROUP_HREF_RE.findall(html):
        out.setdefault(name.lower(), href)
    return out


def resolve_group(groups: dict[str, str], component: str) -> str | None:
    """Find the group page href for a Moodle component name.

    Accepts 'core_access', 'access', or the raw 'group__core__access' form —
    Doxygen renders `\\` and `_` in group names as doubled underscores.
    """
    comp = component.strip().lower().lstrip("\\")
    if not comp:
        return None
    doxy = comp.replace("_", "__")
    for candidate in (
        comp if comp.startswith("group__") else f"group__{doxy}",
        f"group__core__{doxy}",
    ):
        if candidate in groups:
            return groups[candidate]
    # Fall back to the shortest group whose name ends with the component.
    suffix = f"__{doxy}"
    matches = [n for n in groups if n.endswith(suffix)]
    if matches:
        return groups[min(matches, key=len)]
    return None


def extract_member_doc_by_name(html: str, name: str) -> tuple[str, str]:
    """Find a member on a group page by name rather than by anchor.

    Group members carry `ga`-prefixed anchors that no index exposes, so the
    heading text is the only handle available.
    """
    target = name.lower().removesuffix("()")
    for m in re.finditer(r'<h2 class="memtitle">(.*?)</h2>', html, re.DOTALL):
        heading = _clean(m.group(1)).lstrip("◆ ").strip()
        if heading.lower().removesuffix("()") != target:
            continue
        rest = html[m.end():]
        nxt = _MEMTITLE_RE.search(rest)
        slab = rest[: nxt.start()] if nxt else rest[:20000]
        proto_m = _MEMPROTO_RE.search(slab)
        signature = _clean(proto_m.group(1)) if proto_m else ""
        signature = re.sub(r"\s+\(", "(", signature)
        signature = re.sub(r"\(\s+", "(", signature)
        signature = re.sub(r"\s+\)", ")", signature)
        doc_m = _MEMDOC_RE.search(slab)
        return signature, (_clean(doc_m.group(1)) if doc_m else "")
    return "", ""


def extract_class_doc(html: str, max_methods: int = 40) -> tuple[str, str, list[str]]:
    """Return (title, description, method_signatures) for a class page."""
    title_m = _TITLE_DIV_RE.search(html)
    title = _clean(title_m.group(1)) if title_m else ""
    # Doxygen appends the enclosing namespace as a nav crumb after the heading.
    title = re.sub(
        r"\s*(Class|Interface|Struct|Trait)\s+Reference.*$", "", title, flags=re.IGNORECASE,
    ).strip()
    description = ""
    for block in _TEXTBLOCK_RE.findall(html):
        text = _clean(block)
        if text:
            description = text
            break
    methods: list[str] = []
    for row in _MEMBERDECL_RE.findall(html):
        text = _clean(row)
        if text and text not in methods:
            methods.append(text)
        if len(methods) >= max_methods:
            break
    return title, description, methods


def score_symbol(query: str, name: str, owner: str = "") -> float:
    """Rank an index entry against the requested symbol name."""
    q = query.lower().lstrip("$")
    n = name.lower().lstrip("$")
    if not q or not n:
        return 0.0
    if n == q:
        score = 100.0
    elif n.startswith(q):
        score = 60.0 - min(len(n) - len(q), 30) * 0.5
    elif q in n:
        score = 30.0 - min(len(n) - len(q), 30) * 0.5
    else:
        return 0.0
    # Prefer core over the bundled third-party libraries vendored into Moodle.
    o = owner.lower()
    if o.startswith(("core", "moodle")) or o in {"moodle_database", "moodle_page"}:
        score += 8.0
    if "\\" in owner:
        score += 2.0  # namespaced Moodle code over globals from vendor libs
    return score


def doxy_encode(name: str) -> str:
    """Encode a PHP name the way Doxygen encodes it into a filename.

    Underscores are doubled and namespace separators become `_1_1`, so
    `core\\event\\base` appears in a URL as `classcore__event_1_1base.html`.
    Used to tell same-named classes in different namespaces apart — the index
    display text alone often omits the namespace.
    """
    return name.strip().strip("\\").replace("_", "__").replace("\\", "_1_1").lower()


def score_namespace_match(query: str, href: str) -> float:
    """Bonus when the candidate's URL carries the namespace the caller asked for."""
    if "\\" not in query:
        return 0.0
    encoded = doxy_encode(query)
    return 150.0 if encoded in href.lower() else 0.0


def score_owner_match(owner_hint: str | None, owner: str) -> float:
    """Bonus for an entry whose declaring class matches the caller's hint."""
    if not owner_hint:
        return 0.0
    hint = owner_hint.lower().strip("\\")
    o = owner.lower().strip("\\")
    if o == hint:
        return 200.0
    if o.endswith("\\" + hint) or o.split("\\")[-1] == hint.split("\\")[-1]:
        return 120.0
    if hint in o:
        return 60.0
    return 0.0


# ---- Network-backed lookups ----

async def _get(docs: MoodleDocs, url: str) -> str:
    return await docs._get(url, ttl=PHPDOC_TTL)


_GROUP_CACHE_KEY = "derived::phpdoc-group-index"


async def group_index(docs: MoodleDocs) -> dict[str, str]:
    """Group-page name → href, derived from the crawl document.

    The crawl document is tens of megabytes, so only the derived map is cached.
    Fetched at most once per PHPDOC_TTL, and only when a global-function lookup
    actually needs it.
    """
    cached = docs._cache.get(_GROUP_CACHE_KEY, ttl=PHPDOC_TTL)
    if cached is not None and docs._cache.is_fresh(cached, ttl=PHPDOC_TTL):
        try:
            loaded = json.loads(cached.body)
        except json.JSONDecodeError:
            loaded = None
        if isinstance(loaded, dict):
            return {str(k): str(v) for k, v in loaded.items()}
    log.info("building phpdoc group index from %s", PHPDOC_CRAWL)
    resp = await docs.client.get(PHPDOC_CRAWL, timeout=120.0)
    resp.raise_for_status()
    groups = parse_group_index(resp.text)
    if groups:
        docs._cache.set(_GROUP_CACHE_KEY, json.dumps(groups))
    log.info("phpdoc group index: %d groups", len(groups))
    return groups


async def find_global(
    docs: MoodleDocs, name: str, component: str,
) -> tuple[SymbolHit, str, str] | None:
    """Resolve a global function on its component's group page.

    Returns (hit, signature, documentation), or None when the component or the
    symbol cannot be found.
    """
    try:
        groups = await group_index(docs)
    except Exception as e:  # noqa: BLE001 - the crawl index is best-effort
        log.warning("phpdoc group index unavailable: %s", e)
        return None
    href = resolve_group(groups, component)
    if not href:
        return None
    url = _absolute(href)
    try:
        html = await _get(docs, url)
    except Exception as e:  # noqa: BLE001
        log.warning("phpdoc group page fetch failed: %s", e)
        return None
    signature, documentation = extract_member_doc_by_name(html, name)
    if not signature and not documentation:
        return None
    hit = SymbolHit(
        name=name, kind="function", owner=component, url=url, score=150.0,
    )
    return hit, signature, documentation


async def find_symbol(
    docs: MoodleDocs, symbol: str, limit: int = 5,
) -> list[SymbolHit]:
    """Locate `symbol` in the class and member indexes, best match first."""
    owner_hint, member = split_symbol(symbol)
    hits: list[SymbolHit] = []

    # Members (methods + global functions).
    if member:
        try:
            member_html = await _get(docs, member_index_url(member))
        except Exception as e:  # noqa: BLE001 - index is best-effort
            log.warning("phpdoc member index fetch failed: %s", e)
        else:
            for name, owners in parse_member_index(member_html):
                base = score_symbol(member, name)
                if base <= 0:
                    continue
                for owner, href in owners:
                    hits.append(SymbolHit(
                        name=name,
                        kind="member",
                        owner=owner,
                        url=_absolute(href),
                        score=base + score_owner_match(owner_hint, owner),
                    ))

    # Classes. An unqualified query may name a class; a qualified one names its owner.
    class_query = owner_hint or member
    if class_query:
        try:
            class_html = await _get(docs, PHPDOC_CLASS_INDEX)
        except Exception as e:  # noqa: BLE001
            log.warning("phpdoc class index fetch failed: %s", e)
        else:
            short = class_query.split("\\")[-1]
            for name, href in parse_class_index(class_html):
                score = max(score_symbol(class_query, name), score_symbol(short, name))
                if score <= 0:
                    continue
                score += score_namespace_match(class_query, href)
                # A class hit for a qualified `Owner::member` query is context,
                # not the answer — keep it below the member hits.
                if owner_hint:
                    score *= 0.4
                hits.append(SymbolHit(
                    name=name, kind="class", owner="", url=_absolute(href), score=score,
                ))

    hits.sort(key=lambda h: -h.score)
    deduped: list[SymbolHit] = []
    seen: set[tuple[str, str]] = set()
    for h in hits:
        key = (h.display.lower(), h.url)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(h)
        if len(deduped) >= limit:
            break
    return deduped


async def describe(docs: MoodleDocs, hit: SymbolHit) -> dict[str, object]:
    """Fetch the page for `hit` and pull out its signature/description."""
    page_url = hit.url.split("#")[0]
    try:
        html = await _get(docs, page_url)
    except Exception as e:  # noqa: BLE001
        return {"error": f"could not fetch {page_url}: {e}"}
    if hit.kind == "member":
        signature, documentation = extract_member_doc(html, hit.anchor)
        if not signature and not documentation:
            title, description, _ = extract_class_doc(html)
            return {"title": title, "description": description}
        return {"signature": signature, "documentation": documentation}
    title, description, methods = extract_class_doc(html)
    return {"title": title, "description": description, "methods": methods}
