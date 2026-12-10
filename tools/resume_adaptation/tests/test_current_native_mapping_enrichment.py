from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from resume_adaptation.current_native_mapping_enrichment import (
    EXPECTED_M24_REPORT_SHA256,
    CurrentNativeMappingEnrichmentError,
    run_current_native_mapping_enrichment,
)

_RESUME_IDS = ("aaaaaaaa", "bbbbbbbb", "cccccccc")


def _m24_report() -> dict[str, object]:
    return {
        "schema_version": 1,
        "state": "PASS",
        "source_contract_ref": "current-hh-native-field-presentation-mapping-v1",
        "source_m23_private_packet_sha256": (
            "4cb9e6c14b4a1987dfe16a7d47e1c362c134384ad02bf6410094d3d590383224"
        ),
        "required_section_count": 7,
        "exact_structural_field_mapping_count": 3,
        "presentation_mapping_ready_count": 0,
        "native_field_presentation_mapping_complete": False,
        "unresolved_sections": [
            "desired_role",
            "summary",
            "core_competencies",
            "experience",
            "education",
            "languages",
            "certification",
        ],
        "serialization_ready": False,
        "native_content_identity_ready_count": 0,
        "expected_content_hash_ready_count": 0,
        "inventory_version_identity_ready_count": 0,
        "write_surface_ready_count": 0,
        "post_write_readback_ready_count": 0,
        "ready_for_explicit_authorization_count": 0,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "hh_mutation_count": 0,
        "materialization_authority": False,
        "mutation_authority": False,
    }


def _initial_state(*, ambiguous_role: bool = False) -> dict[str, object]:
    resume: dict[str, object] = {
        "title": "not persisted in evidence",
        "summary": "not persisted in evidence",
        "skill_set": ["one", "two"],
        "experience": [{"company": "one"}, {"company": "two"}],
        "education": [{"name": "one"}, {"name": "two"}],
        "language": [{"id": "one"}, {"id": "two"}],
        "certificate": [{"name": "one"}, {"name": "two"}],
    }
    if ambiguous_role:
        resume["position"] = "also structural only"
    return {"resume": resume}


def _detail_html(*, ambiguous_role: bool = False) -> str:
    initial = json.dumps(_initial_state(ambiguous_role=ambiguous_role))
    return (
        "<html><body><main data-qa=\"resume-page\">"
        "<section data-qa=\"resume-title\"></section>"
        "<section data-qa=\"resume-summary\"></section>"
        "</main>"
        f"<template id=\"HH-Lux-InitialState\">{initial}</template>"
        "</body></html>"
    )


def _inventory_html() -> str:
    links = "".join(f'<a href="/resume/{resume_id}">resume</a>' for resume_id in _RESUME_IDS)
    initial = json.dumps({"applicantResumes": [f"/resume/{value}" for value in _RESUME_IDS]})
    return (
        "<html><body><div>applicantresumes</div>"
        + links
        + f'<template id="HH-Lux-InitialState">{initial}</template></body></html>'
    )


class _FakeFetcher:
    def __init__(self, *, ambiguous_role: bool = False) -> None:
        self.ambiguous_role = ambiguous_role
        self.calls: list[str] = []

    def capture(self, url: str) -> SimpleNamespace:
        self.calls.append(url)
        if url.endswith("/applicant/profile/me"):
            html = _inventory_html()
        else:
            html = _detail_html(ambiguous_role=self.ambiguous_role)
        return SimpleNamespace(status_code=200, final_url=url, html=html)


def test_enrichment_proves_complete_mapping_from_stable_json_schema() -> None:
    fetcher = _FakeFetcher()

    safe, private = run_current_native_mapping_enrichment(
        _m24_report(),
        source_m24_report_sha256=EXPECTED_M24_REPORT_SHA256,
        fetcher=fetcher,
        sleeper=lambda _seconds: None,
        run_key=b"x" * 32,
    )

    assert safe["state"] == "PASS"
    assert safe["field_mapping_ready_count"] == 7
    assert safe["presentation_mapping_ready_count"] == 7
    assert safe["native_field_presentation_mapping_complete"] is True
    assert safe["unresolved_sections"] == []
    assert safe["authenticated_get_count"] == 8
    assert safe["hh_mutation_count"] == 0
    assert safe["mutation_authority"] is False
    serialized = json.dumps(private, sort_keys=True)
    assert all(resume_id not in serialized for resume_id in _RESUME_IDS)
    assert "not persisted in evidence" not in serialized


def test_enrichment_keeps_multiple_stable_role_aliases_ambiguous() -> None:
    safe, _private = run_current_native_mapping_enrichment(
        _m24_report(),
        source_m24_report_sha256=EXPECTED_M24_REPORT_SHA256,
        fetcher=_FakeFetcher(ambiguous_role=True),
        sleeper=lambda _seconds: None,
        run_key=b"y" * 32,
    )

    desired_role = next(item for item in safe["sections"] if item["section"] == "desired_role")
    assert desired_role["field_mapping_state"] == "AMBIGUOUS_MULTIPLE_STABLE_ALIASES"
    assert safe["native_field_presentation_mapping_complete"] is False
    assert "desired_role" in safe["unresolved_sections"]


def test_enrichment_rejects_m24_source_hash_drift() -> None:
    with pytest.raises(CurrentNativeMappingEnrichmentError, match="M25_SOURCE_M24_SHA256_INVALID"):
        run_current_native_mapping_enrichment(
            _m24_report(),
            source_m24_report_sha256="0" * 64,
            fetcher=_FakeFetcher(),
            sleeper=lambda _seconds: None,
        )


def test_enrichment_rejects_mutated_m24_authority() -> None:
    report = _m24_report()
    report["hh_mutation_count"] = 1

    with pytest.raises(CurrentNativeMappingEnrichmentError, match="HH_MUTATION_COUNT_INVALID"):
        run_current_native_mapping_enrichment(
            report,
            source_m24_report_sha256=EXPECTED_M24_REPORT_SHA256,
            fetcher=_FakeFetcher(),
            sleeper=lambda _seconds: None,
        )
