from __future__ import annotations

from dataclasses import dataclass
from urllib.request import Request

from hh_retrieval.bootstrap import SessionInputKind, SessionMaterial
from hh_retrieval.runtime import RuntimePolicy
from resume_adaptation.hh_curl_inventory_probe import run_hh_curl_inventory_probe


@dataclass
class _Response:
    status: int
    url: str
    body: bytes

    def read(self, size: int = -1) -> bytes:
        return self.body if size < 0 else self.body[:size]

    def geturl(self) -> str:
        return self.url

    def close(self) -> None:
        return None


class _Transport:
    def __init__(self, responses: dict[str, list[_Response]]) -> None:
        self._responses = {key: list(value) for key, value in responses.items()}
        self.requests: list[Request] = []

    def open(self, request: Request, *, timeout: float) -> _Response:
        assert timeout > 0
        self.requests.append(request)
        return self._responses[request.full_url].pop(0)


def _material() -> SessionMaterial:
    return SessionMaterial(
        host="hh.ru",
        source_kind=SessionInputKind.CURL,
        cookies={"hhtoken": "secret"},
        headers={"user-agent": "Mozilla/5.0"},
    )


def _policy() -> RuntimePolicy:
    return RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=True,
        platform_risk_acknowledged=True,
    )


def test_authenticated_ssr_wins_over_incidental_challenge_library_strings() -> None:
    resume_id = "abcdef0123456789"
    validation = (
        '<template id="HH-Lux-InitialState">{"applicantResumes":[]}</template>'
    ).encode()
    inventory = (
        '<script>var captcha_key="library-symbol";</script>'
        '<template id="HH-Lux-InitialState">'
        '{"applicantResumes":["/resume/abcdef0123456789"]}'
        "</template>"
        f'<a href="/resume/{resume_id}">resume</a>'
    ).encode()
    resume = (
        '<script>var captchasid="unused-library-symbol";</script>'
        '<template id="HH-Lux-InitialState">{"applicantResume":{"ok":true}}</template>'
    ).encode()
    transport = _Transport(
        {
            "https://hh.ru/applicant/profile/me": [
                _Response(200, "https://hh.ru/applicant/profile/me", validation)
            ],
            "https://hh.ru/applicant/resumes": [
                _Response(200, "https://hh.ru/applicant/resumes", inventory)
            ],
            f"https://hh.ru/resume/{resume_id}": [
                _Response(200, f"https://hh.ru/resume/{resume_id}", resume),
                _Response(200, f"https://hh.ru/resume/{resume_id}", resume),
            ],
        }
    )

    report = run_hh_curl_inventory_probe(
        _material(),
        policy=_policy(),
        opener=transport,
        sleeper=lambda _: None,
        run_key=b"0123456789abcdef0123456789abcdef",
    )

    assert report.state == "PASS"
    assert report.discovered_resume_count == 1
    assert report.authenticated_read_count == 4
    assert all(request.get_method() == "GET" for request in transport.requests)
