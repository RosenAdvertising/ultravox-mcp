from unittest.mock import Mock

import pytest

from ultravox_mcp import client, server


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv(
        "ULTRAVOX_ALLOWED_DESTINATION_HOSTS",
        ".example.com,8.8.8.8,2606:4700:4700::1111",
    )
    instance = object.__new__(client.UltravoxClient)
    instance.post = Mock(return_value={"ok": True})
    instance._request = Mock(return_value={"ok": True})
    monkeypatch.setattr(server, "UltravoxClient", lambda: instance)
    return instance
