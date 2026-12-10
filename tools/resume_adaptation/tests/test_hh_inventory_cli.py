from __future__ import annotations

import json
from pathlib import Path

import pytest

from resume_adaptation.hh_inventory_cli import run

ACCOUNT = "sha256:" + "a" * 64
CONTENT = "sha256:" + "c" * 64
ARTIFACT = "e" * 64
MASTER_HASH = "f" * 64


def _payload(*, bound: bool = True, records=None):
    if records is None:
        records = [
            {
                "hh_resume_id": "resume-1",
                "version_token": "v1",
                "availability": "ACTIVE",
                "is_current": True,
                "observed_at": "2026-09-11T08:59:00+00:00",
                "content_hash": CONTENT,
            }
        ]
    bindings = []
    if bound and records:
        bindings = [
            {
                "account_scope_hash": ACCOUNT,
                "hh_resume_id": "resume-1",
                "version_token": "v1",
                "artifact_identity_key": ARTIFACT,
                "master_revision_id": "rev-1",
                "master_content_hash": MASTER_HASH,
                "content_hash": CONTENT,
                "captured_at": "2026-09-11T08:30:00+00:00",
            }
        ]
    return {
        "schema_version": 1,
        "captured_at": "2026-09-11T09:00:00+00:00",
        "account_scope_hash": ACCOUNT,
        "records": records,
        "trusted_bindings": bindings,
        "submitted_versions": [],
        "current_master_revision_id": "rev-1",
        "current_master_content_hash": MASTER_HASH,
        "now": "2026-09-11T09:05:00+00:00",
        "max_age_seconds": 600,
    }


def _write(tmp_path: Path, payload) -> Path:
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_cli_reports_bound_inventory_without_external_writes_or_raw_ids(tmp_path: Path) -> None:
    report = run(_write(tmp_path, _payload()))
    assert report["write_mode"] == "READ_ONLY"
    assert report["external_write_count"] == 0
    assert report["authorization_state"] == "SANITIZED_LOCAL_INPUT_ONLY"
    assert report["materialization_safe"] is True
    assert report["current_record_count"] == 1
    assert report["mapped_current_count"] == 1
    assert report["inventory_state_counts"] == {"ACTIVE": 1}
    assert "resume-1" not in json.dumps(report, ensure_ascii=False)


def test_cli_allows_empty_inventory_as_complete_snapshot(tmp_path: Path) -> None:
    report = run(_write(tmp_path, _payload(records=[])))
    assert report["materialization_safe"] is True
    assert report["current_record_count"] == 0
    assert report["mapped_inventory_count"] == 0


def test_cli_reports_unbound_current_version_as_blocking(tmp_path: Path) -> None:
    report = run(_write(tmp_path, _payload(bound=False)))
    assert report["materialization_safe"] is False
    assert report["issue_counts"] == {"CURRENT_VERSION_UNBOUND": 1}
    assert report["external_write_count"] == 0


@pytest.mark.parametrize("field", ["cookies", "raw_html", "authorization", "session_storage"])
def test_cli_rejects_sensitive_or_unknown_root_fields(tmp_path: Path, field: str) -> None:
    payload = _payload()
    payload[field] = "must-not-enter-sanitized-contract"
    with pytest.raises(ValueError, match="HH_INVENTORY_UNKNOWN_FIELD:root"):
        run(_write(tmp_path, payload))


@pytest.mark.parametrize("field", ["title", "url", "html", "headers"])
def test_cli_rejects_non_contract_record_fields(tmp_path: Path, field: str) -> None:
    payload = _payload()
    payload["records"][0][field] = "not-part-of-identity"
    with pytest.raises(ValueError, match="HH_INVENTORY_UNKNOWN_FIELD:record"):
        run(_write(tmp_path, payload))


def test_cli_rejects_integer_as_boolean(tmp_path: Path) -> None:
    payload = _payload()
    payload["records"][0]["is_current"] = 1
    with pytest.raises(ValueError, match="HH_INVENTORY_BOOL_INVALID:is_current"):
        run(_write(tmp_path, payload))


def test_cli_rejects_invalid_schema_version(tmp_path: Path) -> None:
    payload = _payload()
    payload["schema_version"] = 2
    with pytest.raises(ValueError, match="HH_INVENTORY_SCHEMA_VERSION_INVALID"):
        run(_write(tmp_path, payload))
