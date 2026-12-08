"""MCP server wiring.

Exposes Moodle documentation tools, resources, and prompts.
"""
from __future__ import annotations

import contextlib
import json
import logging
import re
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (
    GetPromptResult,
    Prompt,
    PromptArgument,
    PromptMessage,
    Resource,
    TextContent,
    Tool,
)
from pydantic import AnyUrl

from .config import BASE_URL
from .docs import MoodleDocs
from .tools import (
    tool_call_ws_function,
    tool_capability_docs,
    tool_fetch_page,
    tool_get_tracker_issue,
    tool_hooks_listeners,
    tool_list_ws_functions,
    tool_lookup_php_api,
    tool_plugin_types,
    tool_search_docs,
    tool_search_tracker,
    tool_upcoming_deadlines,
    tool_version_info,
    tool_xmldb,
)

log = logging.getLogger("moodle_mcp")

# ToolAnnotations is only present on newer mcp SDKs; fall back to None.
ToolAnnotations: Any
try:  # pragma: no cover - import shim
    from mcp.types import ToolAnnotations as _ToolAnnotations
    ToolAnnotations = _ToolAnnotations
except ImportError:  # pragma: no cover
    ToolAnnotations = None


def _annotations(*, read_only: bool, open_world: bool = True, destructive: bool = False) -> Any:
    if ToolAnnotations is None:
        return None
    return ToolAnnotations(
        readOnlyHint=read_only,
        openWorldHint=open_world,
        destructiveHint=destructive,
    )


_VERSION_RE = re.compile(r"^\d+\.\d+$")


def _make_tool(
    name: str, description: str, schema: dict[str, Any], *, read_only: bool = True,
    destructive: bool = False, output_schema: dict[str, Any] | None = None,
) -> Tool:
    kwargs: dict[str, Any] = {
        "name": name,
        "description": description,
        "inputSchema": schema,
    }
    ann = _annotations(read_only=read_only, destructive=destructive)
    if ann is not None:
        kwargs["annotations"] = ann
    if output_schema is not None and _SUPPORTS_OUTPUT_SCHEMA:
        kwargs["outputSchema"] = output_schema
    return Tool(**kwargs)


# outputSchema/structuredContent landed after mcp 1.0; degrade to text-only when
# the installed SDK predates them.
_SUPPORTS_OUTPUT_SCHEMA = "outputSchema" in getattr(Tool, "model_fields", {})

# Deliberately without `required`: the same channel carries error payloads, and
# the SDK hard-fails a tool call whose structuredContent misses the schema.
_HITS_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "hits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "title": {"type": "string"},
                    "excerpt": {"type": "string"},
                    "score": {"type": "number"},
                    "headings": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "offset": {"type": "integer"},
        "limit": {"type": "integer"},
        "version": {"type": ["string", "null"]},
        "error": {"type": "string"},
    },
}


