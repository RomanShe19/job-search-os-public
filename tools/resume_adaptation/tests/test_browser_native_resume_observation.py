from __future__ import annotations

import json

import pytest

from hh_retrieval.phase15_browser_spike import BrowserCapture
from resume_adaptation.browser_native_resume_observation import (
    BrowserNativeResumeObservationError,
    M23_BROWSER_NATIVE_OBSERVATION_CONTRACT_REF,
    _require_exact_capture,
    run_browser_native_resume_observation,
)

_M22_SHA = "938bdfbae748b824eb23667f3c2e7eb896c9135fc3608eeb433c921b1ac83cd7"


def test_m23_rejects_inventory_path_variant_without_exposing_path() -> None:
    capture = BrowserCapture(
        status_code=200,
        final_url="https://hh.ru/applicant/profile/other",
        html="<html></html>",
    )

    with pytest.raises(BrowserNativeResumeObservationError, match="RESPONSE_PATH_MISMATCH"):
        _require_exact_capture(capture, expected_path="/applicant/profile/me")


def _m22_report() -> dict[str, object]:
    items: list[dict[str, object]] = []
    for number in range(33, 72):
        opportunity_id = f"OPP-{number:04d}"
        if opportunity_id == "OPP-0037":
            item = {
                "opportunity_id": opportunity_id,
                "current_native_binding_state": "NOT_APPLICABLE_CURRENT_NOT_PLANNABLE",
                "current_native_evidence_binding_key": None,
                "expected_content_hash": None,
                "native_content_identity_state": "NOT_APPLICABLE_NO_CURRENT_PLAN",
            }
        else:
            item = {
                "opportunity_id": opportunity_id,
                "current_native_binding_state": "BINDING_READY_NATIVE_IDENTITY_UNPROVEN",
                "current_native_evidence_binding_key": f"{number:064x}"[-64:],
                "expected_content_hash": None,
                "native_content_identity_state": "UNPROVEN",
            }
        items.append(item)
    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "current-hh-native-serialization-foundation-v1",
        "write_mode": "READ_ONLY",
        "authorization_state": "ZERO_WRITE_ONLY",
        "candidate_count": 39,
        "current_planning_ready_count": 38,
        "current_not_plannable_count": 1,
        "current_native_binding_ready_count": 38,
        "native_content_identity_ready_count": 0,
        "expected_content_hash_ready_count": 0,
        "ready_for_explicit_authorization_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
        "items": items,
    }


class _FakeFetcher:
    def __init__(self, captures: dict[str, list[BrowserCapture]]) -> None:
        self._captures = {key: list(value) for key, value in captures.items()}

    def capture(self, url: str) -> BrowserCapture:
        return self._captures[url].pop(0)


def _inventory_html() -> str:
    return """
    <html><body data-qa="applicantResumes">
      <a href="/resume/resume0001">resume</a>
      <template id="HH-Lux-InitialState">{"applicantResumes":{"items":[{"url":"/resume/resume0001"}]}}</template>
    </body></html>
    """


def _resume_html() -> str:
    return """
    <html><body>
      <section data-qa="resume-block-experience">
        <div data-qa="resume-block-experience-position">Example</div>
      </section>
      <div data-qa="skills-table" role="list"></div>
      <template id="HH-Lux-InitialState">{"resume":{"experience":[],"skills":[],"education":[],"language":[]}}</template>
    </body></html>
    """


def _resume_html_with_resume_id_key() -> str:
    return """
    <html><body>
      <section data-qa="resume-block-experience"></section>
      <template id="HH-Lux-InitialState">{"resume":{"byId":{"resume0001":{"skills":[]}}}}</template>
    </body></html>
    """


