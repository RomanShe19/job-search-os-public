from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from hh_retrieval.phase2 import MAX_RAW_HTML_BYTES
from hh_retrieval.phase15_browser_spike import (
    MAX_CDP_JSON_BYTES,
    BrowserSpikeTransportError,
    _CdpConnection,
    _default_socket_factory,
)


class VendorSocketError(Exception):
    pass


class FailingSocket:
    def send(self, _payload: str) -> object:
        return None

    def recv(self) -> str:
        raise VendorSocketError("vendor websocket closed")

    def settimeout(self, _timeout: float) -> None:
        return None

    def close(self) -> None:
        return None


def test_third_party_websocket_receive_error_is_stable_transport_failure() -> None:
    connection = _CdpConnection(FailingSocket(), timeout_seconds=3.0)

    with pytest.raises(BrowserSpikeTransportError, match="receive failed"):
        connection.call("Page.enable")


def test_socket_factory_wraps_vendor_connect_error_without_echoing_endpoint(monkeypatch) -> None:
    def create_connection(_url: str, **_kwargs: object) -> object:
        raise VendorSocketError("secret-looking vendor detail")

    monkeypatch.setitem(
        sys.modules,
        "websocket",
        SimpleNamespace(create_connection=create_connection),
    )

    with pytest.raises(BrowserSpikeTransportError) as exc_info:
        _default_socket_factory("ws://127.0.0.1:9222/devtools/page/abc", 3.0)

    assert str(exc_info.value) == "Could not connect to local Chrome CDP WebSocket."
    assert "secret-looking" not in str(exc_info.value)
    assert "devtools/page" not in str(exc_info.value)


def test_cdp_json_boundary_accounts_for_html_json_escaping() -> None:
    assert MAX_CDP_JSON_BYTES >= 2 * MAX_RAW_HTML_BYTES + 2 * 1024 * 1024
