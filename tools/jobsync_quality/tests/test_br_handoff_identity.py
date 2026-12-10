from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from jobsync_quality.br_handoff import (
    CandidateHandoffError,
    build_handoff_packet,
    validate_contract,
)

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _load(name: str) -> dict:
    value = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def test_record_id_is_bound_to_canonical_exact_url_not_numeric_segment() -> None:
    basis = _load("avito_br_candidate_basis_v2.json")
    binding = {
        "pilot_run_id": "RUN",
        "reconciliation_id": "RECON",
    }
    vacancy = {
        "category": "Управление продуктом",
        "title": "Менеджер проектов",
        "url": "https://career.avito.com/vacancies/upravlenie-produktom/20551/",
        "vacancy_id": "20551",
    }
    packet = build_handoff_packet([vacancy], basis, binding)
    record = packet["records"][0]
    expected = hashlib.sha256(vacancy["url"].encode("utf-8")).hexdigest()
    assert record["record_id"] == f"corp-avito:url:{expected}"
    assert packet["identity_basis"] == "PROVEN_CANONICAL_EXACT_URL"


def test_same_numeric_segment_on_different_exact_url_does_not_auto_merge() -> None:
    basis = _load("avito_br_candidate_basis_v2.json")
    binding = {
        "pilot_run_id": "RUN",
        "reconciliation_id": "RECON",
    }
    first = {
        "category": "Управление продуктом",
        "title": "Менеджер проектов",
        "url": "https://career.avito.com/vacancies/upravlenie-produktom/20551/",
        "vacancy_id": "20551",
    }
    moved = copy.deepcopy(first)
    moved["category"] = "Клиентский сервис"
    moved["url"] = "https://career.avito.com/vacancies/klientskiy-servis/20551/"
    first_id = build_handoff_packet([first], basis, binding)["records"][0]["record_id"]
    moved_id = build_handoff_packet([moved], basis, binding)["records"][0]["record_id"]
    assert first_id != moved_id


def test_contract_rejects_numeric_id_as_immutable_identity_basis() -> None:
    contract = _load("avito_candidate_handoff_contract.json")
    contract["identity_basis"] = "IMMUTABLE_SOURCE_NATIVE_ID"
    with pytest.raises(CandidateHandoffError, match="identity_basis"):
        validate_contract(contract)
