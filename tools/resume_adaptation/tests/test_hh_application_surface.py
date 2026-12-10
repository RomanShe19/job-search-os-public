from __future__ import annotations

from pathlib import Path
import hashlib

import pytest

from resume_adaptation.hh_application_surface import (
    ApplicationCoordinator,
    HHApplicationSurfaceError,
    _validate_application_target,
)


def _payload(request_id: int, **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "request_id": request_id,
        "action": "inspected",
        "state": "FORM_INSPECTED",
        "vacancy_id": "136680071",
        "candidate_resume_ids": [],
        "selected_resume_ids": [],
        "candidate_resume_labels": [],
        "cover_control_count": 0,
        "submit_control_count": 0,
        "qa_tokens": ["vacancy-response-submit-popup"],
        "visibility_warning_text": (
            "Чтобы откликнуться на эту вакансию, поменяйте видимость резюме на "
            "«Видно всем работодателям, зарегистрированным на hh.ru»"
        ),
        "server_state": {
            "already_applied": False,
            "response_impossible": True,
            "response_allowed": True,
            "response_letter_required": False,
            "complete_resume_ids": ["resume_complete_01", "resume_complete_02"],
            "hidden_complete_resume_ids": ["resume_complete_01", "resume_complete_02"],
            "unfinished_resume_count": 12,
            "resume_inconsistency_count": 0,
        },
    }
    payload.update(overrides)
    return payload


def _coordinator() -> tuple[ApplicationCoordinator, int]:
    coordinator = ApplicationCoordinator()
    request_id = coordinator.begin_inspect(
        url="https://hh.ru/applicant/vacancy_response?vacancyId=136680071",
        vacancy_id="136680071",
    )
    coordinator.command()
    return coordinator, request_id


def test_application_target_accepts_exact_form_route() -> None:
    _validate_application_target(
        "https://hh.ru/applicant/vacancy_response?vacancyId=136680071",
        vacancy_id="136680071",
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/applicant/vacancy_response?vacancyId=136680071",
        "https://hh.ru/vacancy/136680071",
        "https://hh.ru/applicant/vacancy_response/after_login?vacancyId=136680071",
        "https://hh.ru/applicant/vacancy_response?vacancyId=136680071#fragment",
    ],
)
def test_application_target_rejects_outside_boundary(url: str) -> None:
    with pytest.raises(HHApplicationSurfaceError, match="APP_TARGET_OUTSIDE_BOUNDARY"):
        _validate_application_target(url, vacancy_id="136680071")


def test_application_target_rejects_vacancy_mismatch() -> None:
    with pytest.raises(HHApplicationSurfaceError, match="APP_TARGET_VACANCY_MISMATCH"):
        _validate_application_target(
            "https://hh.ru/applicant/vacancy_response?vacancyId=136680072",
            vacancy_id="136680071",
        )


def test_coordinator_round_trips_server_side_response_blocker() -> None:
    coordinator, request_id = _coordinator()
    coordinator.submit_result(_payload(request_id))
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)

    assert result.already_applied is False
    assert result.response_impossible is True
    assert result.response_allowed is True
    assert result.response_letter_required is False
    assert len(result.server_resume_ids) == 2
    assert result.hidden_server_resume_ids == result.server_resume_ids
    assert result.unfinished_resume_count == 12
    assert result.resume_inconsistency_count == 0
    assert result.visibility_warning_text == (
        "Чтобы откликнуться на эту вакансию, поменяйте видимость резюме на "
        "«Видно всем работодателям, зарегистрированным на hh.ru»"
    )
    assert result.pre_submit_blocker == "APP_RESPONSE_IMPOSSIBLE_ALL_COMPLETE_RESUMES_HIDDEN"


def test_safe_summary_never_exposes_raw_resume_ids() -> None:
    coordinator, request_id = _coordinator()
    coordinator.submit_result(_payload(request_id))
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    summary = result.safe_summary()
    rendered = repr(summary)

    assert "resume_complete_01" not in rendered
    assert summary["server_resume_count"] == 2
    assert summary["hidden_server_resume_count"] == 2
    assert all(str(value).startswith("sha256:") for value in summary["server_resume_refs"])


def test_coordinator_rejects_hidden_resume_not_in_complete_set() -> None:
    coordinator, request_id = _coordinator()
    payload = _payload(request_id)
    server_state = dict(payload["server_state"])
    server_state["hidden_complete_resume_ids"] = ["resume_unknown_01"]
    payload["server_state"] = server_state

    with pytest.raises(HHApplicationSurfaceError, match="APP_HIDDEN_RESUME_NOT_COMPLETE"):
        coordinator.submit_result(payload)


