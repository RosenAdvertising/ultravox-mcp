from __future__ import annotations

import asyncio
import logging
from typing import cast
from unittest.mock import Mock

import pytest
import requests
from mcp import Client
from mcp_types import CallToolResult, TextContent

import ultravox_mcp.server as server_module
from ultravox_mcp.client import (
    ArgumentValidationError,
    AuthenticationError,
    MissingCredentialsError,
    NotFoundError,
    RateLimitError,
    UltravoxClient,
    VendorHTTPError,
)
from ultravox_mcp.setup import verify as verify_module


def _call(name: str, arguments: dict[str, object] | None = None) -> CallToolResult:
    async def call():
        async with Client(server_module.mcp, cache=None) as sdk:
            return await sdk.call_tool(name, arguments or {})

    result = asyncio.run(call())
    assert isinstance(result, CallToolResult)
    return result


def _texts(result: CallToolResult) -> list[str]:
    return [cast(TextContent, part).text for part in result.content]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            MissingCredentialsError(
                "AUTH_FAILED: No Ultravox API key found. Set ULTRAVOX_API_KEY or run ultravox-mcp-setup, then restart the MCP server."
            ),
            "AUTH_FAILED: No Ultravox API key found. Set ULTRAVOX_API_KEY or run ultravox-mcp-setup, then restart the MCP server.",
        ),
        (
            AuthenticationError(
                "AUTH_FAILED: Ultravox rejected the API key (HTTP 401). Re-run ultravox-mcp-setup, then restart the MCP server."
            ),
            "AUTH_FAILED: Ultravox rejected the API key (HTTP 401). Re-run ultravox-mcp-setup, then restart the MCP server.",
        ),
        (
            VendorHTTPError(
                "UPSTREAM_ERROR: Ultravox returned HTTP 502. The service rejected the request. Retry later, and check the record first if this was a write."
            ),
            "UPSTREAM_ERROR: Ultravox returned HTTP 502. The service rejected the request. Retry later, and check the record first if this was a write.",
        ),
        (
            RateLimitError(
                "RATE_LIMITED: Ultravox rate limit reached (HTTP 429) after 3 automatic retries. Retry after 10 seconds."
            ),
            "RATE_LIMITED: Ultravox rate limit reached (HTTP 429) after 3 automatic retries. Retry after 10 seconds.",
        ),
        (
            NotFoundError(
                "NOT_FOUND: Ultravox has no record with that identifier (HTTP 404). Look the ID up again with list_calls or list_tools, then retry."
            ),
            "NOT_FOUND: Ultravox has no record with that identifier (HTTP 404). Look the ID up again with list_calls or list_tools, then retry.",
        ),
        (
            ArgumentValidationError(
                "VALIDATION_ERROR: page_size must be between 1 and 200. Choose a value in that range and retry."
            ),
            "VALIDATION_ERROR: page_size must be between 1 and 200. Choose a value in that range and retry.",
        ),
    ],
)
def test_classified_errors_return_exact_sdk_result(monkeypatch, error, expected):
    class FakeClient:
        def get_account(self):
            raise error

    monkeypatch.setattr(server_module, "_client", FakeClient)
    result = _call("get_account")
    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    assert _texts(result) == [expected]


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("person@example.test secret-token"),
        ValueError("https://private.test/x?token=abc"),
        TypeError("Alice Example"),
    ],
)
def test_unknown_errors_are_masked_and_fixed_reason_logged(monkeypatch, caplog, error):
    class FakeClient:
        def get_account(self):
            raise error

    monkeypatch.setattr(server_module, "_client", FakeClient)
    caplog.set_level(logging.WARNING, logger="ultravox_mcp.server")
    result = _call("get_account")
    assert result.is_error is True
    assert _texts(result) == ["Error executing tool get_account"]
    combined = caplog.text + repr(result.content)
    for secret in (
        "person@example.test",
        "secret-token",
        "private.test",
        "Alice Example",
        "token=abc",
    ):
        assert secret not in combined
    assert "unexpected_tool_error" in caplog.text