TOOLS: list[Tool] = [
    _make_tool(
        "search_moodle_docs",
        (
            "Search the official Moodle developer documentation at moodledev.io. "
            "Returns top matching pages with title, URL, headings, and a short "
            "excerpt. Supports phrase matching with double quotes and synonym "
            "expansion (cap→capability, ws→webservice, hook↔listener, etc.). "
            "Use this for any API, plugin type, Hooks listener, capability, "
            "XMLDB, web service, or developer-facing Moodle concept. "
            "When MOODLE_DOCS_ALGOLIA_APP_ID and _API_KEY env vars are set, "
            "uses Algolia DocSearch for higher-precision recall."
        ),
        {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": 'Natural-language query. Quote phrases for exact match: \'add a "capability"\'.',
                    "maxLength": 512,
                },
                "limit": {
                    "type": "integer", "minimum": 1, "maximum": 10, "default": 5,
                    "description": "Max number of results.",
                },
                "offset": {
                    "type": "integer", "minimum": 0, "default": 0,
                    "description": "Skip this many top results — use for pagination.",
                },
                "version": {
                    "type": "string",
                    "description": "Restrict to a specific Moodle docs version (e.g. '4.4'). Omit for any.",
                    "pattern": r"^\d+\.\d+$",
                },
            },
            "required": ["query"],
        },
        output_schema=_HITS_OUTPUT_SCHEMA,
    ),
    _make_tool(
        "lookup_php_api",
        (
            "Look up the actual PHP signature and docblock for a Moodle class, "
            "method, or global function from phpdoc.moodledev.io. Use this "
            "whenever the question is about concrete parameters, return types, "
            "or what a class exposes — search_moodle_docs explains concepts but "
            "does not carry signatures. Accepts 'has_capability', "
            "'moodle_database::get_records_sql', '$DB->get_record' (the owner "
            "prefix is optional), or a class name like 'core\\\\event\\\\base'. "
            "Covers Moodle core and its bundled libraries; not third-party plugins."
        ),
        {
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "description": (
                        "Class, method, or function name. Qualify with '::' or "
                        "'->' to disambiguate a common method name."
                    ),
                    "maxLength": 512,
                },
                "limit": {
                    "type": "integer", "minimum": 1, "maximum": 10, "default": 5,
                    "description": "Max candidate symbols to report.",
                },
                "component": {
                    "type": "string",
                    "description": (
                        "Component owning a global (non-class) function, e.g. "
                        "'core_access' for has_capability. Only needed for "
                        "Moodle's procedural API, and already known for the "
                        "most common ones."
                    ),
                    "maxLength": 128,
                },
            },
            "required": ["symbol"],
        },
    ),
    _make_tool(
        "fetch_moodle_page",
        (
            "Fetch a single documentation page and return its full extracted "
            "body text + headings. Use after search_moodle_docs when you need "
            "the whole page, not the excerpt. Accepts absolute URLs on "
            "moodledev.io, docs.moodle.org, or phpdoc.moodledev.io, or a "
            "relative moodledev.io path (e.g. /docs/apis/core/hooks). Long "
            "pages are returned in chunks — pass the reported next offset to "
            "continue."
        ),
        {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": (
                        "Absolute URL on an allowed docs host, or a moodledev.io "
                        "path beginning with /docs/..."
                    ),
                    "maxLength": 2048,
                },
                "offset": {
                    "type": "integer", "minimum": 0, "default": 0,
                    "description": "Character offset to resume from for long pages.",
                },
            },
            "required": ["url"],
        },
    ),
    _make_tool(
        "get_hooks_api_listeners",
        (
            "Return the Moodle core Hooks API index — known hook classes and "
            "where listeners are declared. Use when the user asks about hook "
            "callbacks, db/hooks.php, or which hooks are dispatched by core."
        ),
        {"type": "object", "properties": {}},
    ),
    _make_tool(
        "get_capability_docs",
        (
            "Look up Moodle capability/access API docs with a quick-reference "
            "card (db/access.php, has_capability, RISK_* bitmask). Optional "
            "component name (e.g. 'mod_quiz') focuses the search."
        ),
        {
            "type": "object",
            "properties": {
                "component": {
                    "type": "string",
                    "description": "Optional component name to scope the search, e.g. 'mod_quiz'.",
                },
                "version": {
                    "type": "string",
                    "description": "Restrict to a Moodle docs version (e.g. '4.5').",
                    "pattern": r"^\d+\.\d+$",
                },
            },
        },
    ),
    _make_tool(
        "lookup_db_xmldb",
        (
            "Search Moodle XMLDB / database conventions — install.xml schema, "
            "field types (XMLDB_TYPE_*), upgrade.php patterns."
        ),
        {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Field name, table, or concept — e.g. 'foreign key', 'XMLDB_TYPE_TEXT'.",
                    "maxLength": 512,
                },
                "version": {
                    "type": "string",
                    "description": "Restrict to a Moodle docs version (e.g. '4.5').",
                    "pattern": r"^\d+\.\d+$",
                },
            },
            "required": ["query"],
        },
    ),
    _make_tool(
        "list_plugin_types",
        (
            "List all Moodle plugin types with one-line descriptions and a "
            "documentation URL when one exists in the sitemap."
        ),
        {"type": "object", "properties": {}},
    ),
    _make_tool(
        "get_version_info",
        (
            "Return the Moodle version-support matrix from "
            "moodledev.io/general/releases: each version's release status, "
            "initial release date, and when bug-fix and security support end, plus "
            "whether each is still supported today. Use before advising on "
            "$plugin->requires, LTS targets, or whether a version is EOL."
        ),
        {"type": "object", "properties": {}},
    ),
    _make_tool(
        "get_tracker_issue",
        (
            "Fetch one Moodle tracker (moodle.atlassian.net) issue by key (e.g. MDL-12345) with its "
            "full description, status, fix versions, and recent comments. Use "
            "this instead of search_tracker whenever you already know the key — "
            "it is exact and returns far more detail."
        ),
        {
            "type": "object",
            "properties": {
                "issue_key": {
                    "type": "string",
                    "description": "Tracker key, e.g. 'MDL-12345'.",
                    "pattern": r"^[A-Za-z][A-Za-z0-9]+-\d+$",
                    "maxLength": 32,
                },
                "include_comments": {
                    "type": "boolean", "default": True,
                    "description": "Include the most recent comments.",
                },
            },
            "required": ["issue_key"],
        },
    ),
    _make_tool(
        "search_tracker",
        (
            "Search the Moodle tracker (Jira Cloud, moodle.atlassian.net) for issues matching the query. "
            "Returns key, status, resolution, last-updated, and affected/fix "
            "versions. Use when the user asks about known bugs, MDL-XXXX "
            "tickets, or feature requests. Optional version filters scope the "
            "search to a release."
        ),
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Free-text query.", "maxLength": 512},
                "limit": {
                    "type": "integer", "minimum": 1, "maximum": 25, "default": 5,
                },
                "affects_version": {
                    "type": "string",
                    "description": "Jira affectedVersion name, e.g. '4.4'.",
                },
                "fix_version": {
                    "type": "string",
                    "description": "Jira fixVersion name, e.g. '4.4.2'.",
                },
            },
            "required": ["query"],
        },
    ),
    _make_tool(
        "list_ws_functions",
        (
            "List the Moodle Web Services functions available to the configured "
            "instance token (via core_webservice_get_site_info), flagging which "
            "ones write. Requires MOODLE_URL and MOODLE_TOKEN env vars. Filter "
            "with name_contains — a full list is hundreds of rows. Read-only."
        ),
        {
            "type": "object",
            "properties": {
                "name_contains": {
                    "type": "string",
                    "description": (
                        "Case-insensitive substring filter, e.g. 'quiz' or "
                        "'enrol_get'. Strongly recommended."
                    ),
                    "maxLength": 128,
                },
                "limit": {
                    "type": "integer", "minimum": 1, "maximum": 500, "default": 100,
                    "description": "Max rows to return.",
                },
            },
        },
    ),
    _make_tool(
        "list_upcoming_deadlines",
        (
            "List the user's pending Moodle activities (assignments, quizzes, "
            "etc.) from the Dashboard timeline: due date, course, activity and "
            "link. Includes recently overdue items still awaiting action. "
            "Requires MOODLE_URL and MOODLE_TOKEN env vars. Read-only."
        ),
        {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "description": "How many days ahead to look.",
                    "default": 30,
                    "minimum": 1,
                    "maximum": 365,
                },
                "overdue_days": {
                    "type": "integer",
                    "description": "How many days back to include overdue items (0 = none).",
                    "default": 7,
                    "minimum": 0,
                    "maximum": 365,
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum items returned (paged 50 at a time).",
                    "default": 50,
                    "minimum": 1,
                    "maximum": 200,
                },
            },
        },
    ),
    _make_tool(
        "call_ws_function",
        (
            "Call a Moodle Web Services function on the configured instance. "
            "Requires MOODLE_URL and MOODLE_TOKEN env vars. Read-only by "
            "default: functions that are not recognisably reads are refused "
            "unless the operator sets MOODLE_WS_ALLOW_WRITES=1 or lists them in "
            "MOODLE_WS_ALLOWLIST. The token's own capabilities still apply; this "
            "tool performs no privilege escalation."
        ),
        {
            "type": "object",
            "properties": {
                "function": {
                    "type": "string",
                    "description": "WS function name, e.g. core_course_get_courses.",
                    "pattern": r"^[a-z][a-z0-9_]+$",
                    "maxLength": 128,
                },
                "args": {
                    "type": "object",
                    "description": "Function arguments. Nested dicts/lists are flattened to Moodle's bracketed-key form automatically.",
                    "additionalProperties": True,
                },
            },
            "required": ["function"],
        },
        read_only=False,
        destructive=True,
    ),
]


