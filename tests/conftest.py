"""Offline fixtures: a synthetic Ultravox vendor and the contract-test adapter.

Every Ultravox request is answered from the synthetic records below. Nothing
here contacts a network, and every name, ID and number is made up.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import pytest
import requests
from mcp import Client
from mcp.types import TextContent

import ultravox_mcp.client as client_module
import ultravox_mcp.server as server_module

SYNTHETIC_KEY = "synthetic-contract-key"

ACCOUNT = {"id": "account-0001", "name": "Synthetic Account"}
CALLS = [
    {"callId": "call-0001", "created": "2026-01-05T14:00:00Z", "endReason": "hangup"},
    {"callId": "call-0002", "created": "2026-01-05T15:30:00Z", "endReason": "hangup"},
]
MESSAGES = [
    {"role": "MESSAGE_ROLE_AGENT", "text": "Synthetic greeting."},
    {"role": "MESSAGE_ROLE_USER", "text": "Synthetic caller reply."},
]
TOOLS = [{"toolId": "tool-0001", "name": "bookCallback"}]
VOICES = [{"voiceId": "voice-0001", "name": "Synthetic Voice"}]


def _page(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"results": rows, "next": None}


class MockVendor:
    """Stand-in for the Ultravox REST API behind ``requests.Session``."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, Any, Any]] = []
        # Append-only record of every request that is not a GET or HEAD.
        self.mutations: list[tuple[str, str]] = []
        # A queued failure: an exception to raise, or (status, headers, body).
        self.failure: Any = None
        # Larger synthetic collections, served a page at a time by ``paged``.
        self.rows: dict[str, list[dict[str, Any]]] = {}
        self.pages: dict[str, dict[str, Any]] = {
            "/calls": _page(CALLS),
            "/tools": _page(TOOLS),
            "/voices": _page(VOICES),
            "/calls/call-0001/messages": _page(MESSAGES),
        }

    def session(self) -> SimpleNamespace:
        return SimpleNamespace(headers={}, request=self.request)

    def request(
        self,
        method: str,
        url: str,
        params: Any = None,
        json: Any = None,
        timeout: Any = None,
    ) -> requests.Response:
        path = urlsplit(url).path.removeprefix("/api")
        method = method.upper()
        self.requests.append((method, path, params, json))
        if method not in {"GET", "HEAD"}:
            self.mutations.append((method, path))
        if isinstance(self.failure, BaseException):
            raise self.failure
        if self.failure is not None:
            return _response(*self.failure)
        return self._answer(method, path, params)

    def paged(self, path: str, rows: list[dict[str, Any]]) -> None:
        """Serve ``rows`` at ``path`` in pageSize slices, with a cursor link."""
        self.rows[path] = rows

    def _slice(self, path: str, params: Any) -> dict[str, Any]:
        rows = self.rows[path]
        size = int((params or {}).get("pageSize", len(rows)))
        start = int((params or {}).get("cursor") or 0)
        end = start + size
        link = (
            f"https://api.example.test/api{path}?cursor={end}&pageSize={size}"
            if end < len(rows)
            else None
        )
        return {"results": rows[start:end], "next": link, "total": len(rows)}

    def _answer(self, method: str, path: str, params: Any = None) -> requests.Response:
        if method == "GET" and path in self.rows:
            return _response(200, {}, self._slice(path, params))
        if method == "DELETE":
            return _response(204, {}, None)
        if method == "POST" and path == "/calls":
            return _response(
                200,
                {},
                {"callId": "call-0003", "joinUrl": "wss://join.example.test/synthetic"},
            )
        if method == "POST" and path == "/tools":
            return _response(200, {}, {"toolId": "tool-0002", "name": "synthetic"})
        if method == "GET":
            if path == "/accounts/me":
                return _response(200, {}, ACCOUNT)
            if path in self.pages:
                return _response(200, {}, self.pages[path])
            if path == "/calls/call-0001":
                return _response(200, {}, CALLS[0])
            if path == "/tools/tool-0001":
                return _response(200, {}, TOOLS[0])
        return _response(404, {}, {"detail": "synthetic missing record"})