def test_schema_validation_returns_name_and_shape_without_value():
    result = _call("list_calls", {"page_size": "FAKE-PII-secret-token"})
    assert result.is_error is True
    assert _texts(result) == [
        "VALIDATION_ERROR: Invalid arguments for list_calls; page_size (expected an integer from 1 to 200). "
        "Correct the named arguments and retry."
    ]
    assert "FAKE-PII" not in repr(result.content)


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (
            401,
            {},
            "AUTH_FAILED: Ultravox rejected the API key (HTTP 401). Re-run ultravox-mcp-setup, then restart the MCP server.",
        ),
        (
            403,
            {},
            "PERMISSION_DENIED: The Ultravox account lacks permission for this action (HTTP 403). Check the account and plan in Ultravox, or re-run ultravox-mcp-setup with another key.",
        ),
        (
            404,
            {},
            "NOT_FOUND: Ultravox has no record with that identifier (HTTP 404). Look the ID up again with list_calls or list_tools, then retry.",
        ),
        (
            429,
            {},
            "RATE_LIMITED: Ultravox rate limit reached (HTTP 429) after 3 automatic retries. Retry after 10 seconds.",
        ),
        (
            503,
            {
                "error": {
                    "code": "unavailable",
                    "message": "Alice Example secret-token https://private.test",
                }
            },
            "UPSTREAM_ERROR: Ultravox returned HTTP 503. The service is temporarily unavailable. Retry later, and check the record first if this was a write.",
        ),
        (
            500,
            {"error": {"message": "Alice Example secret-token https://private.test"}},
            "UPSTREAM_ERROR: Ultravox returned HTTP 500. The service rejected the request. Retry later, and check the record first if this was a write.",
        ),
    ],
)
def test_http_failures_are_classified_and_sanitized(
    monkeypatch, status, payload, expected
):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "DUMMY-TEST-TOKEN")
    client = UltravoxClient()
    monkeypatch.setattr("ultravox_mcp.client.time.sleep", lambda _seconds: None)
    response = Mock(
        status_code=status, ok=False, headers={}, json=Mock(return_value=payload)
    )
    client.session.request = Mock(return_value=response)
    with pytest.raises(RuntimeError) as caught:
        client.get("/calls")
    assert str(caught.value) == expected
    monkeypatch.setattr(server_module, "_client", lambda: client)
    result = _call("get_account")
    assert result.is_error
    assert _texts(result) == [expected]
    for unsafe in ("Alice Example", "secret-token", "private.test"):
        assert unsafe not in str(caught.value)


def test_retry_after_unsafe_header_uses_safe_default(monkeypatch):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "DUMMY-TEST-TOKEN")
    client = UltravoxClient()
    monkeypatch.setattr("ultravox_mcp.client.time.sleep", lambda _seconds: None)
    response = Mock(
        status_code=429, ok=False, headers={"Retry-After": "https://private.test/token"}
    )
    client.session.request = Mock(return_value=response)
    with pytest.raises(RateLimitError, match="Retry after 10 seconds") as caught:
        client._request("GET", "/calls", _rate_retries=3)
    assert "private.test" not in str(caught.value)


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        (
            "GET",
            "TIMEOUT: Ultravox request timed out or the connection failed. Check connectivity and retry.",
        ),
        (
            "POST",
            "TIMEOUT: Ultravox request timed out or the connection failed; the outcome is unknown. Check whether the operation completed before retrying.",
        ),
    ],
)
def test_transport_failures_are_safe_at_mcp_dispatch(monkeypatch, method, expected):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "DUMMY-TEST-TOKEN")
    client = UltravoxClient()
    client.session.request = Mock(side_effect=requests.Timeout("private token"))

    class FakeClient:
        def get_account(self):
            client._request(method, "/calls")

    monkeypatch.setattr(server_module, "_client", FakeClient)
    result = _call("get_account")
    assert result.is_error is True
    assert _texts(result) == [expected]


