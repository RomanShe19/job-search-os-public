from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from jobsync_quality.avito_reconcile import (
    AvitoReconciliationError,
    parse_category_independent,
    parse_root_independent,
    reconcile,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_independent_parsers_extract_root_and_exact_category_urls() -> None:
    root_html = """
    <div>Всего в Авито открыто 2 вакансии</div>
    <a href='/vacancies/prodazhi/'>Все вакансии</a>
    <a href='/vacancies/data-science/'>Все вакансии</a>
    """
    total, categories = parse_root_independent(
        root_html,
        "https://career.avito.com/vacancies/",
    )
    assert total == 2
    assert categories == {
        "https://career.avito.com/vacancies/prodazhi/",
        "https://career.avito.com/vacancies/data-science/",
    }

    category_html = """
    <a href='/vacancies/prodazhi/100/'>A</a>
    <a href='/vacancies/prodazhi/100/'>A duplicate</a>
    <a href='/vacancies/data-science/200/'>Other category</a>
    """
    assert parse_category_independent(
        category_html,
        "https://career.avito.com/vacancies/prodazhi/",
        "prodazhi",
    ) == {"https://career.avito.com/vacancies/prodazhi/100/": "100"}


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _build_fixture(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    runtime_root = tmp_path / "runtime"
    run_id = "AVITO-20260918T082059Z-test"
    run_dir = runtime_root / run_id
    packet_path = run_dir / "candidate_packet.json"
    terminal_path = run_dir / "terminal_receipt.json"
    packet = {
        "run_id": run_id,
        "root_total": 2,
        "category_count": 2,
        "vacancy_count": 2,
        "categories": [
            {
                "name": "Продажи",
                "url": "https://career.avito.com/vacancies/prodazhi/",
                "observed_count": 1,
            },
            {
                "name": "Data Science",
                "url": "https://career.avito.com/vacancies/data-science/",
                "observed_count": 1,
            },
        ],
        "vacancies": [
            {
                "category": "Продажи",
                "url": "https://career.avito.com/vacancies/prodazhi/100/",
                "vacancy_id": "100",
            },
            {
                "category": "Data Science",
                "url": "https://career.avito.com/vacancies/data-science/200/",
                "vacancy_id": "200",
            },
        ],
    }
    terminal = {"run_id": run_id, "terminal_state": "COMPLETED_BOUNDED"}
    _write_json(packet_path, packet)
    _write_json(terminal_path, terminal)
    expectation = {
        "schema_version": 1,
        "pilot_run_id": run_id,
        "pilot_head": "a" * 40,
        "source_name": "Avito",
        "source_url": "https://career.avito.com/vacancies/",
        "candidate_packet_sha256": _sha256(packet_path),
        "terminal_receipt_sha256": _sha256(terminal_path),
        "expected_root_total": 2,
        "expected_category_count": 2,
        "expected_vacancy_count": 2,
        "network": {
            "allowed_host": "career.avito.com",
            "max_requests": 20,
            "timeout_seconds": 20,
            "max_response_bytes": 2_000_000,
            "allowed_content_type": "text/html",
        },
    }
    expectation_path = tmp_path / "expectation.json"
    _write_json(expectation_path, expectation)
    pages = {
        "https://career.avito.com/vacancies/": """
            <div>Всего в Авито открыто 2 вакансии</div>
            <a href='/vacancies/prodazhi/'>Все вакансии</a>
            <a href='/vacancies/data-science/'>Все вакансии</a>
        """,
        "https://career.avito.com/vacancies/prodazhi/": (
            "<a href='/vacancies/prodazhi/100/'>A</a>"
        ),
        "https://career.avito.com/vacancies/data-science/": (
            "<a href='/vacancies/data-science/200/'>B</a>"
        ),
    }
    return runtime_root, expectation_path, pages


def test_reconcile_requires_exact_url_and_id_equality(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_root, expectation_path, pages = _build_fixture(tmp_path)
    monkeypatch.setattr(
        "jobsync_quality.avito_reconcile._fetch_html",
        lambda url, _network: pages[url],
    )
    result = reconcile(runtime_root, expectation_path)
    assert result["state"] == "RECONCILED_EXACT"
    assert result["exact_url_count"] == 2
    assert result["exact_id_count"] == 2
    assert result["missing_count"] == 0
    assert result["extra_count"] == 0
    assert result["request_count"] == 3
    assert result["external_write_count"] == 0


def test_reconcile_fails_on_exact_url_mismatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_root, expectation_path, pages = _build_fixture(tmp_path)
    pages["https://career.avito.com/vacancies/prodazhi/"] = (
        "<a href='/vacancies/prodazhi/999/'>Different</a>"
    )
    monkeypatch.setattr(
        "jobsync_quality.avito_reconcile._fetch_html",
        lambda url, _network: pages[url],
    )
    with pytest.raises(AvitoReconciliationError, match="exact URL mismatch"):
        reconcile(runtime_root, expectation_path)


def test_reconcile_rejects_duplicate_vacancy_ids_before_network(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_root, expectation_path, _pages = _build_fixture(tmp_path)
    expectation = json.loads(expectation_path.read_text(encoding="utf-8"))
    packet_path = runtime_root / expectation["pilot_run_id"] / "candidate_packet.json"
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    packet["vacancies"][1]["vacancy_id"] = "100"
    _write_json(packet_path, packet)
    expectation["candidate_packet_sha256"] = _sha256(packet_path)
    _write_json(expectation_path, expectation)
    monkeypatch.setattr(
        "jobsync_quality.avito_reconcile._fetch_html",
        lambda _url, _network: pytest.fail("network must not be reached"),
    )
    with pytest.raises(AvitoReconciliationError, match="duplicate vacancy_id"):
        reconcile(runtime_root, expectation_path)
