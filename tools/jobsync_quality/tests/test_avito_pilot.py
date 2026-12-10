from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from jobsync_quality.avito_pilot import (
    AvitoPilotError,
    execute_pilot,
    parse_category_vacancies,
    parse_root,
    validate_pre_pilot_bindings,
)


def test_parse_root_extracts_total_and_category_routes() -> None:
    html = """
    <main>
      <div>Всего в Авито открыто 134 вакансии</div>
      <a href="/vacancies/prodazhi/">Все вакансии</a>
      <a href="/vacancies/data-science/">Все вакансии</a>
      <a href="/vacancies/prodazhi/20544/">Vacancy preview</a>
    </main>
    """
    total, category_urls = parse_root(html, "https://career.avito.com/vacancies/")
    assert total == 134
    assert category_urls == {
        "https://career.avito.com/vacancies/prodazhi/",
        "https://career.avito.com/vacancies/data-science/",
    }


def test_parse_category_vacancies_deduplicates_and_stays_in_declared_slug() -> None:
    html = """
    <a href="/vacancies/prodazhi/20544/">Менеджер по продажам</a>
    <a href="/vacancies/prodazhi/20544/">Менеджер по продажам</a>
    <a href="/vacancies/data-science/20334/">Data Scientist</a>
    <a href="https://example.test/vacancies/prodazhi/1/">External</a>
    """
    vacancies = parse_category_vacancies(
        html,
        "https://career.avito.com/vacancies/prodazhi/",
        "prodazhi",
    )
    assert vacancies == [
        {
            "title": "Менеджер по продажам",
            "url": "https://career.avito.com/vacancies/prodazhi/20544/",
            "vacancy_id": "20544",
        }
    ]


def test_parse_category_vacancies_uses_observed_non_empty_duplicate_title() -> None:
    html = """
    <a href="/vacancies/prodazhi/20544/"></a>
    <a href="/vacancies/prodazhi/20544/">  Менеджер   по продажам  </a>
    """
    vacancies = parse_category_vacancies(
        html,
        "https://career.avito.com/vacancies/prodazhi/",
        "prodazhi",
    )
    assert vacancies[0]["title"] == "Менеджер по продажам"


def test_parse_category_vacancies_fails_closed_when_title_stays_empty() -> None:
    html = '<a href="/vacancies/prodazhi/20544/"></a>'
    with pytest.raises(AvitoPilotError, match="vacancy title missing.*20544"):
        parse_category_vacancies(
            html,
            "https://career.avito.com/vacancies/prodazhi/",
            "prodazhi",
        )


def test_parse_category_vacancies_rejects_conflicting_duplicate_titles() -> None:
    html = """
    <a href="/vacancies/prodazhi/20544/">Менеджер по продажам</a>
    <a href="/vacancies/prodazhi/20544/">Другой заголовок</a>
    """
    with pytest.raises(AvitoPilotError, match="conflicting vacancy titles.*20544"):
        parse_category_vacancies(
            html,
            "https://career.avito.com/vacancies/prodazhi/",
            "prodazhi",
        )


