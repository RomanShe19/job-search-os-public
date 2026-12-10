from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.request import Request

import pytest

from hh_retrieval.bootstrap import SessionInputKind, SessionMaterial
from hh_retrieval.phase15_secret import Phase15SecretError
from hh_retrieval.runtime import RuntimePolicy
from resume_adaptation import hh_curl_inventory_probe_cli as probe_cli
from resume_adaptation.hh_curl_inventory_probe import (
    HHCurlInventoryProbeError,
    run_hh_curl_inventory_probe,
    stopped_safe_report,
)
from resume_adaptation.hh_curl_inventory_probe_cli import _sanitized_session_diagnostics


@dataclass
class _FakeResponse:
    status: int
    url: str
    body: bytes

    def read(self, size: int = -1) -> bytes:
        return self.body if size < 0 else self.body[:size]

    def geturl(self) -> str:
        return self.url

    def close(self) -> None:
        return None


class _FakeTransport:
    def __init__(self, responses: dict[str, list[_FakeResponse]]) -> None:
        self._responses = {url: list(items) for url, items in responses.items()}
        self.requests: list[Request] = []

    def open(self, request: Request, *, timeout: float) -> _FakeResponse:
        assert timeout > 0
        self.requests.append(request)
        url = request.full_url
        queue = self._responses.get(url)
        if not queue:
            raise AssertionError(f"unexpected request: {url}")
        return queue.pop(0)


def _material() -> SessionMaterial:
    return SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.CURL,
        cookies={"hhtoken": "secret-cookie-value"},
        headers={"user-agent": "Mozilla/5.0"},
    )


def _policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def _validation_body() -> bytes:
    return (
        '<html><template id="HH-Lux-InitialState">{"applicantResumes":[]}</template></html>'
    ).encode()


def _inventory_body(ids: list[str], *, extra: str = "") -> bytes:
    links = "".join(f'<a href="/resume/{item}">resume</a>' for item in ids)
    state = json.dumps(
        {
            "applicantResumesStatistics": {},
            "links": [f"/resume/{item}" for item in ids],
        }
    )
    return (
        f'<html>{extra}<template id="HH-Lux-InitialState">{state}</template>{links}</html>'
    ).encode()


def _resume_body(label: str) -> bytes:
    state = json.dumps({"applicantResume": {"probe": label}})
    return f'<html><template id="HH-Lux-InitialState">{state}</template></html>'.encode()


def test_probe_is_get_only_sanitizes_resume_ids_and_has_no_materialization_authority() -> None:
    ids = ["a1b2c3d4e5f6g7h8", "0011223344556677"]
    responses: dict[str, list[_FakeResponse]] = {
        "https://hh.ru/applicant/profile/me": [
            _FakeResponse(200, "https://hh.ru/applicant/profile/me", _validation_body())
        ],
        "https://hh.ru/applicant/resumes": [
            _FakeResponse(200, "https://hh.ru/applicant/resumes", _inventory_body(ids))
        ],
    }
    for resume_id in ids:
        responses[f"https://hh.ru/resume/{resume_id}"] = [
            _FakeResponse(200, f"https://hh.ru/resume/{resume_id}", _resume_body("stable")),
            _FakeResponse(200, f"https://hh.ru/resume/{resume_id}", _resume_body("stable")),
        ]
    transport = _FakeTransport(responses)

    report = run_hh_curl_inventory_probe(
        _material(),
        policy=_policy(),
        opener=transport,
        sleeper=lambda _: None,
        run_key=b"0123456789abcdef0123456789abcdef",
    )
    payload = report.as_dict()
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    assert report.state == "PASS"
    assert report.authenticated_read_count == 6
    assert report.http_methods == ("GET",)
    assert report.external_write_count == 0
    assert report.materialization_authority is False
    assert report.version_identity_state == "UNPROVEN"
    assert all(request.get_method() == "GET" for request in transport.requests)
    assert all("Cookie" in request.headers for request in transport.requests)
    for resume_id in ids:
        assert resume_id not in serialized
    assert "secret-cookie-value" not in serialized
    assert all(sample.resume_ref.startswith("hmac-sha256:") for sample in report.samples)
    assert all(sample.as_dict()["body_equal"] is True for sample in report.samples)


