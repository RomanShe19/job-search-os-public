from __future__ import annotations

from pathlib import Path

import pytest
from hh_retrieval.phase15_browser_spike import BrowserSpikeTransportError

from resume_adaptation.hh_resume_create_surface_probe import (
    HHResumeCreateSurfaceProbeError,
    _transport_failure_code,
    probe_resume_create_surface,
)


def test_create_surface_reports_only_structural_evidence() -> None:
    html = """
    <html>
      <form action="/applicant/resumes/new" method="post">
        <input name="title" data-qa="resume-title" value="secret">
        <textarea name="about" data-qa="resume-about">private text</textarea>
        <button type="submit" data-qa="resume-save">Save</button>
      </form>
    </html>
    """
    report = probe_resume_create_surface(html)
    assert report["state"] == "PASS"
    assert report["form_count"] == 1
    assert report["forms"] == [{"method": "POST", "action": "/applicant/resumes/new"}]
    assert report["control_names"] == ["about", "title"]
    assert report["relevant_data_qa_tokens"] == [
        "resume-about",
        "resume-save",
        "resume-title",
    ]
    rendered = str(report)
    assert "secret" not in rendered
    assert "private text" not in rendered
    assert report["raw_html_persisted_count"] == 0
    assert report["hh_mutation_count"] == 0
    assert report["application_submission_count"] == 0


def test_create_surface_challenge_fails_closed() -> None:
    with pytest.raises(HHResumeCreateSurfaceProbeError, match="HH_CREATE_SURFACE_CHALLENGE"):
        probe_resume_create_surface("<html>captcha_key</html>")


def test_create_surface_without_structural_evidence_stops_safe() -> None:
    report = probe_resume_create_surface("<html><body>resume</body></html>")
    assert report["state"] == "STOPPED_SAFE"


def test_extension_get_only_allowlist_contains_only_exact_create_route_contract() -> None:
    worker = (
        Path(__file__).resolve().parents[2]
        / "hh_retrieval"
        / "browser_extension"
        / "phase15_native"
        / "service_worker.js"
    ).read_text(encoding="utf-8")
    assert 'const GET_ONLY_RESUME_CREATE_PATH = "/applicant/resumes/new";' in worker
    assert 'params.get("hhtmFrom") === "resume_profile_front"' in worker
    assert 'params.get("hhtmFromLabel") === "create_resume_header"' in worker
    assert 'entries.length !== 2' in worker
    assert '(noQueryPath && target.search === "") || profileEditor || resumeCreate' in worker
    assert 'method: "POST"' not in worker[worker.index("function allowedResumeCreateQuery"):worker.index("function requireM49GetMethod")]



@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "GET-only loopback port is unavailable.",
            "HH_CREATE_SURFACE_LOOPBACK_PORT_UNAVAILABLE",
        ),
        (
            "M23 extension wake page did not report ready.",
            "HH_CREATE_SURFACE_WAKE_PAGE_NOT_READY",
        ),
        (
            "Browser-native GET-only extension reported M23_EXTENSION_HH_FETCH_FAILED.",
            "HH_CREATE_SURFACE_EXTENSION_M23_EXTENSION_HH_FETCH_FAILED",
        ),
        (
            "Browser-native GET-only capture timed out after extension dispatch.",
            "HH_CREATE_SURFACE_CAPTURE_TIMEOUT_AFTER_DISPATCH",
        ),
    ],
)
def test_create_surface_transport_failures_are_specific(
    message: str,
    expected: str,
) -> None:
    assert _transport_failure_code(BrowserSpikeTransportError(message)) == expected
