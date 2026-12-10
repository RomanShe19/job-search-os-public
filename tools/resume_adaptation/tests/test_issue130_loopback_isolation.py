from __future__ import annotations

from pathlib import Path

from hh_retrieval.phase15_extension_spike import DEFAULT_LOOPBACK_PORT
from resume_adaptation import hh_application_surface as surface


def test_issue130_application_loopback_is_isolated_from_get_only_probe() -> None:
    assert surface.APPLICATION_LOOPBACK_PORT == DEFAULT_LOOPBACK_PORT + 1
    assert surface.APPLICATION_LOOPBACK_PORT != DEFAULT_LOOPBACK_PORT

    wake = (
        Path(__file__).resolve().parents[2]
        / "hh_retrieval"
        / "browser_extension"
        / "phase15_native"
        / "application_wake.js"
    ).read_text(encoding="utf-8")
    assert (
        f'const LOOPBACK_BASE = "http://127.0.0.1:{surface.APPLICATION_LOOPBACK_PORT}";'
        in wake
    )


def test_application_surface_defaults_to_isolated_port() -> None:
    defaults = surface.BrowserNativeApplicationSurface.__init__.__kwdefaults__
    assert defaults is not None
    assert defaults["port"] == surface.APPLICATION_LOOPBACK_PORT

    launch_defaults = surface.launch_dedicated_chrome_application.__kwdefaults__
    assert launch_defaults is not None
    assert launch_defaults["port"] == surface.APPLICATION_LOOPBACK_PORT
