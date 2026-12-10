from __future__ import annotations

import sys
from types import SimpleNamespace

from hh_retrieval.phase15_browser_spike import _default_socket_factory


def test_default_socket_factory_forces_loopback_no_proxy(monkeypatch) -> None:
    captured: dict[str, object] = {}
    socket = object()

    def create_connection(url: str, **kwargs: object) -> object:
        captured["url"] = url
        captured.update(kwargs)
        return socket

    monkeypatch.setitem(sys.modules, "websocket", SimpleNamespace(create_connection=create_connection))

    result = _default_socket_factory("ws://127.0.0.1:9222/devtools/page/abc", 3.0)

    assert result is socket
    assert captured["url"] == "ws://127.0.0.1:9222/devtools/page/abc"
    assert captured["http_no_proxy"] == ["127.0.0.1", "localhost", "::1"]
