from hh_retrieval.qualification_models import QualificationReasonCode


def test_qualification_reason_codes_are_unique_and_stable() -> None:
    values = [reason.value for reason in QualificationReasonCode]
    assert len(values) == len(set(values))
    assert "PIPELINE_SNAPSHOT_INVALID" in values
    assert "SEMANTIC_ADAPTER_FAILED" in values
    assert "CANDIDATE_BATCH_INVALID" in values
    assert "UNEXPECTED_LOCAL_ERROR" in values