@pytest.mark.parametrize(
    "transport_error", [requests.Timeout, requests.ConnectionError]
)
def test_transport_error_types_are_classified(monkeypatch, transport_error):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "DUMMY-TEST-TOKEN")
    client = UltravoxClient()
    client.session.request = Mock(side_effect=transport_error("private token"))
    with pytest.raises(VendorHTTPError) as caught:
        client.post("/calls", body={})
    assert "outcome is unknown" in str(caught.value)
    assert "private token" not in str(caught.value)


def test_string_id_is_validated_before_preparation_and_timeout_is_present(monkeypatch):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "DUMMY-TEST-TOKEN")
    client = UltravoxClient()
    response = Mock(status_code=200, ok=True, json=Mock(return_value={}))
    client.session.request = Mock(return_value=response)
    client.get_call("normal-id")
    args, kwargs = client.session.request.call_args
    assert args[1].endswith("/calls/normal-id")
    assert kwargs["timeout"] == 30


def test_retry_after_budget_stops_without_exceeding_sixty_seconds(monkeypatch):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "DUMMY-TEST-TOKEN")
    client = UltravoxClient()
    response = Mock(status_code=429, ok=False, headers={"Retry-After": "40"})
    client.session.request = Mock(return_value=response)
    sleeps = []
    monkeypatch.setattr("ultravox_mcp.client.time.sleep", sleeps.append)
    with pytest.raises(RateLimitError, match="Retry after 40 seconds"):
        client.get("/calls")
    assert sleeps == [40]
    assert client.session.request.call_count == 2


def test_http_200_success_false_is_a_safe_failure(monkeypatch):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "DUMMY-TEST-TOKEN")
    client = UltravoxClient()
    response = Mock(
        status_code=200,
        ok=True,
        json=Mock(return_value={"success": False, "message": "secret"}),
    )
    client.session.request = Mock(return_value=response)
    with pytest.raises(VendorHTTPError, match="operation failed"):
        client.post("/calls", body={})


def test_verify_bad_key_is_actionable_and_nonzero(monkeypatch, capsys):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "FAKE-BAD-KEY")
    client = UltravoxClient()
    response = Mock(status_code=401, ok=False, headers={})
    client.session.request = Mock(return_value=response)
    monkeypatch.setattr(verify_module, "UltravoxClient", lambda: client)
    with pytest.raises(SystemExit) as caught:
        verify_module.main()
    assert caught.value.code == 1
    assert "rejected the API key" in capsys.readouterr().err


def test_setup_eof_is_clean_and_nonzero(monkeypatch, capsys):
    from ultravox_mcp.setup import setup as setup_module

    monkeypatch.setattr(setup_module.credentials, "get_secret", lambda _key: "")
    monkeypatch.setattr(
        setup_module.getpass,
        "getpass",
        lambda _prompt: (_ for _ in ()).throw(EOFError()),
    )
    with pytest.raises(SystemExit) as caught:
        setup_module.main()
    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert "Re-run ultravox-mcp-setup in an interactive terminal" in captured.err
    assert "Traceback" not in captured.err


def test_setup_blank_secret_is_clean_and_nonzero(monkeypatch, capsys):
    from ultravox_mcp.setup import setup as setup_module

    monkeypatch.setattr(setup_module.credentials, "get_secret", lambda _key: "")
    monkeypatch.setattr(setup_module.getpass, "getpass", lambda _prompt: "   ")
    with pytest.raises(SystemExit) as caught:
        setup_module.main()
    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert "No key entered" in captured.err
    assert "Traceback" not in captured.err


def test_verify_without_credentials_exits_actionably(monkeypatch, capsys):
    monkeypatch.delenv("ULTRAVOX_API_KEY", raising=False)
    with pytest.raises(SystemExit) as caught:
        verify_module.main()
    assert caught.value.code == 1
    captured = capsys.readouterr()
    assert "No Ultravox API key found" in captured.err
    assert "restart the MCP server" in captured.err
    assert "Traceback" not in captured.err