PROMPTS: list[Prompt] = [
    Prompt(
        name="moodle-plugin-skeleton",
        description="Walk me through scaffolding a new Moodle plugin of a given type.",
        arguments=[
            PromptArgument(
                name="plugin_type",
                description="Plugin type, e.g. mod, local, block, qtype.",
                required=True,
            ),
            PromptArgument(
                name="component_name",
                description="Component short name (no prefix), e.g. 'helloworld'.",
                required=True,
            ),
        ],
    ),
    Prompt(
        name="moodle-capability-review",
        description="Review a chunk of Moodle code for correct capability usage.",
        arguments=[
            PromptArgument(name="code", description="Code snippet to review.", required=True),
        ],
    ),
    Prompt(
        name="moodle-hooks-migration",
        description="Help me migrate legacy callbacks/observers to the Hooks API.",
        arguments=[
            PromptArgument(
                name="legacy_callback",
                description="Name of the legacy callback or observer.",
                required=True,
            ),
        ],
    ),
    Prompt(
        name="explain-capability",
        description="Explain a Moodle capability — what it grants, how to check, declaration template.",
        arguments=[
            PromptArgument(
                name="capability",
                description="Capability name, e.g. mod/quiz:attempt or local/foo:view.",
                required=True,
            ),
        ],
    ),
    Prompt(
        name="find-endpoint",
        description="Find the Moodle WS / external function or REST endpoint for a given action (e.g. 'list quiz attempts').",
        arguments=[
            PromptArgument(
                name="action",
                description="Plain-English action, e.g. 'list quiz attempts for a user'.",
                required=True,
            ),
            PromptArgument(
                name="component",
                description="Optional component scope, e.g. mod_quiz.",
                required=False,
            ),
        ],
    ),
    Prompt(
        name="explain-plugin-type",
        description="Explain a Moodle plugin type — purpose, required files, common pitfalls.",
        arguments=[
            PromptArgument(
                name="plugin_type",
                description="Plugin type, e.g. qtype, mod, format, auth.",
                required=True,
            ),
        ],
    ),
    Prompt(
        name="xmldb-upgrade",
        description="Generate an upgrade.php block for an XMLDB schema change.",
        arguments=[
            PromptArgument(
                name="change",
                description="Plain-English change, e.g. 'add column timecompleted to mdl_local_foo'.",
                required=True,
            ),
            PromptArgument(
                name="version",
                description="Target $plugin->version integer, e.g. 2026010100.",
                required=False,
            ),
        ],
    ),
    Prompt(
        name="explain-php-api",
        description="Explain a Moodle PHP class or function — real signature, params, return, usage.",
        arguments=[
            PromptArgument(
                name="symbol",
                description="Class, method, or function, e.g. moodle_database::get_records_sql.",
                required=True,
            ),
        ],
    ),
    Prompt(
        name="check-version-support",
        description="Check which Moodle versions to target for a plugin, and whether one is EOL.",
        arguments=[
            PromptArgument(
                name="target",
                description="Optional version you have in mind, e.g. '4.4'.",
                required=False,
            ),
        ],
    ),
    Prompt(
        name="diagnose-mdl",
        description="Triage a Moodle tracker issue (MDL-XXXXX) — summary, status, fix versions, workaround hints.",
        arguments=[
            PromptArgument(
                name="issue_key",
                description="Tracker issue key, e.g. MDL-12345.",
                required=True,
            ),
        ],
    ),
]