def _response(status: int, headers: dict[str, str], body: Any) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.headers.update(headers)
    response._content = b"" if body is None else json.dumps(body).encode()
    return response


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv(
        "ULTRAVOX_ALLOWED_DESTINATION_HOSTS",
        ".example.com,8.8.8.8,2606:4700:4700::1111",
    )
    instance = object.__new__(client_module.UltravoxClient)
    instance.post = Mock(return_value={"ok": True})
    instance._request = Mock(return_value={"ok": True})
    monkeypatch.setattr(server_module, "UltravoxClient", lambda: instance)
    return instance


@pytest.fixture
def vendor(monkeypatch: pytest.MonkeyPatch) -> Iterator[MockVendor]:
    """Route the real client through the synthetic vendor for one test."""
    mock = MockVendor()
    monkeypatch.setenv("ULTRAVOX_API_KEY", SYNTHETIC_KEY)
    monkeypatch.setattr(client_module.requests, "Session", mock.session)
    monkeypatch.setattr(client_module.time, "sleep", lambda _seconds: None)
    yield mock


# One simulated failure per public error code. Each carries the planted marker
# where a careless server could leak it.
def _failures(marker: str) -> dict[str, tuple[Any, str, dict[str, Any]]]:
    body = {"detail": marker, "error": {"message": marker}}
    return {
        "AUTH_FAILED": ((401, {}, body), "get_account", {}),
        "PERMISSION_DENIED": ((403, {}, body), "get_account", {}),
        "NOT_FOUND": ((404, {}, body), "get_call", {"call_id": "call-missing"}),
        "VALIDATION_ERROR": (None, "list_calls", {"page_size": marker}),
        "RATE_LIMITED": ((429, {"Retry-After": "120"}, body), "get_account", {}),
        "UPSTREAM_ERROR": ((500, {}, body), "get_account", {}),
        "TIMEOUT": (requests.Timeout(marker), "get_account", {}),
        "UNSUPPORTED": ((501, {}, body), "get_account", {}),
    }


@pytest.fixture
def gold_adapter(
    tmp_path_factory: pytest.TempPathFactory,
) -> Callable[[dict[str, Any]], Any]:
    """Factory for the shared contract test: real server, synthetic vendor."""
    home = tmp_path_factory.mktemp("contract-home")

    @asynccontextmanager
    async def factory(contract: dict[str, Any]) -> AsyncIterator[SimpleNamespace]:
        mock = MockVendor()
        with (
            patch.dict(os.environ, {"ULTRAVOX_API_KEY": SYNTHETIC_KEY}),
            patch.object(client_module.requests, "Session", mock.session),
            patch.object(client_module.time, "sleep", lambda _seconds: None),
        ):
            async with Client(server_module.mcp, cache=None) as client:

                async def error_probe(code: str, marker: str) -> str:
                    failure, tool, arguments = _failures(marker)[code]
                    mock.failure = failure
                    try:
                        result = await client.call_tool(tool, arguments)
                    finally:
                        mock.failure = None
                    assert result.is_error
                    messages = []
                    for part in result.content:
                        assert isinstance(part, TextContent)
                        messages.append(part.text)
                    return "\n".join(messages)

                yield SimpleNamespace(
                    server=server_module.mcp,
                    client=client,
                    metadata=server_module.TOOL_METADATA,
                    mutations=mock.mutations,
                    prompt_samples={
                        "provision_intake_call": {"firm_name": "Example Law Group"},
                        "triage_call_transcripts": {},
                        "review_tool_inventory": {},
                    },
                    tool_samples={
                        "get_account": {},
                        "list_calls": {"page_size": 25},
                        "get_call": {"call_id": "call-0001"},
                        "list_call_messages": {"call_id": "call-0001"},
                        "list_tools": {"page_size": 25},
                        "get_tool": {"tool_id": "tool-0001"},
                        "list_voices": {},
                    },
                    error_probe=error_probe,
                    stdio=contract["package"] + ".server:main",
                    stdio_env={
                        "ULTRAVOX_API_KEY": SYNTHETIC_KEY,
                        "ULTRAVOX_MCP_USE_KEYRING": "0",
                        "HOME": str(home),
                        "USERPROFILE": str(home),
                        "PYTHONDONTWRITEBYTECODE": "1",
                        # Windows needs this to start an interpreter at all.
                        **{
                            key: os.environ[key]
                            for key in ("SYSTEMROOT",)
                            if key in os.environ
                        },
                    },
                )

    return factory
