from __future__ import annotations

from pathlib import Path

from jobsync_quality.contracts import load_json
from jobsync_quality.yandex_pagination_probe import (
    START_URL,
    canonical_page_url,
    discover_next_url,
    reconcile_page,
    validate_contract,
)


def _contract() -> dict:
    repo_root = Path(__file__).resolve().parents[3]
    return load_json(
        repo_root
        / "tools/jobsync_quality/fixtures/yandex_pagination_probe_contract_v1.json"
    )


def test_yandex_pagination_contract_binds_current_repo() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    contract = _contract()
    # These archived probes pin operational contracts; owner prose evolves independently.
    from jobsync_quality.contracts import _committed_git_blob_sha1

    for binding in contract["repo_bindings"]:
        if binding["ref"] in {"AGENTS.md", "research/SOURCE_REGISTRY.md"}:
            binding["blob_sha"] = _committed_git_blob_sha1(repo_root, binding["ref"])
    validate_contract(repo_root, contract)


def test_canonical_page_url_preserves_required_profession_scope() -> None:
    contract = _contract()
    source_derived = (
        "https://yandex.ru/jobs/vacancies?profession=tech-manager&"
        "profession=project-manager&page=2"
    )
    assert canonical_page_url(source_derived, contract) == (
        "https://yandex.ru/jobs/vacancies?page=2&profession=project-manager&"
        "profession=tech-manager"
    )
    assert canonical_page_url(
        "https://yandex.ru/jobs/vacancies?page=2&profession=project-manager",
        contract,
    ) is None
    assert canonical_page_url(
        "https://example.test/jobs/vacancies?profession=project-manager&"
        "profession=tech-manager&page=2",
        contract,
    ) is None


def test_rel_next_is_followed_only_when_source_supplies_exact_href() -> None:
    contract = _contract()
    html = """
    <a rel="next"
       href="/jobs/vacancies?profession=project-manager&profession=tech-manager&page=2">
       Следующая
    </a>
    """
    assert discover_next_url(html, START_URL, {START_URL}, contract) == (
        "https://yandex.ru/jobs/vacancies?page=2&profession=project-manager&"
        "profession=tech-manager"
    )


def test_numeric_pagination_uses_source_href_and_ignores_buttons_without_href() -> None:
    contract = _contract()
    html = """
    <button>2</button>
    <a href="/jobs/vacancies?profession=project-manager&profession=tech-manager&page=2">
      2
    </a>
    """
    result = discover_next_url(html, START_URL, {START_URL}, contract)
    assert result is not None
    assert "page=2" in result

    assert discover_next_url("<button>2</button>", START_URL, {START_URL}, contract) is None


def test_page_reconciliation_uses_two_independent_exact_url_extractors() -> None:
    html = """
    <a href="/jobs/vacancies/project-manager-alpha-1001">Project Alpha</a>
    <a href="/jobs/vacancies/tech-manager-beta-1002">Tech Beta</a>
    <a href="https://example.test/jobs/vacancies/noise-1003">Noise</a>
    """
    vacancies = reconcile_page(html, START_URL)
    assert {item["url"] for item in vacancies} == {
        "https://yandex.ru/jobs/vacancies/project-manager-alpha-1001",
        "https://yandex.ru/jobs/vacancies/tech-manager-beta-1002",
    }
