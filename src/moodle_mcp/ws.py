"""Moodle Web Services client.

Calls a real Moodle instance's REST endpoint with a wstoken. Activated
by setting `MOODLE_URL` + `MOODLE_TOKEN` in the environment.

Security:
  - SSRF guard rejects loopback, link-local, RFC1918, and metadata IPs
    unless `MOODLE_WS_ALLOW_INSECURE=1` is set (for local development).
    Resolution is pinned: the address checked is the address connected to,
    so a rebinding DNS server cannot pass the check then redirect.
  - Function name validated against `^[a-z][a-z0-9_]+$` to prevent
    parameter injection through the wsfunction string.
  - Calls are read-only by default. Functions that do not match a
    read-shaped name are refused unless `MOODLE_WS_ALLOW_WRITES=1`, and an
    explicit `MOODLE_WS_ALLOWLIST` overrides both.
  - HTTPS required unless allow-insecure is set.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx

from . import config
from .config import (
    MOODLE_TOKEN,
    MOODLE_URL,
    MOODLE_WS_ALLOW_INSECURE,
)

_WS_FUNCTION_RE = re.compile(r"^[a-z][a-z0-9_]+$")

# Function names that only read. Moodle's naming is consistent enough that
# these cover the read surface without maintaining a 2000-entry list.
READ_ONLY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"_get_[a-z0-9_]+$"),
    re.compile(r"_get$"),
    re.compile(r"^core_webservice_get_site_info$"),
    re.compile(r"_view_[a-z0-9_]+$"),   # *_view_* are logging-only no-ops
    re.compile(r"_is_[a-z0-9_]+$"),
    re.compile(r"_search_[a-z0-9_]+$"),
    re.compile(r"_check_[a-z0-9_]+$"),
)


class WSConfigError(RuntimeError):
    """MOODLE_URL / MOODLE_TOKEN not set, or URL fails SSRF policy."""


class WSCallError(RuntimeError):
    """Moodle returned an exception payload or transport failed."""


class WSPolicyError(WSCallError):
    """Function refused by the allowlist / read-only policy."""


def configured() -> bool:
    return bool(MOODLE_URL and MOODLE_TOKEN)


def is_read_only(name: str) -> bool:
    return any(p.search(name) for p in READ_ONLY_PATTERNS)


def _resolve(host: str) -> list[str]:
    """Resolve host to its addresses. Raises WSConfigError when unresolvable."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as e:
        raise WSConfigError(f"MOODLE_URL host {host!r} did not resolve: {e}") from e
    seen: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if addr not in seen:
            seen.append(addr)
    return seen


