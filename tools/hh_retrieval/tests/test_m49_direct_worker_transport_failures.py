from __future__ import annotations

from pathlib import Path

import pytest

from hh_retrieval import m49_direct_worker_transport as m49


def test_unavailable_local_controller_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    digest = "a" * 64
    installed = m49._InstalledM49Extension(
        extension_id="a" * 32,
        source_root=tmp_path,
        source_sha256=digest,
        runtime_identity_sha256="b" * 64,
        browser_identity_sha256="c" * 64,
    )
    monkeypatch.setattr(m49, "_dedicated_profile_root", lambda: tmp_path)
    monkeypatch.setattr(m49.get_only, "_current_extension_source_root", lambda: tmp_path)
    monkeypatch.setattr(m49, "_source_digest", lambda _root: digest)
    monkeypatch.setattr(
        m49,
        "_discover_m49_extension",
        lambda _profile_root, *, expected_source_root: installed,
    )

    def unavailable(*_args: object, **_kwargs: object) -> object:
        raise OSError("occupied")

    monkeypatch.setattr(m49, "ThreadingHTTPServer", unavailable)

    with pytest.raises(m49.M49TransportError, match="M49_LOCAL_CONTROLLER_UNAVAILABLE"):
        m49.run_m49_transport_preflight(timeout_seconds=1.0)


def test_direct_start_ack_failure_cannot_enter_get_only_session() -> None:
    source = (
        Path(__file__).resolve().parents[1]
        / "browser_extension"
        / "phase15_native"
        / "service_worker.js"
    ).read_text(encoding="utf-8")

    assert "async function reportM49DirectStart" in source
    assert "return false;" in source.split("async function reportM49DirectStart", 1)[1].split(
        "function handleM49DirectCommand", 1
    )[0]
    assert (
        ".then((acknowledged) => (acknowledged ? runM23GetOnlySession() : undefined))"
        in source
    )