def test_coordinator_rejects_missing_server_state() -> None:
    coordinator, request_id = _coordinator()
    payload = _payload(request_id)
    del payload["server_state"]

    with pytest.raises(HHApplicationSurfaceError, match="APP_SERVER_STATE_INVALID"):
        coordinator.submit_result(payload)


def test_coordinator_rejects_invalid_visibility_warning() -> None:
    coordinator, request_id = _coordinator()
    payload = _payload(request_id, visibility_warning_text=["not", "text"])

    with pytest.raises(HHApplicationSurfaceError, match="APP_VISIBILITY_WARNING_INVALID"):
        coordinator.submit_result(payload)


def test_coordinator_rejects_selected_resume_not_in_candidates() -> None:
    coordinator, request_id = _coordinator()
    payload = _payload(
        request_id,
        candidate_resume_ids=["resume_candidate_01"],
        selected_resume_ids=["resume_candidate_02"],
        candidate_resume_labels=["Delivery Manager"],
    )
    with pytest.raises(HHApplicationSurfaceError, match="APP_SELECTED_NOT_CANDIDATE"):
        coordinator.submit_result(payload)


def test_coordinator_accepts_selected_resume_when_candidate_and_server_state_healthy() -> None:
    coordinator, request_id = _coordinator()
    payload = _payload(
        request_id,
        candidate_resume_ids=["resume_complete_01"],
        selected_resume_ids=["resume_complete_01"],
        candidate_resume_labels=["Delivery Manager"],
        submit_control_count=1,
        server_state={
            "already_applied": False,
            "response_impossible": False,
            "response_allowed": True,
            "response_letter_required": False,
            "complete_resume_ids": ["resume_complete_01"],
            "hidden_complete_resume_ids": [],
            "unfinished_resume_count": 0,
            "resume_inconsistency_count": 0,
        },
    )
    coordinator.submit_result(payload)
    result = coordinator.wait_result(request_id, timeout_seconds=0.1)
    assert result.selected_resume_ids == ("resume_complete_01",)
    assert result.response_impossible is False
    assert result.submit_control_count == 1
    assert result.pre_submit_blocker is None


def test_application_inspector_never_requests_foreground_tab() -> None:
    wake = (
        Path(__file__).resolve().parents[2]
        / "hh_retrieval"
        / "browser_extension"
        / "phase15_native"
        / "application_wake.js"
    ).read_text(encoding="utf-8")

    assert "tabsCreate({ url, active: true })" not in wake
    assert "tabsCreate({ url, active: false })" in wake