def _is_blocked_ip(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return True
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        return True
    # AWS / GCP / Azure metadata IPs
    return str(ip) in {"169.254.169.254", "fd00:ec2::254"}


def _is_private_ip(host: str) -> bool:
    """True when any address for `host` is private/loopback/metadata."""
    try:
        addrs = _resolve(host)
    except WSConfigError:
        return True  # unresolvable — treat as unsafe
    return any(_is_blocked_ip(a) for a in addrs)


def validate_url(url: str) -> str:
    """Return the normalized URL or raise WSConfigError."""
    resolved, _ = resolve_and_validate_url(url)
    return resolved


def resolve_and_validate_url(url: str) -> tuple[str, str | None]:
    """Validate `url` against the SSRF policy.

    Returns (normalized_url, pinned_ip). The pinned IP is the address that
    passed validation; callers connect to that exact address so a second
    DNS lookup at request time cannot swap in a private target. It is None
    when the insecure override is active (local development).
    """
    if not url:
        raise WSConfigError("MOODLE_URL is not set.")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise WSConfigError(f"MOODLE_URL must be http(s), got: {parsed.scheme}")
    if parsed.scheme == "http" and not MOODLE_WS_ALLOW_INSECURE:
        raise WSConfigError(
            "MOODLE_URL must use https. Set MOODLE_WS_ALLOW_INSECURE=1 to override."
        )
    host = parsed.hostname or ""
    if not host:
        raise WSConfigError("MOODLE_URL has no host.")
    normalized = url.rstrip("/")
    if MOODLE_WS_ALLOW_INSECURE:
        return normalized, None
    # A literal IP needs no pinning — there is no name to rebind.
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if _is_blocked_ip(host):
            raise WSConfigError(
                f"MOODLE_URL host {host!r} is a private/loopback/metadata address. "
                "Refusing for SSRF safety. Set MOODLE_WS_ALLOW_INSECURE=1 to override."
            )
        return normalized, host
    addrs = _resolve(host)
    blocked = [a for a in addrs if _is_blocked_ip(a)]
    if blocked or not addrs:
        raise WSConfigError(
            f"MOODLE_URL host {host!r} resolves to a private/loopback/metadata IP "
            f"({', '.join(blocked) or 'no addresses'}). Refusing for SSRF safety. "
            "Set MOODLE_WS_ALLOW_INSECURE=1 to override."
        )
    return normalized, addrs[0]


def validate_function(name: str) -> str:
    """Check the name is well-formed and permitted by the call policy."""
    if not _WS_FUNCTION_RE.match(name):
        raise WSCallError(f"Invalid Moodle WS function name: {name!r}")
    allowlist = config.MOODLE_WS_ALLOWLIST
    if allowlist:
        if name not in allowlist:
            raise WSPolicyError(
                f"{name!r} is not in MOODLE_WS_ALLOWLIST. "
                f"Permitted: {', '.join(sorted(allowlist))}."
            )
        return name
    if not config.MOODLE_WS_ALLOW_WRITES and not is_read_only(name):
        raise WSPolicyError(
            f"{name!r} is not a recognised read-only function and this server is "
            "in read-only mode. Set MOODLE_WS_ALLOW_WRITES=1 to permit state "
            "changes, or add the function to MOODLE_WS_ALLOWLIST."
        )
    return name


async def call(
    client: httpx.AsyncClient,
    function: str,
    args: dict[str, Any] | None = None,
) -> Any:
    """Invoke a Moodle WS function via REST.

    Returns the decoded JSON body. Raises WSCallError on Moodle exception
    payloads or HTTP failures.
    """
    if not configured():
        raise WSConfigError("MOODLE_URL and MOODLE_TOKEN must be set.")
    base, pinned_ip = resolve_and_validate_url(MOODLE_URL)
    fn = validate_function(function)
    url = f"{base}/webservice/rest/server.php"
    data: dict[str, str] = {
        "wstoken": MOODLE_TOKEN,
        "wsfunction": fn,
        "moodlewsrestformat": "json",
    }
    for k, v in (args or {}).items():
        for fk, fv in _flatten(k, v):
            data[fk] = fv
    url, kwargs = _pin(url, pinned_ip)
    try:
        resp = await client.post(url, data=data, **kwargs)
        resp.raise_for_status()
        payload = resp.json()
    except httpx.HTTPError as e:
        raise WSCallError(f"HTTP error calling {fn}: {e}") from e
    except ValueError as e:
        raise WSCallError(f"Non-JSON response from {fn}: {e}") from e
    if isinstance(payload, dict) and payload.get("exception"):
        raise WSCallError(
            f"Moodle exception: {payload.get('errorcode')} — {payload.get('message')}"
        )
    return payload


def _pin(url: str, ip: str | None) -> tuple[str, dict[str, Any]]:
    """Rewrite `url` to connect to `ip` while preserving Host and SNI.

    Without this the address validated by the SSRF guard and the address httpx
    actually dials are two separate DNS lookups, which a rebinding resolver can
    answer differently.
    """
    if not ip:
        return url, {}
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if not host or host == ip:
        return url, {}
    netloc = f"[{ip}]" if ":" in ip else ip
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    pinned = urlunparse((
        parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment,
    ))
    return pinned, {
        "headers": {"Host": host},
        "extensions": {"sni_hostname": host},
    }


def _flatten(key: str, value: Any) -> list[tuple[str, str]]:
    """Encode nested args using Moodle's bracketed-key convention.

    Example: {"options": {"limit": 5}} -> [("options[limit]", "5")]
    """
    if isinstance(value, dict):
        out: list[tuple[str, str]] = []
        for k, v in value.items():
            out.extend(_flatten(f"{key}[{k}]", v))
        return out
    if isinstance(value, list):
        out = []
        for i, v in enumerate(value):
            out.extend(_flatten(f"{key}[{i}]", v))
        return out
    if isinstance(value, bool):
        return [(key, "1" if value else "0")]
    return [(key, str(value))]


async def list_functions(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Enumerate functions available to the current token via core_webservice_get_site_info."""
    info = await call(client, "core_webservice_get_site_info")
    if not isinstance(info, dict):
        return []
    return list(info.get("functions") or [])
