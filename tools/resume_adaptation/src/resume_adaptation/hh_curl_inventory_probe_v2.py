from __future__ import annotations

import secrets
import time
from collections.abc import Callable

from hh_retrieval.bootstrap import SessionMaterial
from hh_retrieval.phase1 import DEFAULT_TIMEOUT_SECONDS, _build_validation_opener
from hh_retrieval.runtime import RuntimePolicy

from .hh_curl_inventory_probe import (
    CURL_INVENTORY_PROBE_CONTRACT_REF,
    INVENTORY_PATH,
    MAX_SAMPLE_RESUMES,
    REPEATED_READ_DELAY_SECONDS,
    HHCurlInventoryProbeError,
    HHCurlInventoryProbeReport,
    HHCurlProbeRead,
    HHCurlProbeResumeSample,
    HTTPTransport,
    _assert_request_budget,
    _BoundedApplicantGetClient,
    _decode_html,
    _discover_resume_ids,
    _opaque_resume_ref,
    _require_authenticated_page,
    _summarize_read,
)


def run_hh_curl_inventory_probe(
    material: SessionMaterial,
    *,
    policy: RuntimePolicy,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    sample_limit: int = MAX_SAMPLE_RESUMES,
    opener: HTTPTransport | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    run_key: bytes | None = None,
) -> HHCurlInventoryProbeReport:
    """Run M4 using the target inventory surface as the authenticated session proof.

    The first GET to /applicant/resumes is a target-specific validation read. A second GET
    acquires the inventory used for discovery. This deliberately avoids the older generic
    /applicant/profile/me Phase-1 route while preserving the accepted eight-GET maximum.
    """

    if type(sample_limit) is not int or sample_limit < 1 or sample_limit > MAX_SAMPLE_RESUMES:
        raise HHCurlInventoryProbeError("SAMPLE_LIMIT_INVALID")
    if run_key is not None and (not isinstance(run_key, bytes) or len(run_key) < 16):
        raise HHCurlInventoryProbeError("RUN_KEY_INVALID")

    transport = opener if opener is not None else _build_validation_opener()
    client = _BoundedApplicantGetClient(
        material,
        policy=policy,
        timeout_seconds=timeout_seconds,
        opener=transport,
    )

    try:
        validation_status, validation_body = client.get(INVENTORY_PATH)
        request_count = 1
        _assert_request_budget(request_count)
        validation_text = _decode_html(validation_body)
        _require_authenticated_page(
            validation_status,
            path=INVENTORY_PATH,
            body=validation_text,
            require_inventory_marker=True,
        )
    except HHCurlInventoryProbeError as exc:
        raise HHCurlInventoryProbeError(f"INVENTORY_VALIDATION:{exc.code}") from exc

    try:
        inventory_status, inventory_body = client.get(INVENTORY_PATH)
        request_count += 1
        _assert_request_budget(request_count)
        inventory_text = _decode_html(inventory_body)
        _require_authenticated_page(
            inventory_status,
            path=INVENTORY_PATH,
            body=inventory_text,
            require_inventory_marker=True,
        )
    except HHCurlInventoryProbeError as exc:
        raise HHCurlInventoryProbeError(f"INVENTORY_DISCOVERY:{exc.code}") from exc

    resume_ids = _discover_resume_ids(inventory_text, expected_host=client.host)
    if not resume_ids:
        raise HHCurlInventoryProbeError("INVENTORY_RESUME_ID_NOT_FOUND")

    key = run_key if run_key is not None else secrets.token_bytes(32)
    samples: list[HHCurlProbeResumeSample] = []
    for resume_id in resume_ids[:sample_limit]:
        reads: list[HHCurlProbeRead] = []
        path = f"/resume/{resume_id}"
        for read_index in range(2):
            if read_index > 0:
                sleeper(REPEATED_READ_DELAY_SECONDS)
            try:
                status, body = client.get(path)
                request_count += 1
                _assert_request_budget(request_count)
                text = _decode_html(body)
                _require_authenticated_page(
                    status,
                    path=path,
                    body=text,
                    require_inventory_marker=False,
                )
            except HHCurlInventoryProbeError as exc:
                raise HHCurlInventoryProbeError(f"RESUME_SAMPLE:{exc.code}") from exc
            reads.append(_summarize_read(status, body=body, text=text))
        samples.append(
            HHCurlProbeResumeSample(
                resume_ref=_opaque_resume_ref(resume_id, key=key),
                reads=(reads[0], reads[1]),
            )
        )

    return HHCurlInventoryProbeReport(
        schema_version=1,
        source_contract_ref=CURL_INVENTORY_PROBE_CONTRACT_REF,
        state="PASS",
        acquisition_mode="USER_LOCAL_CURL_SESSION_GET_ONLY",
        host=client.host,
        inventory_path=INVENTORY_PATH,
        discovered_resume_count=len(resume_ids),
        sampled_resume_count=len(samples),
        authenticated_read_count=request_count,
        http_methods=("GET",),
        external_write_count=0,
        materialization_authority=False,
        version_identity_state="UNPROVEN",
        samples=tuple(samples),
    )