def test_m23_collects_structural_get_only_evidence_without_raw_resume_id() -> None:
    inventory = _inventory_html()
    resume = _resume_html()
    fetcher = _FakeFetcher(
        {
            "https://hh.ru/applicant/profile/me": [
                BrowserCapture(200, "https://hh.ru/applicant/profile/me", inventory),
                BrowserCapture(200, "https://hh.ru/applicant/profile/me", inventory),
            ],
            "https://hh.ru/resume/resume0001": [
                BrowserCapture(200, "https://hh.ru/resume/resume0001", resume),
                BrowserCapture(200, "https://hh.ru/resume/resume0001", resume),
            ],
        }
    )

    safe, private = run_browser_native_resume_observation(
        _m22_report(),
        source_m22_report_sha256=_M22_SHA,
        fetcher=fetcher,
        sample_limit=1,
        sleeper=lambda _seconds: None,
        run_key=b"x" * 32,
    )

    assert safe["state"] == "PASS"
    assert safe["source_contract_ref"] == M23_BROWSER_NATIVE_OBSERVATION_CONTRACT_REF
    assert safe["hh_request_methods"] == ["GET"]
    assert safe["hh_page_navigation_count"] == 0
    assert safe["authenticated_get_count"] == 4
    assert safe["stable_structure_count"] == 1
    assert safe["native_content_identity_ready_count"] == 0
    assert safe["expected_content_hash_ready_count"] == 0
    assert safe["hh_mutation_count"] == 0
    assert safe["materialization_authority"] is False
    assert private["raw_html_persisted_count"] == 0
    assert private["raw_resume_id_persisted_count"] == 0
    assert "resume0001" not in json.dumps(private, ensure_ascii=False)


def test_m23_masks_raw_resume_id_when_initial_state_uses_it_as_json_key() -> None:
    inventory = _inventory_html()
    resume = _resume_html_with_resume_id_key()
    fetcher = _FakeFetcher(
        {
            "https://hh.ru/applicant/profile/me": [
                BrowserCapture(200, "https://hh.ru/applicant/profile/me", inventory),
                BrowserCapture(200, "https://hh.ru/applicant/profile/me", inventory),
            ],
            "https://hh.ru/resume/resume0001": [
                BrowserCapture(200, "https://hh.ru/resume/resume0001", resume),
                BrowserCapture(200, "https://hh.ru/resume/resume0001", resume),
            ],
        }
    )

    _safe, private = run_browser_native_resume_observation(
        _m22_report(),
        source_m22_report_sha256=_M22_SHA,
        fetcher=fetcher,
        sample_limit=1,
        sleeper=lambda _seconds: None,
        run_key=b"x" * 32,
    )

    serialized = json.dumps(private, ensure_ascii=False)
    assert "resume0001" not in serialized
    samples = private["samples"]
    assert isinstance(samples, list)
    read = samples[0]["reads"][0]
    paths = read["structure"]["initial_state_key_paths"]
    assert "$.resume.byId.{resume_id}" in paths


def test_m23_fails_closed_on_wrong_accepted_m22_hash() -> None:
    with pytest.raises(BrowserNativeResumeObservationError, match="M23_SOURCE_M22_SHA256_INVALID"):
        run_browser_native_resume_observation(
            _m22_report(),
            source_m22_report_sha256="0" * 64,
            fetcher=_FakeFetcher({}),
            sample_limit=1,
            sleeper=lambda _seconds: None,
            run_key=b"x" * 32,
        )


def test_m23_fails_closed_on_duplicate_m22_binding() -> None:
    report = _m22_report()
    items = report["items"]
    assert isinstance(items, list)
    first = items[0]
    second = items[1]
    assert isinstance(first, dict)
    assert isinstance(second, dict)
    second["current_native_evidence_binding_key"] = first["current_native_evidence_binding_key"]

    with pytest.raises(BrowserNativeResumeObservationError, match="M23_M22_DUPLICATE_BINDING"):
        run_browser_native_resume_observation(
            report,
            source_m22_report_sha256=_M22_SHA,
            fetcher=_FakeFetcher({}),
            sample_limit=1,
            sleeper=lambda _seconds: None,
            run_key=b"x" * 32,
        )


def test_m23_fails_closed_on_structural_drift() -> None:
    inventory = _inventory_html()
    first = _resume_html()
    second = first.replace('data-qa="skills-table"', 'data-qa="skills-table-v2"')
    fetcher = _FakeFetcher(
        {
            "https://hh.ru/applicant/profile/me": [
                BrowserCapture(200, "https://hh.ru/applicant/profile/me", inventory),
                BrowserCapture(200, "https://hh.ru/applicant/profile/me", inventory),
            ],
            "https://hh.ru/resume/resume0001": [
                BrowserCapture(200, "https://hh.ru/resume/resume0001", first),
                BrowserCapture(200, "https://hh.ru/resume/resume0001", second),
            ],
        }
    )

    with pytest.raises(BrowserNativeResumeObservationError, match="RESUME_STRUCTURE_DRIFT"):
        run_browser_native_resume_observation(
            _m22_report(),
            source_m22_report_sha256=_M22_SHA,
            fetcher=fetcher,
            sample_limit=1,
            sleeper=lambda _seconds: None,
            run_key=b"x" * 32,
        )