def test_popup_binding_routes_only_to_bound_single_submit() -> None:
    # Synthetic coordinator contract: no Chrome and NO irreversible click.
    resume = "3fbdc248ff1139aefa0039ed1f6e733162764b"
    fp = "sha256:" + hashlib.sha256(resume.encode("utf-8")).hexdigest()
    cover = "Здравствуйте! Тестовый текст."
    cover_hash = "sha256:" + hashlib.sha256(cover.encode("utf-8")).hexdigest()
    vacancy = "134674373"
    sub = "SUB-0022"
    url = f"https://hh.ru/vacancy/{vacancy}"
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=fp)
    bind_id = coordinator.begin_bind_popup(
        url=url, vacancy_id=vacancy, target_fingerprint=fp,
        submission_id=sub, expected_title="Менеджер IT-проектов",
        cover_text=cover,
    )
    cmd = coordinator.command()
    assert cmd["action"] == "bind_popup_target"
    assert cmd["url"] == url
    assert cmd["role_queries"] == ["Менеджер IT-проектов"]
    coordinator.submit_result({
        "request_id": bind_id, "action": "vacancy_popup_prepared",
        "state": "POPUP_PREPARED_EXACT", "vacancy_id": vacancy,
        "target_fingerprint": fp, "selected_resume_id": resume,
        "cover_sha256": cover_hash, "selected_state_ref": "sha256:" + "f" * 64,
        "resume_option_count": 16, "exact_resume_id_verified": True,
        "cover_bound_exact": True, "application_submits": 0,
        "submit_control_count": 1, "submission_id": sub,
        "page_token": "a" * 32,
    })
    bound = coordinator.wait_result(bind_id, timeout_seconds=0.1)
    assert bound.state == "TARGET_BOUND_EXACT"
    assert bound.bound_resume_id == resume
    assert bound.cover_sha256 == cover_hash
    with pytest.raises(HHApplicationSurfaceError, match="APP_POPUP_SUBMIT_ROUTE_DRIFT"):
        coordinator.begin_submit(
            url=f"https://hh.ru/applicant/vacancy_response?vacancyId={vacancy}",
            vacancy_id=vacancy, target_fingerprint=fp, submission_id=sub,
            snapshot_reference="resume-snapshot:v2:OPP-0064:RSNAP2-" +
                "a" * 64 + ":sha256:" + "b" * 64,
            cover_text=cover,
        )
    submit_id = coordinator.begin_submit(
        url=url, vacancy_id=vacancy, target_fingerprint=fp, submission_id=sub,
        snapshot_reference="resume-snapshot:v2:OPP-0064:RSNAP2-" +
            "a" * 64 + ":sha256:" + "b" * 64,
        cover_text=cover,
    )
    command = coordinator.command()
    assert command["action"] == "submit_popup_once"
    assert command["raw_resume_id"] == resume
    assert command["cover_text"] == cover
    coordinator.submit_result({
        "request_id": submit_id, "action": "reconciled",
        "state": "SUBMITTED_CONFIRMED", "vacancy_id": vacancy,
        "target_fingerprint": fp, "submission_id": sub,
        "page_token": bound.page_token, "dispatch_attempted": True,
        "already_applied": True, "target_used": True,
    })
    result = coordinator.wait_result(submit_id, timeout_seconds=0.1)
    assert result.state == "SUBMITTED_CONFIRMED"
    with pytest.raises(HHApplicationSurfaceError, match="APP_SUBMISSION_ALREADY_DISPATCHED"):
        coordinator.begin_submit(
            url=url, vacancy_id=vacancy, target_fingerprint=fp, submission_id=sub,
            snapshot_reference="resume-snapshot:v2:OPP-0064:RSNAP2-" +
                "a" * 64 + ":sha256:" + "b" * 64,
            cover_text=cover,
        )


def test_popup_binding_rejects_unproven_or_changed_cover() -> None:
    resume = "3fbdc248ff1139aefa0039ed1f6e733162764b"
    fp = "sha256:" + hashlib.sha256(resume.encode("utf-8")).hexdigest()
    coordinator = ApplicationCoordinator(accepted_target_fingerprint=fp)
    bind_id = coordinator.begin_bind_popup(
        url="https://hh.ru/vacancy/134674373", vacancy_id="134674373",
        target_fingerprint=fp, submission_id="SUB-0022",
        expected_title="Менеджер IT-проектов", cover_text="approved",
    )
    coordinator.command()
    with pytest.raises(HHApplicationSurfaceError, match="APP_POPUP_PREPARATION_UNPROVEN"):
        coordinator.submit_result({
            "request_id": bind_id, "action": "vacancy_popup_prepared",
            "state": "POPUP_PREPARED_EXACT", "vacancy_id": "134674373",
            "target_fingerprint": fp, "selected_resume_id": resume,
            "cover_sha256": "sha256:" + "0" * 64,
            "selected_state_ref": "sha256:" + "f" * 64,
            "resume_option_count": 16, "exact_resume_id_verified": True,
            "cover_bound_exact": True, "application_submits": 0,
            "submit_control_count": 1, "submission_id": "SUB-0022",
            "page_token": "a" * 32,
        })


def _popup_inconsistency_probe_payload(request_id, shape):
    return {
        "request_id": request_id,
        "action": "vacancy_popup_observed",
        "state": "VACANCY_POPUP_CHOOSER_OBSERVED",
        "vacancy_id": "134674373",
        "exact_resume_id_verified": False,
        "application_submits": 0,
        "resume_option_count": 1,
        "selected_radio_count": 1,
        "resume_labels": ["Менеджер IT-проектов"],
        "observation_scope": "HH_MAGRITTE_RESUME_CARDS",
        "inconsistency_shape": shape,
    }


def _safe_shape():
    return {
        "schema_version": 1, "map_kind": "OBJECT", "map_key_count": 1,
        "numeric_root_key_count": 0,
        "numeric_root_keys_matching_resume_count": 0,
        "non_numeric_root_key_count": 1,
        "resume_key_kind": "ARRAY", "resume_array_length": 1,
        "nested_items_with_identity_field_count": 0,
        "nested_items_with_inconsistencies_field_count": 1,
        "known_resume_count": 16,
    }


