"""Tests for the WS call policy (read-only default, allowlist) and DNS pinning."""
from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest
import respx

from moodle_mcp import config, ws

# ---- read-only classification ----

@pytest.mark.parametrize("name", [
    "core_course_get_courses",
    "core_webservice_get_site_info",
    "mod_quiz_get_attempt_data",
    "core_enrol_get_enrolled_users",
    "mod_forum_view_forum",
    "core_user_search_identity",
])
def test_read_only_names_recognised(name: str) -> None:
    assert ws.is_read_only(name) is True


@pytest.mark.parametrize("name", [
    "core_course_create_courses",
    "core_user_delete_users",
    "core_group_add_group_members",
    "mod_assign_save_grade",
])
def test_write_names_not_read_only(name: str) -> None:
    assert ws.is_read_only(name) is False


# ---- policy enforcement ----

def test_write_refused_by_default() -> None:
    with patch.object(config, "MOODLE_WS_ALLOW_WRITES", False), \
         patch.object(config, "MOODLE_WS_ALLOWLIST", frozenset()), \
         pytest.raises(ws.WSPolicyError, match="read-only mode"):
        ws.validate_function("core_course_create_courses")


def test_read_permitted_by_default() -> None:
    with patch.object(config, "MOODLE_WS_ALLOW_WRITES", False), \
         patch.object(config, "MOODLE_WS_ALLOWLIST", frozenset()):
        assert ws.validate_function("core_course_get_courses") == "core_course_get_courses"


def test_write_permitted_when_opted_in() -> None:
    with patch.object(config, "MOODLE_WS_ALLOW_WRITES", True), \
         patch.object(config, "MOODLE_WS_ALLOWLIST", frozenset()):
        assert ws.validate_function("core_course_create_courses")


def test_allowlist_is_authoritative_over_reads() -> None:
    """An explicit allowlist blocks even read-shaped functions that are not on it."""
    with patch.object(config, "MOODLE_WS_ALLOW_WRITES", True), \
         patch.object(config, "MOODLE_WS_ALLOWLIST", frozenset({"core_course_get_courses"})):
        assert ws.validate_function("core_course_get_courses")
        with pytest.raises(ws.WSPolicyError, match="not in MOODLE_WS_ALLOWLIST"):
            ws.validate_function("core_user_get_users")


def test_policy_error_is_a_call_error() -> None:
    """Callers catching WSCallError must still catch policy refusals."""
    assert issubclass(ws.WSPolicyError, ws.WSCallError)


def test_malformed_name_still_rejected_before_policy() -> None:
    with patch.object(config, "MOODLE_WS_ALLOW_WRITES", True), \
         pytest.raises(ws.WSCallError, match="Invalid"):
        ws.validate_function("Core_Get; DROP")


# ---- SSRF guard / DNS pinning ----

def test_blocked_ip_detection() -> None:
    assert ws._is_blocked_ip("127.0.0.1") is True
    assert ws._is_blocked_ip("10.0.0.5") is True
    assert ws._is_blocked_ip("169.254.169.254") is True
    assert ws._is_blocked_ip("::1") is True
    assert ws._is_blocked_ip("not-an-ip") is True
    assert ws._is_blocked_ip("93.184.216.34") is False


def test_resolve_and_validate_returns_pinned_ip() -> None:
    with patch.object(ws, "_resolve", return_value=["93.184.216.34"]):
        url, ip = ws.resolve_and_validate_url("https://moodle.example.com/")
    assert url == "https://moodle.example.com"
    assert ip == "93.184.216.34"


def test_any_private_address_blocks_the_host() -> None:
    """A host answering with both a public and a private address is refused."""
    with patch.object(ws, "_resolve", return_value=["93.184.216.34", "127.0.0.1"]), \
         pytest.raises(ws.WSConfigError, match="127.0.0.1"):
        ws.resolve_and_validate_url("https://rebind.example.com/")


def test_unresolvable_host_refused() -> None:
    with patch.object(ws, "_resolve", side_effect=ws.WSConfigError("nope")), \
         pytest.raises(ws.WSConfigError):
        ws.resolve_and_validate_url("https://nx.example.com/")


def test_literal_public_ip_needs_no_pinning_lookup() -> None:
    def _boom(host: str) -> list[str]:
        raise AssertionError("literal IPs must not trigger a DNS lookup")

    with patch.object(ws, "_resolve", _boom):
        url, ip = ws.resolve_and_validate_url("https://93.184.216.34/")
    assert ip == "93.184.216.34"
    assert url.endswith("34")


def test_insecure_override_skips_pinning() -> None:
    with patch.object(ws, "MOODLE_WS_ALLOW_INSECURE", True):
        url, ip = ws.resolve_and_validate_url("http://localhost:8080/")
    assert ip is None
    assert url == "http://localhost:8080"


def test_pin_rewrites_host_and_preserves_sni() -> None:
    url, kwargs = ws._pin("https://moodle.example.com/webservice/rest/server.php",
                          "93.184.216.34")
    assert url == "https://93.184.216.34/webservice/rest/server.php"
    assert kwargs["headers"]["Host"] == "moodle.example.com"
    assert kwargs["extensions"]["sni_hostname"] == "moodle.example.com"


def test_pin_preserves_port() -> None:
    url, _ = ws._pin("https://moodle.example.com:8443/x", "93.184.216.34")
    assert url == "https://93.184.216.34:8443/x"


def test_pin_brackets_ipv6() -> None:
    url, _ = ws._pin("https://moodle.example.com/x", "2606:2800:220:1:248:1893:25c8:1946")
    assert url.startswith("https://[2606:2800:220:1:248:1893:25c8:1946]/")


def test_pin_noop_without_ip() -> None:
    assert ws._pin("https://moodle.example.com/x", None) == ("https://moodle.example.com/x", {})


@pytest.mark.asyncio
@respx.mock
async def test_call_dials_pinned_ip_with_host_header() -> None:
    route = respx.post("https://93.184.216.34/webservice/rest/server.php").mock(
        return_value=httpx.Response(200, json={"sitename": "Test"})
    )
    with patch.object(ws, "MOODLE_URL", "https://moodle.example.com"), \
         patch.object(ws, "MOODLE_TOKEN", "tok"), \
         patch.object(ws, "_resolve", return_value=["93.184.216.34"]):
        async with httpx.AsyncClient() as client:
            await ws.call(client, "core_webservice_get_site_info")
    assert route.called
    assert route.calls[0].request.headers["Host"] == "moodle.example.com"


@pytest.mark.asyncio
async def test_call_refuses_write_before_any_request() -> None:
    """Policy must be enforced without touching the network."""
    with patch.object(ws, "MOODLE_URL", "https://moodle.example.com"), \
         patch.object(ws, "MOODLE_TOKEN", "tok"), \
         patch.object(config, "MOODLE_WS_ALLOW_WRITES", False), \
         patch.object(config, "MOODLE_WS_ALLOWLIST", frozenset()), \
         patch.object(ws, "_resolve", return_value=["93.184.216.34"]):
        async with httpx.AsyncClient() as client:
            with pytest.raises(ws.WSPolicyError):  # noqa: SIM117
                await ws.call(client, "core_course_create_courses")