def test_setup_fake_bad_key_exits_actionably(monkeypatch, capsys):
    from ultravox_mcp.setup import setup as setup_module

    monkeypatch.setenv("ULTRAVOX_API_KEY", "FAKE-BAD-KEY")
    monkeypatch.setattr(setup_module.credentials, "get_secret", lambda _key: "")
    monkeypatch.setattr(
        setup_module.credentials, "set_secret", lambda _key, _value: "file"
    )
    monkeypatch.setattr(setup_module.getpass, "getpass", lambda _prompt: "FAKE-BAD-KEY")
    client = UltravoxClient()
    client.session.request = Mock(
        return_value=Mock(status_code=401, ok=False, headers={})
    )
    monkeypatch.setattr(verify_module, "UltravoxClient", lambda: client)
    with pytest.raises(SystemExit) as caught:
        setup_module.main()
    assert caught.value.code == 1
    output = capsys.readouterr()
    assert "rejected the API key" in output.err
    assert "Traceback" not in output.err


def test_unexpected_pydantic_failure_is_not_argument_validation(monkeypatch, caplog):
    from pydantic import ValidationError

    failure = ValidationError.from_exception_data(
        "Vendor",
        [
            {
                "type": "string_type",
                "loc": ("private@example.invalid",),
                "input": "secret-token",
            }
        ],
    )

    class FakeClient:
        def get_account(self):
            raise failure

    monkeypatch.setattr(server_module, "_client", FakeClient)
    caplog.set_level(logging.WARNING)
    result = _call("get_account")
    assert result.is_error
    assert _texts(result) == ["Error executing tool get_account"]
    assert "private@example.invalid" not in caplog.text
    assert "secret-token" not in caplog.text


@pytest.mark.parametrize("error_type", [requests.Timeout, requests.ConnectionError])
@pytest.mark.parametrize("write", [False, True])
def test_real_dispatch_transport_contract(monkeypatch, error_type, write):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "fake-test-key")
    client = UltravoxClient()
    request = Mock(side_effect=error_type("PRIVATE_SENTINEL"))
    client.session.request = request
    monkeypatch.setattr(server_module, "_client", lambda: client)
    name = "delete_call" if write else "get_account"
    arguments: dict[str, object] = {"call_id": "normal-id"} if write else {}
    result = _call(name, arguments)
    expected = (
        "TIMEOUT: Ultravox request timed out or the connection failed; the outcome is unknown. Check whether the operation completed before retrying."
        if write
        else "TIMEOUT: Ultravox request timed out or the connection failed. Check connectivity and retry."
    )
    assert result.is_error is True
    assert _texts(result) == [expected]
    assert request.call_count == 1
    args, kwargs = request.call_args
    assert kwargs["timeout"] == 30
    if write:
        assert (
            requests.Request("DELETE", args[1]).prepare().path_url
            == "/api/calls/normal-id"
        )


@pytest.mark.parametrize(
    ("header", "expected_sleeps"), [("120", []), ("40", [40]), ("30", [30, 30])]
)
def test_rate_budget_and_hint_at_sdk_boundary(monkeypatch, header, expected_sleeps):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "fake-test-key")
    client = UltravoxClient()
    client.session.request = Mock(
        return_value=Mock(status_code=429, ok=False, headers={"Retry-After": header})
    )
    sleeps = []
    monkeypatch.setattr("ultravox_mcp.client.time.sleep", sleeps.append)
    monkeypatch.setattr(server_module, "_client", lambda: client)
    result = _call("get_account")
    assert result.is_error is True
    retries = len(expected_sleeps)
    noun = "retry" if retries == 1 else "retries"
    assert _texts(result) == [
        f"RATE_LIMITED: Ultravox rate limit reached (HTTP 429) after {retries} automatic {noun}. "
        f"Retry after {header} seconds."
    ]
    assert sleeps == expected_sleeps
    assert sum(sleeps) <= 60
    assert getattr(client, "_retry_sleep_budget", 0) == 0