CURATED_RESOURCES: list[tuple[str, str, str]] = [
    ("docs/apis/core/hooks", "Hooks API overview", "Moodle core Hooks API index."),
    ("docs/apis/subsystems/access", "Access / capability API", "Capability declaration and checks."),
    ("docs/apis/plugintypes", "Plugin types index", "List of all Moodle plugin types."),
    ("docs/apis/core/dml", "Data Manipulation Layer", "DML — $DB->get_record, etc."),
    ("docs/apis/subsystems/xmldb", "XMLDB schema docs", "install.xml + upgrade.php patterns."),
    ("docs/apis/core/external", "External (web service) API", "Defining external functions."),
    ("docs/apis/subsystems/task", "Task API", "Scheduled and adhoc tasks."),
    ("docs/apis/subsystems/output", "Output API", "Renderers, templates, theming."),
    ("general/releases", "Moodle releases", "Currently supported versions."),
]


def _wrap(payload: dict[str, Any]) -> Any:
    """Render a tool payload as MCP content.

    When the installed SDK supports it, the structured half is returned as
    `structuredContent` rather than a second fenced-JSON text block — clients
    can consume it directly, and the model is not billed twice for the same
    data. Older SDKs keep the fenced-JSON behaviour.
    """
    md = payload.get("markdown", "")
    data = payload.get("data")
    if data is None:
        return [TextContent(type="text", text=md)]
    if _SUPPORTS_OUTPUT_SCHEMA:
        return ([TextContent(type="text", text=md)], data)
    return [
        TextContent(type="text", text=md),
        TextContent(
            type="text",
            text="```json\n" + json.dumps(data, indent=2, default=str) + "\n```",
        ),
    ]


