from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from jobsync_quality.contracts import load_json

_TOTAL_RE = re.compile(
    r"Всего\s+в\s+Авито\s+открыто\s+(\d+)\s+ваканс",
    re.IGNORECASE,
)
_HREF_RE = re.compile(r"href\s*=\s*['\"]([^'\"]+)['\"]", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_CATEGORY_PATH_RE = re.compile(r"^/vacancies/([^/]+)/$")
_DETAIL_PATH_RE = re.compile(r"^/vacancies/([^/]+)/(\d+)/$")
_STRONG_CHALLENGE_MARKERS = (
    b"captcha",
    b"cf-chl-",
    b"challenge-platform",
    b"<title>access denied",
)


class AvitoReconciliationError(RuntimeError):
    """Raised when independent Avito reconciliation cannot complete safely."""


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _normalized_text(raw_html: str) -> str:
    text = _TAG_RE.sub(" ", raw_html)
    return " ".join(html_lib.unescape(text).split())


def _official_hrefs(raw_html: str, base_url: str) -> list[str]:
    result: list[str] = []
    for raw_href in _HREF_RE.findall(raw_html):
        absolute = urljoin(base_url, html_lib.unescape(raw_href))
        parsed = urlsplit(absolute)
        if parsed.scheme != "https" or parsed.hostname != "career.avito.com":
            continue
        result.append(f"https://career.avito.com{parsed.path}")
    return result


def parse_root_independent(raw_html: str, base_url: str) -> tuple[int, set[str]]:
    match = _TOTAL_RE.search(_normalized_text(raw_html))
    if match is None:
        raise AvitoReconciliationError("independent parser did not find root total")
    categories: set[str] = set()
    for absolute in _official_hrefs(raw_html, base_url):
        parsed = urlsplit(absolute)
        if _CATEGORY_PATH_RE.fullmatch(parsed.path) is not None:
            categories.add(absolute)
    return int(match.group(1)), categories


def parse_category_independent(
    raw_html: str,
    base_url: str,
    expected_slug: str,
) -> dict[str, str]:
    vacancies: dict[str, str] = {}
    for absolute in _official_hrefs(raw_html, base_url):
        parsed = urlsplit(absolute)
        match = _DETAIL_PATH_RE.fullmatch(parsed.path)
        if match is None or match.group(1) != expected_slug:
            continue
        canonical = f"https://career.avito.com{parsed.path}"
        vacancies[canonical] = match.group(2)
    return vacancies


def _fetch_html(url: str, network: dict[str, Any]) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != network["allowed_host"]:
        raise AvitoReconciliationError("reconciliation URL is outside the allowed host")
    request = Request(
        url,
        headers={
            "Accept": "text/html",
            "User-Agent": "JobSync-Avito-Independent-Reconciliation/0.1",
        },
        method="GET",
    )
    opener = build_opener(_NoRedirectHandler())
    try:
        response = opener.open(request, timeout=network["timeout_seconds"])
    except HTTPError as exc:
        if 300 <= exc.code < 400:
            raise AvitoReconciliationError(
                f"redirect not allowed during reconciliation: {exc.code}"
            ) from exc
        raise AvitoReconciliationError(
            f"HTTP error during reconciliation: {exc.code}"
        ) from exc
    except URLError as exc:
        raise AvitoReconciliationError(
            f"network error during reconciliation: {exc.reason}"
        ) from exc

    with response:
        if response.status != 200:
            raise AvitoReconciliationError(
                f"unexpected reconciliation HTTP status: {response.status}"
            )
        content_type = response.headers.get_content_type()
        if content_type != network["allowed_content_type"]:
            raise AvitoReconciliationError(
                f"unexpected reconciliation content type: {content_type}"
            )
        body = response.read(network["max_response_bytes"] + 1)
        if len(body) > network["max_response_bytes"]:
            raise AvitoReconciliationError("reconciliation response exceeded byte limit")
        lowered = body.lower()
        if any(marker in lowered for marker in _STRONG_CHALLENGE_MARKERS):
            raise AvitoReconciliationError("challenge detected during reconciliation")
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            return body.decode(charset, errors="strict")
        except (LookupError, UnicodeDecodeError) as exc:
            raise AvitoReconciliationError(
                "reconciliation response could not be decoded strictly"
            ) from exc


def _validate_expectation(expectation: dict[str, Any]) -> None:
    if expectation.get("schema_version") != 1:
        raise AvitoReconciliationError("expectation schema_version must be 1")
    if expectation.get("source_name") != "Avito":
        raise AvitoReconciliationError("expectation source_name must be Avito")
    source_url = expectation.get("source_url")
    if source_url != "https://career.avito.com/vacancies/":
        raise AvitoReconciliationError("unexpected reconciliation source_url")
    for field in ("candidate_packet_sha256", "terminal_receipt_sha256"):
        value = expectation.get(field)
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise AvitoReconciliationError(f"{field} must be a SHA-256 hex digest")
    network = expectation.get("network")
    if not isinstance(network, dict):
        raise AvitoReconciliationError("network expectation must be an object")
    if network.get("allowed_host") != "career.avito.com":
        raise AvitoReconciliationError("allowed_host must be career.avito.com")
    if network.get("max_requests") != 20:
        raise AvitoReconciliationError("max_requests must remain 20")
    if network.get("timeout_seconds") != 20:
        raise AvitoReconciliationError("timeout_seconds must remain 20")
    if network.get("max_response_bytes") != 2_000_000:
        raise AvitoReconciliationError("max_response_bytes must remain 2000000")
    if network.get("allowed_content_type") != "text/html":
        raise AvitoReconciliationError("allowed_content_type must remain text/html")


def _load_bound_packet(
    runtime_root: Path,
    expectation: dict[str, Any],
) -> tuple[dict[str, Any], Path, Path]:
    run_id = expectation.get("pilot_run_id")
    if not isinstance(run_id, str) or not run_id.startswith("AVITO-"):
        raise AvitoReconciliationError("pilot_run_id is invalid")
    run_dir = runtime_root / run_id
    packet_path = run_dir / "candidate_packet.json"
    terminal_path = run_dir / "terminal_receipt.json"
    if not packet_path.is_file():
        raise AvitoReconciliationError("bound candidate packet is missing")
    if not terminal_path.is_file():
        raise AvitoReconciliationError("bound terminal receipt is missing")
    if _sha256(packet_path) != expectation["candidate_packet_sha256"]:
        raise AvitoReconciliationError("candidate packet SHA-256 mismatch")
    if _sha256(terminal_path) != expectation["terminal_receipt_sha256"]:
        raise AvitoReconciliationError("terminal receipt SHA-256 mismatch")
    packet = load_json(packet_path)
    if packet.get("run_id") != run_id:
        raise AvitoReconciliationError("candidate packet run_id mismatch")
    if packet.get("root_total") != expectation.get("expected_root_total"):
        raise AvitoReconciliationError("candidate packet root_total mismatch")
    if packet.get("category_count") != expectation.get("expected_category_count"):
        raise AvitoReconciliationError("candidate packet category_count mismatch")
    if packet.get("vacancy_count") != expectation.get("expected_vacancy_count"):
        raise AvitoReconciliationError("candidate packet vacancy_count mismatch")
    return packet, packet_path, terminal_path


def _packet_sets(packet: dict[str, Any]) -> tuple[dict[str, set[str]], set[str], set[str]]:
    categories = packet.get("categories")
    vacancies = packet.get("vacancies")
    if not isinstance(categories, list) or not isinstance(vacancies, list):
        raise AvitoReconciliationError("candidate packet collections are invalid")
    by_name: dict[str, set[str]] = {}
    for category in categories:
        if not isinstance(category, dict):
            raise AvitoReconciliationError("candidate packet category is invalid")
        name = category.get("name")
        if not isinstance(name, str) or not name:
            raise AvitoReconciliationError("candidate packet category name is invalid")
        by_name[name] = set()

    all_urls: set[str] = set()
    all_ids: set[str] = set()
    for vacancy in vacancies:
        if not isinstance(vacancy, dict):
            raise AvitoReconciliationError("candidate packet vacancy is invalid")
        category = vacancy.get("category")
        url = vacancy.get("url")
        vacancy_id = vacancy.get("vacancy_id")
        if category not in by_name:
            raise AvitoReconciliationError("vacancy references unknown category")
        if not isinstance(url, str) or not isinstance(vacancy_id, str):
            raise AvitoReconciliationError("vacancy identity is invalid")
        if url in all_urls:
            raise AvitoReconciliationError("candidate packet has duplicate exact URL")
        if vacancy_id in all_ids:
            raise AvitoReconciliationError("candidate packet has duplicate vacancy_id")
        by_name[category].add(url)
        all_urls.add(url)
        all_ids.add(vacancy_id)
    return by_name, all_urls, all_ids


def reconcile(
    runtime_root: Path,
    expectation_path: Path,
) -> dict[str, Any]:
    expectation = load_json(expectation_path)
    _validate_expectation(expectation)
    packet, packet_path, _terminal_path = _load_bound_packet(runtime_root, expectation)
    packet_by_name, packet_urls, packet_ids = _packet_sets(packet)

    categories = packet["categories"]
    declared_urls = {item["url"] for item in categories}
    network = expectation["network"]
    request_count = 0

    root_html = _fetch_html(expectation["source_url"], network)
    request_count += 1
    current_total, current_category_urls = parse_root_independent(
        root_html,
        expectation["source_url"],
    )
    if current_total != expectation["expected_root_total"]:
        raise AvitoReconciliationError(
            f"root total changed: expected={expectation['expected_root_total']} "
            f"observed={current_total}"
        )
    missing_category_routes = sorted(declared_urls - current_category_urls)
    if missing_category_routes:
        raise AvitoReconciliationError(
            f"category routes missing from independent root read: {missing_category_routes}"
        )

    observed_urls: set[str] = set()
    observed_ids: set[str] = set()
    category_results: list[dict[str, Any]] = []
    for category in categories:
        category_url = category["url"]
        slug_match = _CATEGORY_PATH_RE.fullmatch(urlsplit(category_url).path)
        if slug_match is None:
            raise AvitoReconciliationError("candidate packet category URL is invalid")
        slug = slug_match.group(1)
        raw_html = _fetch_html(category_url, network)
        request_count += 1
        if request_count > network["max_requests"]:
            raise AvitoReconciliationError("reconciliation request ceiling exceeded")
        current = parse_category_independent(raw_html, category_url, slug)
        current_urls = set(current)
        current_ids = set(current.values())
        expected_urls = packet_by_name[category["name"]]
        missing = sorted(expected_urls - current_urls)
        extra = sorted(current_urls - expected_urls)
        if missing or extra:
            raise AvitoReconciliationError(
                f"exact URL mismatch for {category['name']}: "
                f"missing={missing} extra={extra}"
            )
        if len(current_urls) != category["observed_count"]:
            raise AvitoReconciliationError(
                f"category count mismatch for {category['name']}: "
                f"packet={category['observed_count']} current={len(current_urls)}"
            )
        duplicate_urls = observed_urls & current_urls
        duplicate_ids = observed_ids & current_ids
        if duplicate_urls:
            raise AvitoReconciliationError(
                f"cross-category duplicate exact URLs: {sorted(duplicate_urls)}"
            )
        if duplicate_ids:
            raise AvitoReconciliationError(
                f"cross-category duplicate vacancy IDs: {sorted(duplicate_ids)}"
            )
        observed_urls.update(current_urls)
        observed_ids.update(current_ids)
        category_results.append(
            {
                "name": category["name"],
                "exact_url_count": len(current_urls),
                "exact_id_count": len(current_ids),
                "missing_count": 0,
                "extra_count": 0,
            }
        )

    if observed_urls != packet_urls:
        raise AvitoReconciliationError("full exact URL union differs from candidate packet")
    if observed_ids != packet_ids:
        raise AvitoReconciliationError("full exact vacancy ID union differs from candidate packet")
    if len(observed_urls) != expectation["expected_vacancy_count"]:
        raise AvitoReconciliationError("full exact URL union count is unexpected")

    ended = datetime.now(UTC)
    receipt = {
        "schema_version": 1,
        "reconciliation_id": (
            f"AVITO-RECON-{ended.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
        ),
        "pilot_run_id": expectation["pilot_run_id"],
        "state": "RECONCILED_EXACT",
        "candidate_packet_path": str(packet_path),
        "candidate_packet_sha256": expectation["candidate_packet_sha256"],
        "root_total": current_total,
        "category_count": len(category_results),
        "exact_url_count": len(observed_urls),
        "exact_id_count": len(observed_ids),
        "missing_count": 0,
        "extra_count": 0,
        "request_count": request_count,
        "external_write_count": 0,
        "categories": category_results,
        "ended_at": ended.isoformat().replace("+00:00", "Z"),
    }
    run_dir = runtime_root / expectation["pilot_run_id"]
    receipt_path = run_dir / f"{receipt['reconciliation_id']}.json"
    receipt_path.write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {
        **receipt,
        "reconciliation_receipt_path": str(receipt_path),
        "reconciliation_receipt_sha256": _sha256(receipt_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime-root", required=True, type=Path)
    parser.add_argument("--expectation", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = reconcile(
            args.runtime_root.resolve(),
            args.expectation.resolve(),
        )
    except AvitoReconciliationError as exc:
        print(
            json.dumps(
                {"state": "FAILED_SAFE", "error": str(exc)},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
