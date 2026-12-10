"""Native preparation evidence rejects integer coercion and identity drift."""
import hashlib

import pytest

from resume_adaptation.hh_application_surface import ApplicationCoordinator, HHApplicationSurfaceError


def _prepared(overrides: dict[str, object]) -> None:
    resume_id = "synthetic_resume_id"
    fingerprint = "sha256:" + hashlib.sha256(resume_id.encode()).hexdigest()
    cover = "Reviewed exact cover"
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=fingerprint)
    request_id = coordinator._begin(
        action="prepare_vacancy_popup", url="https://hh.ru/vacancy/134674373",
        vacancy_id="134674373", target_fingerprint=fingerprint,
        cover_text=cover, cover_required=True, role_queries=("Approved title",))
    coordinator.command()
    payload = {
        "request_id": request_id, "action": "vacancy_popup_prepared",
        "state": "POPUP_PREPARED_EXACT", "vacancy_id": "134674373",
        "target_fingerprint": fingerprint,
        "selected_resume_id": resume_id,
        "cover_sha256": "sha256:" + hashlib.sha256(cover.encode()).hexdigest(),
        "exact_resume_id_verified": True, "cover_bound_exact": True,
        "application_submits": 0, "submit_control_count": 1,
        "selected_state_ref": fingerprint, "resume_option_count": 16,
    }
    coordinator.submit_result({**payload, **overrides})
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert result.safe_summary()["application_submits"] == 0
    assert result.selected_resume_id == resume_id
    assert "selected_resume_id" not in result.safe_summary()


def test_accepts_exact_native_preparation_receipt() -> None:
    _prepared({})


@pytest.mark.parametrize("overrides", [
    {"request_id": True}, {"submit_control_count": True},
    {"submit_control_count": 1.0}, {"application_submits": False},
    {"resume_option_count": True}, {"resume_option_count": 21},
    {"vacancy_id": "134674374"}, {"cover_bound_exact": 1},
    {"exact_resume_id_verified": 1}, {"selected_state_ref": "unproven"},
    {"cover_sha256": "sha256:" + "b" * 64},
    {"target_fingerprint": "sha256:" + "b" * 64},
    {"selected_resume_id": "wrong_resume_id"}, {"selected_resume_id": None},
])
def test_rejects_unproven_native_preparation_receipt(overrides: dict[str, object]) -> None:
    with pytest.raises(HHApplicationSurfaceError):
        _prepared(overrides)