@pytest.mark.parametrize(
    "resource", [server_module.voices_resource, server_module.tools_resource]
)
def test_unknown_resource_failure_is_sanitized(monkeypatch, resource):
    from mcp.server.mcpserver.exceptions import ResourceError

    def fail():
        raise RuntimeError("PRIVATE_SENTINEL")

    monkeypatch.setattr(server_module, "_client", fail)
    with pytest.raises(ResourceError) as caught:
        resource()
    assert (
        str(caught.value)
        == "Unable to read this Ultravox resource. Try again or check the connection."
    )


def test_verify_masks_unexpected_exception_text(monkeypatch, capsys):
    monkeypatch.setattr(
        verify_module,
        "UltravoxClient",
        Mock(side_effect=RuntimeError("PRIVATE_SENTINEL")),
    )
    assert verify_module.verify() is False
    assert (
        capsys.readouterr().err.strip()
        == "ERROR: Unable to verify the Ultravox connection. Check the API key or run ultravox-mcp-setup."
    )


def test_unsuccessful_200_is_a_tool_error(monkeypatch):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "fake-test-key")
    client = UltravoxClient()
    client.session.request = Mock(
        return_value=Mock(
            status_code=200,
            ok=True,
            json=Mock(return_value={"success": False, "error": "PRIVATE_SENTINEL"}),
        )
    )
    monkeypatch.setattr(server_module, "_client", lambda: client)
    result = _call("delete_call", {"call_id": "normal-id"})
    assert result.is_error is True
    assert _texts(result) == [
        "UPSTREAM_ERROR: Ultravox reported that the operation failed. "
        "Check the record with a read tool before retrying."
    ]


# ---------------------------------------------------------------------------
# HTTP 200 bodies that are not usable results
# ---------------------------------------------------------------------------

PLANTED = (
    "PLANTED-ERROR-CODE-7731",
    "Planted failure for Alice Example",
    "/srv/private/planted/path",
    "dummy-token-PLANTED-0001",
)
ERROR_ONLY_BODIES = [
    {
        "error": {
            "code": PLANTED[0],
            "message": PLANTED[1],
            "path": PLANTED[2],
            "token": PLANTED[3],
        }
    },
    {"error": PLANTED[1], "path": PLANTED[2], "token": PLANTED[3], "code": PLANTED[0]},
    {"errors": [{"code": PLANTED[0], "detail": PLANTED[1], "token": PLANTED[3]}]},
]
FAILED_REPORT = (
    "UPSTREAM_ERROR: Ultravox reported that the operation failed. "
    "Check the record with a read tool before retrying."
)


def _raw_200(body: bytes):
    response = requests.Response()
    response.status_code = 200
    response._content = body
    return response


def _assert_nothing_planted(*surfaces: object) -> None:
    combined = "\n".join(repr(surface) for surface in surfaces)
    for marker in PLANTED:
        assert marker not in combined


@pytest.mark.parametrize("body", ERROR_ONLY_BODIES)
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_account", {}),
        ("list_calls", {}),
        ("delete_call", {"call_id": "call-0001"}),
    ],
)
def test_error_only_http_200_is_a_safe_tool_error(
    vendor, caplog, tool, arguments, body
):
    vendor.failure = (200, {}, body)
    caplog.set_level(logging.DEBUG)
    result = _call(tool, arguments)
    assert result.is_error is True
    assert _texts(result) == [FAILED_REPORT]
    assert not result.structured_content
    _assert_nothing_planted(result.content, result.structured_content, caplog.text)
    assert len(vendor.requests) == 1


@pytest.mark.parametrize("body", ERROR_ONLY_BODIES)
@pytest.mark.parametrize("uri", ["ultravox://voices", "ultravox://tools"])
def test_error_only_http_200_is_a_safe_resource_error(vendor, caplog, uri, body):
    from mcp.server.mcpserver.exceptions import ResourceError

    vendor.failure = (200, {}, body)
    caplog.set_level(logging.DEBUG)
    direct = {
        "ultravox://voices": server_module.voices_resource,
        "ultravox://tools": server_module.tools_resource,
    }[uri]
    with pytest.raises(ResourceError) as caught:
        direct()
    assert str(caught.value) == FAILED_REPORT

    async def over_the_wire():
        async with Client(server_module.mcp, cache=None) as sdk:
            return await sdk.read_resource(uri)

    with pytest.raises(Exception) as wire:
        asyncio.run(over_the_wire())
    leaves = _leaf_errors(wire.value)
    assert [str(leaf) for leaf in leaves] == [FAILED_REPORT]
    _assert_nothing_planted(caught.value, leaves, caplog.text)


