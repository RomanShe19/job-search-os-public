from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from jobsync_quality.contracts import derive_corporate_targets, load_json
from jobsync_quality.pilot_safety import (
    PASS_SAFETY_CONTRACT,
    PilotSafetyError,
    assess_pilot_intent,
    classify_http_observation,
    validate_run_start,
    validate_terminal_receipt,
)

_ROUTE_TTL = timedelta(hours=24)
_ROOT_TOTAL_RE = re.compile(r"Всего\s+в\s+Авито\s+открыто\s+(\d+)\s+ваканс", re.IGNORECASE)
_DETAIL_PATH_RE = re.compile(r"^/vacancies/([^/]+)/(\d+)/$")
_CATEGORY_PATH_RE = re.compile(r"^/vacancies/([^/]+)/$")
_STRONG_CHALLENGE_MARKERS = (
    b"captcha",
    b"cf-chl-",
    b"challenge-platform",
    b"<title>access denied",
)


class AvitoPilotError(RuntimeError):
    """Raised when the source-local Avito pilot cannot continue safely."""


class AvitoPageParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.text_parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._link_url: str | None = None
        self._link_parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        href = dict(attrs).get("href")
        if not href:
            return
        self._link_url = urljoin(self.base_url, href)
        self._link_parts = []

    def handle_data(self, data: str) -> None:
        self.text_parts.append(data)
        if self._link_parts is not None:
            self._link_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or self._link_url is None or self._link_parts is None:
            return
        text = " ".join("".join(self._link_parts).split())
        self.links.append((self._link_url, text))
        self._link_url = None
        self._link_parts = None

    @property
    def normalized_text(self) -> str:
        return " ".join(" ".join(self.text_parts).split())


def parse_root(html: str, base_url: str) -> tuple[int, set[str]]:
    parser = AvitoPageParser(base_url)
    parser.feed(html)
    parser.close()
    match = _ROOT_TOTAL_RE.search(parser.normalized_text)
    if match is None:
        raise AvitoPilotError("root total vacancy count was not parsed")
    category_urls: set[str] = set()
    for absolute, _text in parser.links:
        parsed = urlsplit(absolute)
        if parsed.scheme != "https" or parsed.hostname != "career.avito.com":
            continue
        if _CATEGORY_PATH_RE.fullmatch(parsed.path):
            category_urls.add(f"https://career.avito.com{parsed.path}")
    return int(match.group(1)), category_urls


def parse_category_vacancies(html: str, base_url: str, expected_slug: str) -> list[dict[str, str]]:
    parser = AvitoPageParser(base_url)
    parser.feed(html)
    parser.close()
    vacancies_by_url: dict[str, dict[str, str]] = {}
    for absolute, title in parser.links:
        parsed = urlsplit(absolute)
        if parsed.scheme != "https" or parsed.hostname != "career.avito.com":
            continue
        match = _DETAIL_PATH_RE.fullmatch(parsed.path)
        if match is None or match.group(1) != expected_slug:
            continue
        canonical = f"https://career.avito.com{parsed.path}"
        normalized_title = " ".join(title.split())
        existing = vacancies_by_url.get(canonical)
        if existing is None:
            vacancies_by_url[canonical] = {
                "title": normalized_title,
                "url": canonical,
                "vacancy_id": match.group(2),
            }
            continue
        existing_title = existing["title"]
        if existing_title and normalized_title and existing_title != normalized_title:
            raise AvitoPilotError(f"conflicting vacancy titles for {canonical}")
        if not existing_title and normalized_title:
            existing["title"] = normalized_title

    vacancies = list(vacancies_by_url.values())
    for vacancy in vacancies:
        if not vacancy["title"]:
            raise AvitoPilotError(f"vacancy title missing for {vacancy['url']}")
    return vacancies