def _error(message: str) -> Any:
    if _SUPPORTS_OUTPUT_SCHEMA:
        return ([TextContent(type="text", text=message)], {"error": message})
    return [TextContent(type="text", text=message)]


async def _emit_progress(server: Server, progress: float, total: float | None = None) -> None:
    """Best-effort progress notification. Silently noop when no request context."""
    with contextlib.suppress(Exception):
        ctx = server.request_context
        token = ctx.meta.progressToken if ctx and ctx.meta else None
        if token is None:
            return
        await ctx.session.send_progress_notification(token, progress, total)


async def _emit_log(server: Server, level: str, message: str) -> None:
    """Best-effort MCP logging/message notification. Silently noop without context."""
    with contextlib.suppress(Exception):
        ctx = server.request_context
        if ctx is None:
            return
        await ctx.session.send_log_message(level=level, data=message)  # type: ignore[arg-type]


def _new_request_id() -> str:
    import secrets
    return secrets.token_hex(4)


def build_server() -> tuple[Server, MoodleDocs]:
    server: Server = Server("moodle-mcp")
    docs = MoodleDocs()

    @server.list_tools()
    async def _list_tools() -> list[Tool]:
        return TOOLS

    @server.call_tool()
    async def _call_tool(name: str, arguments: dict[str, Any]) -> Any:
        await docs.ensure_open()
        rid = _new_request_id()
        log.info("[%s] tool %s called", rid, name)
        await _emit_log(server, "info", f"[{rid}] {name} started")
        try:
            if name == "search_moodle_docs":
                query = (arguments.get("query") or "").strip()
                if not query:
                    return _error("Error: query is required.")
                version = arguments.get("version")
                if version and not _VERSION_RE.match(str(version)):
                    return _error(
                        f"Error: version must look like '4.4', got {version!r}."
                    )
                await _emit_progress(server, 0.0, 1.0)
                result = await tool_search_docs(
                    docs, query,
                    limit=int(arguments.get("limit", 5)),
                    offset=int(arguments.get("offset", 0)),
                    version=version,
                )
                await _emit_progress(server, 1.0, 1.0)
                return _wrap(result)
            if name == "lookup_php_api":
                symbol = (arguments.get("symbol") or "").strip()
                if not symbol:
                    return _error("Error: symbol is required.")
                await _emit_progress(server, 0.0, 1.0)
                result = await tool_lookup_php_api(
                    docs, symbol,
                    limit=int(arguments.get("limit", 5)),
                    component=arguments.get("component"),
                )
                await _emit_progress(server, 1.0, 1.0)
                return _wrap(result)
            if name == "fetch_moodle_page":
                url = (arguments.get("url") or "").strip()
                if not url:
                    return _error("Error: url is required.")
                await _emit_progress(server, 0.0, 1.0)
                result = await tool_fetch_page(
                    docs, url, offset=int(arguments.get("offset", 0)),
                )
                await _emit_progress(server, 1.0, 1.0)
                return _wrap(result)
            if name == "get_hooks_api_listeners":
                return _wrap(await tool_hooks_listeners(docs))
            if name == "get_capability_docs":
                return _wrap(await tool_capability_docs(
                    docs, arguments.get("component"), version=arguments.get("version"),
                ))
            if name == "lookup_db_xmldb":
                q = (arguments.get("query") or "").strip()
                if not q:
                    return _error("Error: query is required.")
                return _wrap(await tool_xmldb(docs, q, version=arguments.get("version")))
            if name == "list_plugin_types":
                return _wrap(await tool_plugin_types(docs))
            if name == "get_version_info":
                return _wrap(await tool_version_info(docs))
            if name == "search_tracker":
                q = (arguments.get("query") or "").strip()
                if not q:
                    return _error("Error: query is required.")
                return _wrap(await tool_search_tracker(
                    docs, q,
                    limit=int(arguments.get("limit", 5)),
                    affects_version=arguments.get("affects_version"),
                    fix_version=arguments.get("fix_version"),
                ))
            if name == "get_tracker_issue":
                key = (arguments.get("issue_key") or "").strip()
                if not key:
                    return _error("Error: issue_key is required.")
                return _wrap(await tool_get_tracker_issue(
                    docs, key,
                    include_comments=bool(arguments.get("include_comments", True)),
                ))
            if name == "list_ws_functions":
                return _wrap(await tool_list_ws_functions(
                    docs,
                    name_contains=arguments.get("name_contains"),
                    limit=int(arguments.get("limit", 100)),
                ))
            if name == "list_upcoming_deadlines":
                return _wrap(await tool_upcoming_deadlines(
                    docs,
                    days=int(arguments.get("days", 30)),
                    overdue_days=int(arguments.get("overdue_days", 7)),
                    limit=int(arguments.get("limit", 50)),
                ))
            if name == "call_ws_function":
                fn = (arguments.get("function") or "").strip()
                if not fn:
                    return _error("Error: function is required.")
                return _wrap(await tool_call_ws_function(
                    docs, fn, arguments.get("args") or {},
                ))
            raise ValueError(f"Unknown tool: {name}")
        except Exception as e:
            log.exception("[%s] Tool %s failed", rid, name)
            await _emit_log(server, "error", f"[{rid}] {name} failed: {e}")
            return _error(f"Error in {name}: {e}")

    @server.list_resources()
    async def _list_resources() -> list[Resource]:
        out: list[Resource] = []
        for path, name, desc in CURATED_RESOURCES:
            out.append(Resource(
                uri=AnyUrl(f"moodle://{path}"),
                name=name,
                description=desc,
                mimeType="text/markdown",
            ))
        return out

    @server.read_resource()
    async def _read_resource(uri: AnyUrl) -> str:
        s = str(uri)
        if not s.startswith("moodle://"):
            raise ValueError(f"Unsupported scheme: {uri}")
        path = s[len("moodle://"):].strip("/")
        await docs.ensure_open()
        payload = await tool_fetch_page(docs, f"{BASE_URL}/{path}")
        return payload.get("markdown", "")

    @server.list_prompts()
    async def _list_prompts() -> list[Prompt]:
        return PROMPTS

    @server.get_prompt()
    async def _get_prompt(name: str, arguments: dict[str, str] | None) -> GetPromptResult:
        args = arguments or {}
        if name == "moodle-plugin-skeleton":
            plugin_type = args.get("plugin_type", "local")
            comp = args.get("component_name", "example")
            text = (
                f"Scaffold a new Moodle `{plugin_type}_{comp}` plugin. "
                "Use search_moodle_docs and list_plugin_types to confirm the "
                "required files (version.php, db/access.php, db/install.xml, "
                "lang/en/, settings.php where applicable). Show me the minimal "
                "directory tree and the contents of each file, citing the "
                "moodledev.io page that justifies each choice."
            )
        elif name == "moodle-capability-review":
            code = args.get("code", "")
            text = (
                "Review the following Moodle code for capability usage. Check: "
                "(1) every privileged action is guarded by require_capability "
                "or has_capability with the right context, (2) capabilities are "
                "declared in db/access.php with appropriate RISK_* flags, "
                "(3) no hard-coded role assumptions. Use get_capability_docs "
                "and search_moodle_docs to back up findings.\n\n"
                f"```php\n{code}\n```"
            )
        elif name == "moodle-hooks-migration":
            cb = args.get("legacy_callback", "")
            text = (
                f"Migrate the legacy callback `{cb}` to the Moodle Hooks API. "
                "Use get_hooks_api_listeners to find the matching hook class, "
                "then show the new db/hooks.php registration and the listener "
                "method signature."
            )
        elif name == "explain-capability":
            cap = args.get("capability", "")
            text = (
                f"Explain the Moodle capability `{cap}`. Cover: (1) what it "
                "grants, (2) which contexts it applies to, (3) the default "
                "role assignments, (4) any RISK_* flags it typically carries, "
                "(5) a db/access.php declaration template, and (6) the correct "
                "has_capability/require_capability check at the call site. Use "
                "get_capability_docs and search_moodle_docs to ground each "
                "claim; cite the moodledev.io page."
            )
        elif name == "find-endpoint":
            action = args.get("action", "")
            component = args.get("component") or ""
            scope = f" (scope: `{component}`)" if component else ""
            text = (
                f"Find the Moodle endpoint that performs: **{action}**{scope}. "
                "Steps: (1) search_moodle_docs for the action and component, "
                "(2) if MOODLE_URL+MOODLE_TOKEN are set, call list_ws_functions "
                "and filter by name pattern, (3) check the external (WS) API "
                "docs at docs/apis/core/external for the function signature. "
                "Report: function name, required params, return shape, since-"
                "version, and an example invocation via call_ws_function."
            )
        elif name == "explain-plugin-type":
            ptype = args.get("plugin_type", "")
            text = (
                f"Explain the Moodle plugin type `{ptype}`. Cover: (1) what "
                "this plugin type does, (2) directory layout under the Moodle "
                "tree, (3) required files (version.php, language pack, "
                "callbacks), (4) the canonical interface or base class to "
                "extend, (5) common pitfalls and gotchas. Use list_plugin_types "
                "and search_moodle_docs; cite the plugintypes/* page."
            )
        elif name == "xmldb-upgrade":
            change = args.get("change", "")
            version = args.get("version") or "<next-version>"
            text = (
                f"Write the `db/upgrade.php` block needed for: **{change}**. "
                f"Target $plugin->version: `{version}`. Show: (1) the "
                "`if ($oldversion < {version})` guard, (2) the XMLDB editor "
                "operations ($dbman->add_field / rename_table / etc.), (3) the "
                "upgrade_plugin_savepoint call, (4) the matching db/install.xml "
                "delta. Use lookup_db_xmldb to confirm field types and "
                "search_moodle_docs for upgrade conventions. Cite each rule."
            )
        elif name == "explain-php-api":
            symbol = args.get("symbol", "")
            text = (
                f"Explain the Moodle PHP API symbol `{symbol}`. Call "
                "lookup_php_api first — quote the real signature it returns, do "
                "not reconstruct one from memory. Then cover: (1) what it does, "
                "(2) each parameter and its type, (3) the return value and what "
                "an empty/false result means, (4) exceptions it can throw, "
                "(5) a short realistic usage example, (6) any related "
                "search_moodle_docs page that explains the surrounding concept. "
                "If the symbol resolves to several classes, say which one you "
                "picked and why."
            )
        elif name == "check-version-support":
            target = args.get("target") or ""
            focus = f" I am considering targeting `{target}`." if target else ""
            text = (
                "Advise which Moodle version my plugin should target."
                f"{focus} Call get_version_info and use the support table: "
                "(1) list the versions still receiving bug fixes and those on "
                "security-only, (2) name the current LTS, (3) recommend a "
                "`$plugin->requires` value and show the version.php line, "
                "(4) flag it explicitly if the version I named is end-of-life "
                "or security-only, (5) note when my recommendation loses "
                "support. Ground every date in the tool output."
            )
        elif name == "diagnose-mdl":
            key = args.get("issue_key", "")
            text = (
                f"Triage tracker issue `{key}`. Steps: (1) call get_tracker_issue "
                "with the key for the full description, status, resolution, and "
                "fix versions, (2) summarize whether it's open, fixed, won't-fix, "
                "or duplicate, (3) if fixed, list the fix version(s) and use "
                "get_version_info to say whether those releases are out, (4) if "
                "open, suggest a workaround based on the description and recent "
                "comments. Link the tracker URL."
            )
        else:
            raise ValueError(f"Unknown prompt: {name}")
        return GetPromptResult(
            description=name,
            messages=[PromptMessage(
                role="user",
                content=TextContent(type="text", text=text),
            )],
        )

    return server, docs