def _leaf_errors(error: BaseException) -> list[BaseException]:
    """Flatten the SDK's task-group wrapping down to the protocol errors."""
    inner_errors = getattr(error, "exceptions", None)
    if isinstance(inner_errors, (list, tuple)):
        return [leaf for inner in inner_errors for leaf in _leaf_errors(inner)]
    return [error]


def test_success_record_with_an_error_field_is_still_returned(vendor):
    record = {
        "callId": "call-0003",
        "joinUrl": "wss://join.example.test/synthetic",
        "error": None,
    }
    vendor.failure = (200, {}, record)
    result = _call("create_call", {"system_prompt": "Synthetic script."})
    assert result.is_error is False
    assert result.structured_content == record


@pytest.mark.parametrize(
    "record",
    [
        {"callId": "call-0003", "error": {"code": "warning"}},
        {"results": [], "next": None, "errors": ["synthetic"]},
        {"success": True, "error": "synthetic"},
    ],
)
def test_error_field_beside_a_success_field_is_not_a_failure(monkeypatch, record):
    monkeypatch.setenv("ULTRAVOX_API_KEY", "DUMMY-TEST-TOKEN")
    client = UltravoxClient()
    client.session.request = Mock(
        return_value=Mock(status_code=200, ok=True, json=Mock(return_value=record))
    )
    assert client.get("/calls") == record


UNREADABLE_WRITE = (
    "UPSTREAM_ERROR: Ultravox returned a response that is not JSON (HTTP 200); "
    "the outcome is unknown. Check whether the operation completed before retrying."
)


@pytest.mark.parametrize(
    ("tool", "arguments", "path"),
    [
        ("create_call", {"system_prompt": "Synthetic script."}, "/calls"),
        (
            "create_tool",
            {
                "name": "bookCallback",
                "description": "Synthetic callback tool.",
                "parameters_schema": {},
                "http_config": {
                    "baseUrlPattern": "https://hooks.firm.example/callback",
                    "httpMethod": "POST",
                },
            },
            "/tools",
        ),
    ],
)
@pytest.mark.parametrize(
    "body", [b"<html>PLANTED-ERROR-CODE-7731</html>", b"", b'{"callId": "trunc']
)
def test_unreadable_http_200_after_a_write_says_check_before_repeating(
    vendor, monkeypatch, caplog, tool, arguments, path, body
):
    monkeypatch.setenv("ULTRAVOX_ALLOWED_DESTINATION_HOSTS", "hooks.firm.example")
    vendor._answer = lambda _method, _path, _params=None: _raw_200(body)
    caplog.set_level(logging.DEBUG)
    result = _call(tool, arguments)
    assert result.is_error is True
    assert _texts(result) == [UNREADABLE_WRITE]
    assert "Retry later" not in _texts(result)[0]
    # Exactly one POST went out, and nothing replayed it.
    assert [(method, sent) for method, sent, _p, _b in vendor.requests] == [
        ("POST", path)
    ]
    assert vendor.mutations == [("POST", path)]
    _assert_nothing_planted(result.content, caplog.text)


def test_unreadable_http_200_after_a_read_still_says_retry_later(vendor):
    vendor._answer = lambda _method, _path, _params=None: _raw_200(b"not json")
    result = _call("get_account")
    assert result.is_error is True
    assert _texts(result) == [
        "UPSTREAM_ERROR: Ultravox returned a response that is not JSON (HTTP 200). Retry later."
    ]
    assert len(vendor.requests) == 1
