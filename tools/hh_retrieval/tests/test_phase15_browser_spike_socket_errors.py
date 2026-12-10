from __future__ import annotations

import json

import pytest

from hh_retrieval.phase15_browser_spike import BrowserSpikeTransportError, _CdpConnection


class SendFailSocket:
    def send(self, payload: str) -> object:
        raise RuntimeError("synthetic websocket send failure")

    def recv(self) -> str:
        raise AssertionError("recv must not be reached")

    def settimeout(self, timeout: float) -> None:
        pass

    def close(self) -> None:
        pass


class ReceiveFailSocket:
    def send(self, payload: str) -> object:
        json.loads(payload)
        return None

    def recv(self) -> str:
        raise RuntimeError("synthetic websocket receive failure")

    def settimeout(self, timeout: float) -> None:
        pass

    def close(self) -> None:
        pass


def test_cdp_send_library_exception_is_normalized() -> None:
    connection = _CdpConnection(SendFailSocket(), timeout_seconds=1.0)

    with pytest.raises(BrowserSpikeTransportError, match="send failed"):
        connection.call("Page.enable")


def test_cdp_receive_library_exception_is_normalized() -> None:
    connection = _CdpConnection(ReceiveFailSocket(), timeout_seconds=1.0)

    with pytest.raises(BrowserSpikeTransportError, match="receive failed"):
        connection.call("Page.enable")