async def run() -> None:
    """Serve over stdio — the transport every MCP-capable editor speaks."""
    server, docs = build_server()
    try:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
    finally:
        await docs.aclose()


async def run_http(host: str = "127.0.0.1", port: int = 8765, path: str = "/mcp") -> None:
    """Serve over streamable HTTP so one instance can back a whole team.

    Requires the optional `http` extra (`pip install 'moodle-mcp[http]'`).

    Implemented as a bare ASGI app rather than a Starlette mount: mounting adds
    a trailing-slash redirect, so a client configured with `/mcp` gets a 307 on
    every POST and any client that drops the body on redirect breaks.
    """
    try:
        import uvicorn
        from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    except ImportError as e:  # pragma: no cover - depends on optional extra
        raise SystemExit(
            "HTTP transport needs the optional dependencies. Install with:\n"
            "    pip install 'moodle-mcp[http]'"
        ) from e

    server, docs = build_server()
    manager = StreamableHTTPSessionManager(app=server, stateless=True)
    target = "/" + path.strip("/")

    async def asgi(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            async with contextlib.AsyncExitStack() as stack:
                while True:
                    message = await receive()
                    if message["type"] == "lifespan.startup":
                        await stack.enter_async_context(manager.run())
                        await send({"type": "lifespan.startup.complete"})
                    elif message["type"] == "lifespan.shutdown":
                        await docs.aclose()
                        await send({"type": "lifespan.shutdown.complete"})
                        return
            return
        if scope["type"] != "http":
            return
        if scope.get("path", "").rstrip("/") != target.rstrip("/"):
            await send({
                "type": "http.response.start",
                "status": 404,
                "headers": [(b"content-type", b"text/plain; charset=utf-8")],
            })
            await send({"type": "http.response.body", "body": b"Not Found"})
            return
        await manager.handle_request(scope, receive, send)

    log.info("moodle-mcp listening on http://%s:%d%s", host, port, target)
    config = uvicorn.Config(asgi, host=host, port=port, log_level="info")
    await uvicorn.Server(config).serve()