def _git_blob_sha(repo_root: Path, relative_path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", f"HEAD:{relative_path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AvitoPilotError(f"cannot read committed blob for {relative_path}")
    return result.stdout.strip()


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise AvitoPilotError(f"{field} must be a non-empty timestamp")
    text = value.strip()
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise AvitoPilotError(f"{field} must be ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise AvitoPilotError(f"{field} must include an explicit offset or Z")
    return parsed


def validate_pre_pilot_bindings(repo_root: Path, intent: dict[str, Any], now: datetime) -> None:
    expected_ref = (
        "research/SOURCE_REGISTRY.md@"
        f"{intent.get('source_registry_blob_sha')}#Tier1:Avito"
    )
    if intent.get("source_registry_entry_ref") != expected_ref:
        raise AvitoPilotError("source_registry_entry_ref does not match the pinned source")

    value = intent.get("value")
    if not isinstance(value, dict):
        raise AvitoPilotError("value packet must be an object")
    baseline_ref = value.get("baseline_ref")
    baseline_blob = value.get("baseline_blob_sha")
    if not isinstance(baseline_ref, str) or not baseline_ref:
        raise AvitoPilotError("value.baseline_ref is required")
    if not isinstance(baseline_blob, str) or not baseline_blob:
        raise AvitoPilotError("value.baseline_blob_sha is required")
    if _git_blob_sha(repo_root, baseline_ref) != baseline_blob:
        raise AvitoPilotError("value baseline drifted from pinned evidence")
    if value.get("required_full_user_source_sweep_count") != 0:
        raise AvitoPilotError("zero-touch pilot must not require a full user source sweep")
    if value.get("measured_user_active_minutes") is not None:
        raise AvitoPilotError("unmeasured user active minutes must remain null")

    expected_total = value.get("expected_root_total")
    expected_category_count = value.get("expected_category_count")
    if (
        not isinstance(expected_total, int)
        or isinstance(expected_total, bool)
        or expected_total <= 0
    ):
        raise AvitoPilotError("value.expected_root_total must be a positive integer")
    if expected_category_count != 19:
        raise AvitoPilotError("value.expected_category_count must equal the observed boundary 19")

    categories = intent.get("categories")
    if not isinstance(categories, list) or len(categories) != expected_category_count:
        raise AvitoPilotError("categories must contain exactly 19 observed routes")
    urls: set[str] = set()
    count_sum = 0
    for category in categories:
        if not isinstance(category, dict):
            raise AvitoPilotError("categories[] must be an object")
        url = category.get("url")
        count = category.get("count")
        name = category.get("name")
        if not isinstance(name, str) or not name.strip():
            raise AvitoPilotError("categories[].name is required")
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            raise AvitoPilotError("categories[].count must be a positive integer")
        if not isinstance(url, str) or not url:
            raise AvitoPilotError("categories[].url is required")
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname != "career.avito.com":
            raise AvitoPilotError("category URL must use the official HTTPS host")
        if _CATEGORY_PATH_RE.fullmatch(parsed.path) is None:
            raise AvitoPilotError("category URL path is not an observed category route")
        if url in urls:
            raise AvitoPilotError("category URLs must be unique")
        urls.add(url)
        count_sum += count
    if count_sum != expected_total:
        raise AvitoPilotError("sum of declared category counts must equal expected root total")

    smoke = intent.get("route_smoke")
    if not isinstance(smoke, dict):
        raise AvitoPilotError("route_smoke must be an object")
    checked_at = _parse_timestamp(smoke.get("checked_at"), "route_smoke.checked_at")
    now_utc = now.astimezone(UTC)
    if checked_at > now_utc + timedelta(minutes=5):
        raise AvitoPilotError("route smoke timestamp is unexpectedly in the future")
    if now_utc - checked_at > _ROUTE_TTL:
        raise AvitoPilotError("route smoke is stale; refresh before live pilot")


def _write_json_exclusive(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _sha256_json(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _challenge_detected(body: bytes) -> bool:
    lowered = body.lower()
    return any(marker in lowered for marker in _STRONG_CHALLENGE_MARKERS)


def _fetch(url: str, network: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    parsed = urlsplit(url)
    connection = http.client.HTTPSConnection(
        parsed.hostname,
        port=parsed.port,
        timeout=network["timeout_seconds"],
    )
    target = parsed.path or "/"
    if parsed.query:
        target += f"?{parsed.query}"
    try:
        connection.request(
            "GET",
            target,
            headers={
                "Accept": "text/html",
                "User-Agent": "JobSync-Avito-Bounded-Pilot/0.1",
            },
        )
        response = connection.getresponse()
        body = response.read(network["max_response_bytes"] + 1)
        content_type = response.getheader("Content-Type") or ""
        location = response.getheader("Location")
        redirect_url = urljoin(url, location) if location else None
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            decoded = body.decode(charset, errors="strict")
        except (LookupError, UnicodeDecodeError):
            decoded = None
        observation: dict[str, Any] = {
            "method": "GET",
            "url": url,
            "status_code": response.status,
            "content_type": content_type,
            "response_bytes": len(body),
            "response_sha256": hashlib.sha256(body).hexdigest(),
            "parser_integrity": decoded is not None,
            "challenge_detected": _challenge_detected(body),
        }
        if redirect_url is not None:
            observation["redirect_url"] = redirect_url
        return observation, decoded
    finally:
        connection.close()


def _terminal_base(
    run_id: str,
    pilot_id: str,
    terminal_state: str,
    ended_at: str,
    request_count: int,
    traversal_steps: int,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "run_id": run_id,
        "pilot_id": pilot_id,
        "terminal_state": terminal_state,
        "ended_at": ended_at,
        "request_count": request_count,
        "traversal_steps": traversal_steps,
        "external_write_count": 0,
        "pipeline_write_count": 0,
        "application_log_write_count": 0,
        "source_sweep_log_write_count": 0,
        "employer_site_write_count": 0,
    }


def _stop_safe(
    start: dict[str, Any],
    intent: dict[str, Any],
    terminal_path: Path,
    run_id: str,
    request_count: int,
    traversal_steps: int,
    error: str,
) -> None:
    receipt = _terminal_base(
        run_id,
        intent["pilot_id"],
        "STOPPED_SAFE",
        datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        request_count,
        traversal_steps,
    )
    receipt["error"] = error
    validate_terminal_receipt(start, receipt, intent)
    _write_json_exclusive(terminal_path, receipt)
    raise AvitoPilotError(error)


def execute_pilot(repo_root: Path, intent_path: Path, runtime_root: Path) -> dict[str, Any]:
    intent = load_json(intent_path)
    registry_text = (repo_root / "research/SOURCE_REGISTRY.md").read_text(encoding="utf-8")
    source_names = {target.source_name for target in derive_corporate_targets(registry_text)}
    registry_blob = _git_blob_sha(repo_root, "research/SOURCE_REGISTRY.md")
    gate_state = assess_pilot_intent(intent, source_names, registry_blob)
    if gate_state != PASS_SAFETY_CONTRACT:
        raise AvitoPilotError(f"pilot intent is not authorized: {gate_state}")

    started = datetime.now(UTC)
    validate_pre_pilot_bindings(repo_root, intent, started)
    run_id = f"AVITO-{started.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    run_dir = runtime_root / run_id
    start_path = run_dir / "run_start.json"
    terminal_path = run_dir / "terminal_receipt.json"
    packet_path = run_dir / "candidate_packet.json"
    start = {
        "schema_version": 1,
        "run_id": run_id,
        "pilot_id": intent["pilot_id"],
        "source_name": intent["source_name"],
        "started_at": started.isoformat().replace("+00:00", "Z"),
        "gate_state": gate_state,
        "external_write_count": 0,
    }
    validate_run_start(start, intent)
    _write_json_exclusive(start_path, start)

    request_count = 0
    traversal_steps = 0
    try:
        network = intent["network"]
        root_url = intent["route_smoke"]["url"]
        request_count += 1
        root_observation, root_html = _fetch(root_url, network)
        root_classification = classify_http_observation(intent, root_observation)
        if root_classification != "ALLOW_READ" or root_html is None:
            _stop_safe(
                start,
                intent,
                terminal_path,
                run_id,
                request_count,
                traversal_steps,
                f"root stopped safely: {root_classification}",
            )
        traversal_steps += 1
        root_total, observed_category_urls = parse_root(root_html, root_url)
        expected_total = intent["value"]["expected_root_total"]
        declared_categories = intent["categories"]
        declared_urls = {item["url"] for item in declared_categories}
        if root_total != expected_total:
            _stop_safe(
                start,
                intent,
                terminal_path,
                run_id,
                request_count,
                traversal_steps,
                f"root total drifted: expected={expected_total} observed={root_total}",
            )
        missing_routes = sorted(declared_urls - observed_category_urls)
        if missing_routes:
            _stop_safe(
                start,
                intent,
                terminal_path,
                run_id,
                request_count,
                traversal_steps,
                f"declared category routes missing from root: {missing_routes}",
            )

        category_summaries: list[dict[str, Any]] = []
        all_vacancies: list[dict[str, str]] = []
        all_urls: set[str] = set()
        for category in declared_categories:
            category_url = category["url"]
            category_slug_match = _CATEGORY_PATH_RE.fullmatch(urlsplit(category_url).path)
            if category_slug_match is None:
                raise AvitoPilotError("category URL lost parser integrity")
            slug = category_slug_match.group(1)
            request_count += 1
            observation, html = _fetch(category_url, network)
            classification = classify_http_observation(intent, observation)
            if classification != "ALLOW_READ" or html is None:
                _stop_safe(
                    start,
                    intent,
                    terminal_path,
                    run_id,
                    request_count,
                    traversal_steps,
                    f"category {slug} stopped safely: {classification}",
                )
            traversal_steps += 1
            vacancies = parse_category_vacancies(html, category_url, slug)
            if len(vacancies) != category["count"]:
                _stop_safe(
                    start,
                    intent,
                    terminal_path,
                    run_id,
                    request_count,
                    traversal_steps,
                    (
                        f"category count mismatch {slug}: "
                        f"expected={category['count']} observed={len(vacancies)}"
                    ),
                )
            category_summaries.append(
                {
                    "name": category["name"],
                    "url": category_url,
                    "expected_count": category["count"],
                    "observed_count": len(vacancies),
                    "response_sha256": observation["response_sha256"],
                }
            )
            for vacancy in vacancies:
                if vacancy["url"] in all_urls:
                    _stop_safe(
                        start,
                        intent,
                        terminal_path,
                        run_id,
                        request_count,
                        traversal_steps,
                        f"cross-category duplicate exact URL: {vacancy['url']}",
                    )
                all_urls.add(vacancy["url"])
                all_vacancies.append(
                    {
                        "category": category["name"],
                        **vacancy,
                    }
                )

        if len(all_vacancies) != root_total:
            _stop_safe(
                start,
                intent,
                terminal_path,
                run_id,
                request_count,
                traversal_steps,
                f"union count mismatch: root={root_total} union={len(all_vacancies)}",
            )

        packet = {
            "schema_version": 1,
            "pilot_id": intent["pilot_id"],
            "run_id": run_id,
            "source_name": "Avito",
            "source_url": root_url,
            "preselection_basis": (
                "no semantic prefilter; all exact vacancies retained for downstream "
                "responsibility review"
            ),
            "root_total": root_total,
            "category_count": len(category_summaries),
            "vacancy_count": len(all_vacancies),
            "categories": category_summaries,
            "vacancies": all_vacancies,
        }
        _write_json_exclusive(packet_path, packet)
        packet_sha = _sha256_json(packet_path)
        ended = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        receipt = _terminal_base(
            run_id,
            intent["pilot_id"],
            "COMPLETED_BOUNDED",
            ended,
            request_count,
            traversal_steps,
        )
        receipt.update(
            {
                "root_total": root_total,
                "category_count": len(category_summaries),
                "vacancy_count": len(all_vacancies),
                "candidate_packet_path": str(packet_path),
                "candidate_packet_sha256": packet_sha,
                "reconciliation_state": "PENDING_INDEPENDENT_RECONCILIATION",
            }
        )
        validate_terminal_receipt(start, receipt, intent)
        _write_json_exclusive(terminal_path, receipt)
        return {
            "state": "COMPLETED_BOUNDED",
            "gate_bp_state": "PILOT_RUN_COMPLETE_RECONCILIATION_PENDING",
            "run_id": run_id,
            "root_total": root_total,
            "category_count": len(category_summaries),
            "vacancy_count": len(all_vacancies),
            "candidate_packet_path": str(packet_path),
            "candidate_packet_sha256": packet_sha,
            "terminal_receipt_path": str(terminal_path),
            "terminal_receipt_sha256": _sha256_json(terminal_path),
            "external_write_count": 0,
        }
    except AvitoPilotError as exc:
        if not terminal_path.exists():
            ended = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            receipt = _terminal_base(
                run_id,
                intent["pilot_id"],
                "STOPPED_SAFE",
                ended,
                request_count,
                traversal_steps,
            )
            receipt["error"] = str(exc)
            validate_terminal_receipt(start, receipt, intent)
            _write_json_exclusive(terminal_path, receipt)
        raise
    except (OSError, http.client.HTTPException, PilotSafetyError) as exc:
        if terminal_path.exists():
            raise AvitoPilotError(str(exc)) from exc
        ended = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        receipt = _terminal_base(
            run_id,
            intent["pilot_id"],
            "FAILED_SAFE",
            ended,
            request_count,
            traversal_steps,
        )
        receipt["error"] = f"{type(exc).__name__}: {exc}"
        validate_terminal_receipt(start, receipt, intent)
        _write_json_exclusive(terminal_path, receipt)
        raise AvitoPilotError(f"pilot failed safely: {exc}") from exc


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--intent", required=True, type=Path)
    parser.add_argument("--runtime-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = execute_pilot(
            args.repo_root.resolve(),
            args.intent.resolve(),
            args.runtime_root.resolve(),
        )
    except AvitoPilotError as exc:
        print(json.dumps({"state": "FAILED_SAFE", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