def test_probe_caps_sampling_at_three_and_ignores_non_hh_resume_links() -> None:
    ids = [f"resumeid{i:08d}" for i in range(5)]
    extra = '<a href="https://example.com/resume/external12345678">external</a>'
    responses: dict[str, list[_FakeResponse]] = {
        "https://hh.ru/applicant/profile/me": [
            _FakeResponse(200, "https://hh.ru/applicant/profile/me", _validation_body())
        ],
        "https://hh.ru/applicant/resumes": [
            _FakeResponse(200, "https://hh.ru/applicant/resumes", _inventory_body(ids, extra=extra))
        ],
    }
    for resume_id in sorted(ids)[:3]:
        responses[f"https://hh.ru/resume/{resume_id}"] = [
            _FakeResponse(200, f"https://hh.ru/resume/{resume_id}", _resume_body("one")),
            _FakeResponse(200, f"https://hh.ru/resume/{resume_id}", _resume_body("one")),
        ]
    transport = _FakeTransport(responses)

    report = run_hh_curl_inventory_probe(
        _material(),
        policy=_policy(),
        opener=transport,
        sleeper=lambda _: None,
        run_key=b"0123456789abcdef0123456789abcdef",
    )

    assert report.discovered_resume_count == 5
    assert report.sampled_resume_count == 3
    assert report.authenticated_read_count == 8
    assert len(transport.requests) == 8
    assert all("example.com" not in request.full_url for request in transport.requests)


def test_probe_fails_closed_when_inventory_redirects_to_login() -> None:
    transport = _FakeTransport(
        {
            "https://hh.ru/applicant/profile/me": [
                _FakeResponse(200, "https://hh.ru/applicant/profile/me", _validation_body())
            ],
            "https://hh.ru/applicant/resumes": [
                _FakeResponse(200, "https://hh.ru/account/login", b"login")
            ],
        }
    )

    with pytest.raises(HHCurlInventoryProbeError, match="SESSION_EXPIRED"):
        run_hh_curl_inventory_probe(
            _material(),
            policy=_policy(),
            opener=transport,
            sleeper=lambda _: None,
        )


def test_probe_fails_closed_on_challenge_or_missing_inventory_evidence() -> None:
    challenge = b"<html>ddos-guard security check</html>"
    transport = _FakeTransport(
        {
            "https://hh.ru/applicant/profile/me": [
                _FakeResponse(200, "https://hh.ru/applicant/profile/me", _validation_body())
            ],
            "https://hh.ru/applicant/resumes": [
                _FakeResponse(200, "https://hh.ru/applicant/resumes", challenge)
            ],
        }
    )

    with pytest.raises(HHCurlInventoryProbeError, match="BODY_CHALLENGE_DETECTED"):
        run_hh_curl_inventory_probe(
            _material(),
            policy=_policy(),
            opener=transport,
            sleeper=lambda _: None,
        )


def test_stopped_safe_report_never_claims_version_or_materialization_authority() -> None:
    report = stopped_safe_report(
        "PARSER_DRIFT",
        diagnostics={
            "parsed_host": "hh.ru",
            "cookie_count": 7,
            "auth_cookie_signal": True,
            "preserved_header_names": ["accept", "user-agent"],
        },
    )

    assert report["state"] == "STOPPED_SAFE"
    assert report["http_methods"] == ["GET"]
    assert report["external_write_count"] == 0
    assert report["materialization_authority"] is False
    assert report["version_identity_state"] == "UNPROVEN"
    serialized = json.dumps(report, sort_keys=True)
    assert '"parsed_host": "hh.ru"' in serialized
    assert "secret-cookie-value" not in serialized


def test_session_diagnostics_expose_only_safe_structure() -> None:
    diagnostics = _sanitized_session_diagnostics(_material())
    serialized = json.dumps(diagnostics, sort_keys=True)

    assert diagnostics == {
        "parsed_host": "hh.ru",
        "source_kind": "curl",
        "cookie_count": 1,
        "auth_cookie_signal": True,
        "preserved_header_names": ["user-agent"],
    }
    assert "secret-cookie-value" not in serialized


def test_cli_distinguishes_local_vault_failure(monkeypatch, capsys) -> None:
    def fail_load() -> SessionMaterial:
        raise Phase15SecretError("sensitive implementation detail")

    monkeypatch.setattr(probe_cli, "assert_hh_runtime_package_binding", lambda: None)
    monkeypatch.setattr(probe_cli, "load_session_material", fail_load)

    exit_code = probe_cli.main(["--live", "--ack-platform-risk"])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 2
    assert payload["error"] == "LOCAL_SESSION_VAULT_NOT_READY"
    assert "sensitive implementation detail" not in json.dumps(payload)