def test_popup_inspection_exposes_only_bounded_structure_shape() -> None:
    co = ApplicationCoordinator()
    request_id = co.begin_popup_inspect(vacancy_id="134674373")
    co.command()
    co.submit_result(_popup_inconsistency_probe_payload(request_id, _safe_shape()))
    result = co.wait_result(request_id, timeout_seconds=0.1)
    assert result.inconsistency_shape == _safe_shape()
    assert result.safe_summary()["inconsistency_shape"]["resume_key_kind"] == "ARRAY"


@pytest.mark.parametrize("change", [
    {"numeric_root_key_count": 1},
    {"non_numeric_root_key_count": 2001},
    {"resume_key_kind": "OBJECT"},
    {"known_resume_count": True},
    {"unknown_raw_identifiers": "not allowed"},
])
def test_popup_shape_blocks_invalid_or_leaky_payload(change) -> None:
    co = ApplicationCoordinator()
    request_id = co.begin_popup_inspect(vacancy_id="134674373")
    co.command()
    with pytest.raises(HHApplicationSurfaceError, match="APP_INCONSISTENCY_SHAPE_INVALID"):
        co.submit_result(_popup_inconsistency_probe_payload(
            request_id, {**_safe_shape(), **change}))


def _cover_shape():
    return {
        "schema_version": 1,
        "exact_cover_control_count": 0,
        "exact_letter_toggle_total": 0,
        "exact_letter_toggle_visible": 0,
        "exact_letter_toggle_enabled": 0,
        "visible_textarea_count": 0,
        "visible_text_input_count": 1,
        "visible_dialog_count": 1,
        "controls": [
            {"tag": "BUTTON", "qa": "vacancy-response-letter-button",
             "in_dialog": True, "disabled": False},
            {"tag": "TEXTAREA", "qa": None,
             "in_dialog": True, "disabled": False},
        ],
    }


def test_popup_cover_topology_no_submit_strict_shape():
    resume = "3fbdc248ff1139aefa0039ed1f6e733162764b"
    fp = "sha256:" + hashlib.sha256(resume.encode()).hexdigest()
    co = ApplicationCoordinator(accepted_target_fingerprint=fp)
    request_id = co.begin_popup_cover_inspect(
        vacancy_id="134674373", target_fingerprint=fp,
        expected_title="Менеджер IT-проектов",
    )
    cmd = co.command()
    assert cmd["action"] == "inspect_popup_cover_structure"
    assert cmd["role_queries"] == ["Менеджер IT-проектов"]
    assert "submission_id" not in cmd and "cover_text" not in cmd
    body = _popup_inconsistency_probe_payload(request_id, None)
    body.pop("inconsistency_shape")
    body["cover_probe"] = _cover_shape()
    co.submit_result(body)
    result = co.wait_result(request_id, timeout_seconds=0.1)
    assert result.cover_probe == _cover_shape()
    assert result.safe_summary()["cover_probe"] == _cover_shape()


@pytest.mark.parametrize("change", [
    {"extra_raw_dom": "<textarea>Private</textarea>"},
    {"exact_letter_toggle_enabled": 1},
    {"controls": [{"tag": "BUTTON", "qa": "resume-card-link-123456789012",
                  "in_dialog": True, "disabled": False}]},
    {"controls": [{"tag": "BUTTON", "qa": "vacancy-response-letter-button",
                  "in_dialog": 1, "disabled": False}]},
])
def test_popup_cover_topology_rejects_untrusted_or_leaky_fields(change):
    resume = "3fbdc248ff1139aefa0039ed1f6e733162764b"
    fp = "sha256:" + hashlib.sha256(resume.encode()).hexdigest()
    co = ApplicationCoordinator(accepted_target_fingerprint=fp)
    request_id = co.begin_popup_cover_inspect(
        vacancy_id="134674373", target_fingerprint=fp,
        expected_title="Менеджер IT-проектов",
    )
    co.command()
    body = _popup_inconsistency_probe_payload(request_id, None)
    body.pop("inconsistency_shape")
    body["cover_probe"] = {**_cover_shape(), **change}
    with pytest.raises(HHApplicationSurfaceError, match="APP_COVER_STRUCTURE_INVALID"):
        co.submit_result(body)
