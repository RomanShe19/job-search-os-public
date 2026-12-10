from __future__ import annotations

from dataclasses import replace

import pytest

from resume_adaptation.materialization_freshness import (
    MaterializationFreshnessError,
    _m1_vacancy_bindings,
)
from resume_adaptation.models import (
    AdaptationDecision,
    AdaptationSpec,
    ApplicationChannel,
    dataclass_to_dict,
)
from resume_adaptation.spec_identity import expected_spec_hash


def _spec(master_content_hash: str) -> AdaptationSpec:
    provisional = AdaptationSpec(
        schema_version=1,
        spec_id="placeholder",
        opportunity_id="OPP-HASH",
        vacancy_fingerprint="sha256:" + "a" * 64,
        vacancy_source_url="https://hh.ru/vacancy/123",
        vacancy_evidence_checked_at="2026-09-14T10:00:00+00:00",
        application_channel=ApplicationChannel.HEADHUNTER,
        master_doc_id="master-doc",
        master_revision_id="master-rev",
        master_content_hash=master_content_hash,
        decision=AdaptationDecision.LIGHT_ADAPTATION,
        operations=(),
        vacancy_protected_terms=(),
        planner_runtime_version="test-runtime",
        spec_hash="placeholder",
    )
    digest = expected_spec_hash(provisional)
    return replace(
        provisional,
        spec_hash=digest,
        spec_id=f"RAS-OPP-HASH-{digest[:12]}",
    )


def _m1_report(spec: AdaptationSpec) -> dict[str, object]:
    return {
        "schema_version": 1,
        "write_mode": "READ_ONLY",
        "external_write_count": 0,
        "items": [
            {
                "opportunity_id": spec.opportunity_id,
                "vacancy_id": "123",
                "state": "PLANNED",
                "spec": dataclass_to_dict(spec),
            }
        ],
    }


def test_prefixed_m11_master_hash_binds_to_bare_spec_digest() -> None:
    digest = "c" * 64
    bindings = _m1_vacancy_bindings(
        _m1_report(_spec(digest)),
        expected_master_document_id="master-doc",
        expected_master_revision_id="master-rev",
        expected_master_content_hash="sha256:" + digest,
    )

    assert bindings == {"OPP-HASH": ("123", "https://hh.ru/vacancy/123")}


def test_prefixed_m11_master_hash_still_rejects_real_digest_drift() -> None:
    with pytest.raises(
        MaterializationFreshnessError,
        match="M13_M1_M11_MASTER_BASE_MISMATCH:OPP-HASH",
    ):
        _m1_vacancy_bindings(
            _m1_report(_spec("c" * 64)),
            expected_master_document_id="master-doc",
            expected_master_revision_id="master-rev",
            expected_master_content_hash="sha256:" + "d" * 64,
        )


@pytest.mark.parametrize(
    ("spec_hash", "m11_hash"),
    [
        ("matching-but-not-a-digest", "matching-but-not-a-digest"),
        ("c" * 64, "c" * 64),
        ("C" * 64, "sha256:" + "C" * 64),
        ("c" * 64, "sha256:not-a-digest"),
    ],
)
def test_master_hash_binding_rejects_noncanonical_representations(
    spec_hash: str,
    m11_hash: str,
) -> None:
    with pytest.raises(
        MaterializationFreshnessError,
        match="M13_M1_M11_MASTER_BASE_MISMATCH:OPP-HASH",
    ):
        _m1_vacancy_bindings(
            _m1_report(_spec(spec_hash)),
            expected_master_document_id="master-doc",
            expected_master_revision_id="master-rev",
            expected_master_content_hash=m11_hash,
        )