def test_execute_pilot_persists_terminal_receipt_on_parser_stop(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    repo_root = tmp_path / "repo"
    research_root = repo_root / "research"
    research_root.mkdir(parents=True)
    (research_root / "SOURCE_REGISTRY.md").write_text("Avito", encoding="utf-8")

    intent = {
        "pilot_id": "AVITO-TEST-PARSER-STOP",
        "source_name": "Avito",
        "route_smoke": {"url": "https://career.avito.com/vacancies/"},
        "value": {"expected_root_total": 1},
        "categories": [
            {
                "name": "Продажи",
                "count": 1,
                "url": "https://career.avito.com/vacancies/prodazhi/",
            }
        ],
        "network": {},
    }
    intent_path = tmp_path / "intent.json"
    intent_path.write_text(json.dumps(intent), encoding="utf-8")
    runtime_root = tmp_path / "runtime"

    monkeypatch.setattr(
        "jobsync_quality.avito_pilot.derive_corporate_targets",
        lambda _registry: [SimpleNamespace(source_name="Avito")],
    )
    monkeypatch.setattr(
        "jobsync_quality.avito_pilot._git_blob_sha",
        lambda _repo_root, _relative_path: "a" * 40,
    )
    monkeypatch.setattr(
        "jobsync_quality.avito_pilot.assess_pilot_intent",
        lambda _intent, _sources, _blob: "PASS_SAFETY_CONTRACT",
    )
    monkeypatch.setattr(
        "jobsync_quality.avito_pilot.validate_pre_pilot_bindings",
        lambda _repo_root, _intent, _started: None,
    )
    monkeypatch.setattr(
        "jobsync_quality.avito_pilot.validate_run_start",
        lambda _start, _intent: None,
    )
    monkeypatch.setattr(
        "jobsync_quality.avito_pilot.validate_terminal_receipt",
        lambda _start, _receipt, _intent: None,
    )
    monkeypatch.setattr(
        "jobsync_quality.avito_pilot.classify_http_observation",
        lambda _intent, _observation: "ALLOW_READ",
    )

    responses = iter(
        [
            (
                {"response_sha256": "1" * 64},
                """
                <div>Всего в Авито открыто 1 вакансия</div>
                <a href="/vacancies/prodazhi/">Все вакансии</a>
                """,
            ),
            (
                {"response_sha256": "2" * 64},
                '<a href="/vacancies/prodazhi/20544/"></a>',
            ),
        ]
    )
    monkeypatch.setattr(
        "jobsync_quality.avito_pilot._fetch",
        lambda _url, _network: next(responses),
    )

    with pytest.raises(AvitoPilotError, match="vacancy title missing.*20544"):
        execute_pilot(repo_root, intent_path, runtime_root)

    run_dirs = list(runtime_root.iterdir())
    assert len(run_dirs) == 1
    terminal_path = run_dirs[0] / "terminal_receipt.json"
    terminal = json.loads(terminal_path.read_text(encoding="utf-8"))
    assert terminal["terminal_state"] == "STOPPED_SAFE"
    assert terminal["request_count"] == 2
    assert terminal["traversal_steps"] == 2
    assert "20544" in terminal["error"]
    assert terminal["external_write_count"] == 0


def _intent() -> dict:
    categories = []
    for index in range(19):
        categories.append(
            {
                "name": f"Category {index}",
                "count": 1,
                "url": f"https://career.avito.com/vacancies/category-{index}/",
            }
        )
    return {
        "source_registry_blob_sha": "a" * 40,
        "source_registry_entry_ref": f"research/SOURCE_REGISTRY.md@{'a' * 40}#Tier1:Avito",
        "route_smoke": {"checked_at": "2026-09-18T07:20:00Z"},
        "categories": categories,
        "value": {
            "baseline_ref": "baseline.md",
            "baseline_blob_sha": "b" * 40,
            "required_full_user_source_sweep_count": 0,
            "measured_user_active_minutes": None,
            "expected_root_total": 19,
            "expected_category_count": 19,
        },
    }


def test_pre_pilot_zero_touch_bindings_pass(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr(
        "jobsync_quality.avito_pilot._git_blob_sha",
        lambda _repo_root, _relative_path: "b" * 40,
    )
    validate_pre_pilot_bindings(
        tmp_path,
        _intent(),
        datetime(2026, 9, 18, 8, 0, tzinfo=UTC),
    )


def test_pre_pilot_category_sum_mismatch_fails(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr(
        "jobsync_quality.avito_pilot._git_blob_sha",
        lambda _repo_root, _relative_path: "b" * 40,
    )
    intent = _intent()
    intent["value"]["expected_root_total"] = 20
    with pytest.raises(AvitoPilotError, match="sum of declared category counts"):
        validate_pre_pilot_bindings(
            tmp_path,
            intent,
            datetime(2026, 9, 18, 8, 0, tzinfo=UTC),
        )


def test_pre_pilot_stale_route_fails(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr(
        "jobsync_quality.avito_pilot._git_blob_sha",
        lambda _repo_root, _relative_path: "b" * 40,
    )
    intent = _intent()
    intent["route_smoke"]["checked_at"] = "2026-09-16T07:20:00Z"
    with pytest.raises(AvitoPilotError, match="route smoke is stale"):
        validate_pre_pilot_bindings(
            tmp_path,
            intent,
            datetime(2026, 9, 18, 8, 0, tzinfo=UTC),
        )
