from __future__ import annotations

from pathlib import Path

import pytest

from hh_retrieval import browser_exact_transport as exact
from hh_retrieval import browser_search_transport as search
from hh_retrieval import operational_runtime as operational
from hh_retrieval import vps_extension_launcher as launcher
from hh_retrieval.contracts import FailureKind, PageCompletion, ParsedSearchPage, QueryCompletion, SearchRequest
from hh_retrieval.phase10 import ExactFetchOutcome, ExactVacancyRequest
from hh_retrieval.phase3 import TransportAFetchOutcome
from hh_retrieval.phase5 import Phase5RunResult


ENV = {
    launcher.VPS_OPT_IN: "1",
    "DISPLAY": ":91",
    "XAUTHORITY": "/home/operator/.local/state/job-search-os-vps/desktop/Xauthority",
}


def _mock_launcher(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[tuple[list[str], dict[str, object]]]:
    monkeypatch.setattr(launcher, "_validate_native_chrome", lambda _path: None)
    monkeypatch.setattr(launcher, "_validate_xauthority", lambda _path: None)
    monkeypatch.setattr(launcher, "_private_owned_directory", lambda _path: None)
    monkeypatch.setattr(launcher.Path, "is_file", lambda _path: True)
    monkeypatch.setattr(launcher.Path, "is_symlink", lambda _path: False)
    monkeypatch.setattr(
        launcher.Path,
        "read_text",
        lambda _path, **_kwargs: (
            '{"manifest_version":3,"name":"Job Search OS Phase15 Native Capture","version":"0.2.4"}'
        ),
    )
    calls: list[tuple[list[str], dict[str, object]]] = []

    def popen(command: list[str], **kwargs: object) -> object:
        calls.append((command, kwargs))
        return object()

    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    return calls


def test_optin_launches_phase15_start_page_headed_and_sandboxed(monkeypatch, tmp_path) -> None:
    calls = _mock_launcher(monkeypatch, tmp_path)
    launcher.launch_vps_phase15_browser(environ=ENV)
    command, kwargs = calls[0]
    assert command == [
        "/usr/bin/google-chrome",
        "--user-data-dir=/home/operator/.local/state/job-search-os-vps/chromium-profile",
        "--no-first-run",
        "--no-default-browser-check",
        "https://hh.ru/applicant/profile/me",
    ]
    assert kwargs["shell"] is False
    assert kwargs["env"]["DISPLAY"] == ":91"
    assert not any("remote-debugging" in part or "headless" in part or "no-sandbox" in part for part in command)


@pytest.mark.parametrize("env", [{}, {launcher.VPS_OPT_IN: "true"}, {launcher.VPS_OPT_IN: "0"}])
def test_optin_missing_or_nonliteral_refused(env) -> None:
    if launcher.VPS_OPT_IN not in env:
        assert launcher.vps_chromium_opted_in(env) is False
    else:
        with pytest.raises(launcher.VpsLauncherRefused):
            launcher.vps_chromium_opted_in(env)


@pytest.mark.parametrize(
    "extra",
    [
        {"CI": "true"},
        {"GITHUB_ACTIONS": "true"},
        {"CLOUD_EXECUTION": "1"},
        {"CHROME_EXTRA_FLAGS": "--no-sandbox"},
        {"GOOGLE_CHROME_FLAGS": "--headless=new"},
        {"CHROMIUM_FLAGS": "--remote-debugging-port=9222"},
    ],
)
def test_launch_refuses_ci_and_unsafe_flags(monkeypatch, tmp_path, extra) -> None:
    calls = _mock_launcher(monkeypatch, tmp_path)
    env = {**ENV, **extra}
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher.launch_vps_phase15_browser(environ=env)
    assert calls == []


def test_launch_refuses_wrong_display_and_profile(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(launcher, "_validate_native_chrome", lambda _path: None)
    monkeypatch.setattr(launcher, "_validate_xauthority", lambda _path: None)
    monkeypatch.setattr(launcher, "_private_owned_directory", lambda _path: None)
    monkeypatch.setattr(launcher.Path, "is_file", lambda _path: True)
    monkeypatch.setattr(launcher.Path, "is_symlink", lambda _path: False)
    monkeypatch.setattr(
        launcher.Path,
        "read_text",
        lambda _path, **_kwargs: (
            '{"manifest_version":3,"name":"Job Search OS Phase15 Native Capture","version":"0.2.4"}'
        ),
    )
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher.launch_vps_phase15_browser(environ={**ENV, "DISPLAY": ":92"})
    monkeypatch.setattr(launcher, "PROFILE", tmp_path / "other")
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher.launch_vps_phase15_browser(environ={**ENV, "XAUTHORITY": str(launcher.XAUTHORITY)})


def test_launch_refuses_symlink_profile(monkeypatch, tmp_path) -> None:
    calls = _mock_launcher(monkeypatch, tmp_path)
    monkeypatch.undo()
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda command, **kwargs: calls.append((command, kwargs)) or object())
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    real.chmod(0o700)
    link = tmp_path / "profile-link"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(launcher, "PROFILE", link)
    monkeypatch.setattr(launcher, "CHROME", launcher.Path("/usr/bin/google-chrome"))
    monkeypatch.setattr(launcher, "XAUTHORITY", launcher.Path("/home/operator/.local/state/job-search-os-vps/desktop/Xauthority"))
    with pytest.raises(launcher.VpsLauncherRefused):
        launcher.launch_vps_phase15_browser(environ=ENV)
    assert calls == []


def test_search_launcher_routes_optin_to_vps_and_keeps_unset_windows_refusal(monkeypatch) -> None:
    monkeypatch.setenv(launcher.VPS_OPT_IN, "1")
    calls: list[bool] = []
    monkeypatch.setattr(search.os, "name", "posix")
    monkeypatch.setattr(launcher, "launch_vps_phase15_browser", lambda: calls.append(True))
    search._launch_dedicated_chrome()
    assert calls == [True]
    monkeypatch.delenv(launcher.VPS_OPT_IN)
    with pytest.raises(search.BrowserSearchTransportError, match="requires Windows"):
        search._launch_dedicated_chrome()


def test_exact_optin_skips_http_primary_and_uses_browser_fallback(monkeypatch) -> None:
    monkeypatch.setenv(launcher.VPS_OPT_IN, "1")
    class Fallback:
        def fetch(self, _request):
            return ExactFetchOutcome(None, FailureKind.TRANSPORT_BROWSER_FAILED, 1)
    hybrid = exact.HybridExactFetcher(
        primary=object(), fallback_factory=Fallback,
    )
    outcome = hybrid.fetch(ExactVacancyRequest("123", "https://hh.ru/vacancy/123"))
    assert outcome.failure is FailureKind.TRANSPORT_BROWSER_FAILED
    assert hybrid.browser_active


def test_search_vps_runtime_skips_session_loader_and_http_client(monkeypatch) -> None:
    monkeypatch.setenv(launcher.VPS_OPT_IN, "1")
    calls: list[str] = []
    class Browser:
        def fetch(self, request):
            return TransportAFetchOutcome(ParsedSearchPage(request, (), PageCompletion.OK, None), 1)
        def close(self):
            calls.append("close")
    class Runner:
        def __init__(self, *, fetcher, store):
            self.fetcher = fetcher
        def run(self, **kwargs):
            calls.append("run")
            request = SearchRequest(kwargs["query_id"], kwargs["partition_id"], kwargs["base_url"], 0)
            self.fetcher.fetch(request)
            return Phase5RunResult(
                QueryCompletion.COMPLETE, None, "r", "q", "p", "sha256:" + "0" * 64,
                0, 0, (0,), 0, None,
            )
    monkeypatch.setattr(operational, "BrowserNativeSearchFetcher", Browser)
    def forbidden(*_args, **_kwargs):
        raise AssertionError("HTTP transport/session loader must not run in VPS mode")
    monkeypatch.setattr(operational, "load_session_material", forbidden)
    operational.run_retrieval(
        operational.SQLiteRetrievalStore.__new__(operational.SQLiteRetrievalStore),
        (operational.CanonicalPartition("q", "p", "https://hh.ru/search/vacancy?text=x", 0),),
        run_id="r", scope_revision="s", window=None,
        runner_factory=Runner,
    )
    assert calls == ["run", "close"]
