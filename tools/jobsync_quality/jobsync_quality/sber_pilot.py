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

_VACANCY_PATH_RE = re.compile(
    r"^/kak-v-sbere/vacancies(?:/[A-Za-z0-9_-]+){1,2}/?$"
)
_DECLARED_TOTAL_RE = re.compile(r"\b(\d{1,5})\s+ваканс(?:ия|ии|ий)\b", re.IGNORECASE)
_ROUTE_TTL = timedelta(hours=24)
_STRONG_CHALLENGE_MARKERS = (
    b"cf-chl-",
    b"challenge-platform",
    b"<title>access denied",
    b"<title>captcha",
    b"verify you are human",
)


class SberPilotError(RuntimeError):
    """Raised when the source-local Sber pilot cannot continue safely."""


def _normalized_text(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


class SberCatalogParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._link_parts: list[str] | None = None
        self._link_url: str | None = None
        self.vacancies: list[dict[str, str]] = []
        self.all_text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        href = dict(attrs).get("href")
        if not href:
            return
        absolute = urljoin(self.base_url, href)
        parsed = urlsplit(absolute)
        if parsed.scheme != "https" or parsed.hostname != "developers.sber.ru":
            return
        if not _VACANCY_PATH_RE.fullmatch(parsed.path):
            return
        canonical = f"https://developers.sber.ru{parsed.path.rstrip('/')}"
        self._link_parts = []
        self._link_url = canonical

    def handle_data(self, data: str) -> None:
        self.all_text_parts.append(data)
        if self._link_parts is not None:
            self._link_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or self._link_parts is None or self._link_url is None:
            return
        title = _normalized_text(self._link_parts)
        self.vacancies.append({"title": title, "url": self._link_url})
        self._link_parts = None
        self._link_url = None


def parse_catalog(html: str, base_url: str) -> list[dict[str, str]]:
    parser = SberCatalogParser(base_url)
    parser.feed(html)
    parser.close()
    by_url: dict[str, dict[str, str]] = {}
    for vacancy in parser.vacancies:
        current = by_url.get(vacancy["url"])
        if current is None or (not current["title"] and vacancy["title"]):
            by_url[vacancy["url"]] = vacancy
    return [by_url[url] for url in sorted(by_url)]


def parse_declared_total(html: str) -> int:
    parser = SberCatalogParser("https://developers.sber.ru/kak-v-sbere/vacancies")
    parser.feed(html)
    parser.close()
    text = " ".join(" ".join(parser.all_text_parts).split())
    totals = {int(match.group(1)) for match in _DECLARED_TOTAL_RE.finditer(text)}
    if len(totals) != 1:
        raise SberPilotError("source-declared vacancy total is missing or ambiguous")
    total = totals.pop()
    if total <= 0:
        raise SberPilotError("source-declared vacancy total must be positive")
    return total


def reconcile_catalog(vacancies: list[dict[str, str]], declared_total: int) -> None:
    if not vacancies:
        raise SberPilotError("no exact Sber vacancy links parsed")
    urls = [item["url"] for item in vacancies]
    if len(urls) != len(set(urls)):
        raise SberPilotError("Sber vacancy identity set contains duplicates")
    if declared_total != len(vacancies):
        raise SberPilotError(
            "independent catalog reconciliation failed: "
            f"declared={declared_total} exact_links={len(vacancies)}"
        )


def _git_blob_sha(repo_root: Path, relative_path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", f"HEAD:{relative_path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SberPilotError(f"cannot read committed blob for {relative_path}")
    return result.stdout.strip()


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise SberPilotError(f"{field} must be a non-empty timestamp")
    text = value.strip()
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise SberPilotError(f"{field} must be ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SberPilotError(f"{field} must include an explicit offset or Z")
    return parsed


def validate_pre_pilot_bindings(
    repo_root: Path,
    intent: dict[str, Any],
    now: datetime,
) -> None:
    expected_ref = (
        "research/SOURCE_REGISTRY.md@"
        f"{intent.get('source_registry_blob_sha')}#Tier1:Сбер"
    )
    if intent.get("source_registry_entry_ref") != expected_ref:
        raise SberPilotError("source_registry_entry_ref does not match pinned Sber")

    value = intent.get("value")
    if not isinstance(value, dict):
        raise SberPilotError("value packet must be an object")
    baseline_ref = value.get("baseline_ref")
    baseline_blob = value.get("baseline_blob_sha")
    if not isinstance(baseline_ref, str) or not baseline_ref:
        raise SberPilotError("value.baseline_ref is required")
    if not isinstance(baseline_blob, str) or len(baseline_blob) != 40:
        raise SberPilotError("value.baseline_blob_sha is invalid")
    if _git_blob_sha(repo_root, baseline_ref) != baseline_blob:
        raise SberPilotError("value baseline drifted from pinned evidence")
    if value.get("baseline_coverage_state") != "COMPLETE_WITH_LIMITATIONS":
        raise SberPilotError("historical coverage baseline state drifted")
    if value.get("baseline_source_specific_exact_count") is not None:
        raise SberPilotError("unknown historical Sber exact count must remain null")

    smoke = intent.get("route_smoke")
    if not isinstance(smoke, dict):
        raise SberPilotError("route_smoke must be an object")
    checked_at = _parse_timestamp(smoke.get("checked_at"), "route_smoke.checked_at")
    now_utc = now.astimezone(UTC)
    if checked_at > now_utc + timedelta(minutes=5):
        raise SberPilotError("route smoke timestamp is unexpectedly in the future")
    if now_utc - checked_at > _ROUTE_TTL:
        raise SberPilotError("route smoke is stale; refresh before live pilot")


def _write_json_exclusive(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _challenge_detected(body: bytes) -> bool:
    lowered = body.lower()
    return any(marker in lowered for marker in _STRONG_CHALLENGE_MARKERS)


def _fetch_catalog(intent: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    route_url = str(intent["route_smoke"]["url"])
    parsed = urlsplit(route_url)
    network = intent["network"]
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
                "User-Agent": "JobSearchOS-Sber-Bounded-Pilot/1.0",
            },
        )
        response = connection.getresponse()
        body = response.read(network["max_response_bytes"] + 1)
        content_type = response.getheader("Content-Type") or ""
        location = response.getheader("Location")
        redirect_url = urljoin(route_url, location) if location else None
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            decoded = body.decode(charset, errors="strict")
        except (LookupError, UnicodeDecodeError):
            decoded = None
        observation: dict[str, Any] = {
            "method": "GET",
            "url": route_url,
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


def execute_pilot(repo_root: Path, intent_path: Path, runtime_root: Path) -> dict[str, Any]:
    intent = load_json(intent_path)
    registry_path = repo_root / "research/SOURCE_REGISTRY.md"
    registry_text = registry_path.read_text(encoding="utf-8")
    source_names = {target.source_name for target in derive_corporate_targets(registry_text)}
    registry_blob = _git_blob_sha(repo_root, "research/SOURCE_REGISTRY.md")
    gate_state = assess_pilot_intent(intent, source_names, registry_blob)
    if gate_state != PASS_SAFETY_CONTRACT:
        raise SberPilotError(f"pilot intent is not authorized: {gate_state}")

    started = datetime.now(UTC)
    validate_pre_pilot_bindings(repo_root, intent, started)
    run_id = f"SBER-{started.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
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
    try:
        request_count = 1
        observation, decoded = _fetch_catalog(intent)
        classification = classify_http_observation(intent, observation)
        ended = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        if classification != "ALLOW_READ" or decoded is None:
            receipt = _terminal_base(
                run_id,
                intent["pilot_id"],
                "STOPPED_SAFE",
                ended,
                request_count,
                0,
            )
            receipt["http_classification"] = classification
            receipt["status_code"] = observation["status_code"]
            validate_terminal_receipt(start, receipt, intent)
            _write_json_exclusive(terminal_path, receipt)
            raise SberPilotError(f"pilot stopped safely: {classification}")

        vacancies = parse_catalog(decoded, intent["route_smoke"]["url"])
        declared_total = parse_declared_total(decoded)
        try:
            reconcile_catalog(vacancies, declared_total)
        except SberPilotError as exc:
            receipt = _terminal_base(
                run_id,
                intent["pilot_id"],
                "STOPPED_SAFE",
                ended,
                request_count,
                1,
            )
            receipt.update(
                {
                    "http_classification": "STOP_INTEGRITY",
                    "status_code": observation["status_code"],
                    "declared_total": declared_total,
                    "exact_vacancy_count": len(vacancies),
                    "error": str(exc),
                }
            )
            validate_terminal_receipt(start, receipt, intent)
            _write_json_exclusive(terminal_path, receipt)
            raise

        packet = {
            "schema_version": 1,
            "pilot_id": intent["pilot_id"],
            "run_id": run_id,
            "source_name": "Сбер",
            "source_url": intent["route_smoke"]["url"],
            "preselection_basis": (
                "full reconciled official catalog; downstream normalization decides scope and fit"
            ),
            "declared_total": declared_total,
            "vacancy_count": len(vacancies),
            "handoff_count": len(vacancies),
            "vacancies": vacancies,
            "candidate_handoff": vacancies,
        }
        _write_json_exclusive(packet_path, packet)
        packet_sha = _sha256(packet_path)

        receipt = _terminal_base(
            run_id,
            intent["pilot_id"],
            "COMPLETED_BOUNDED",
            ended,
            request_count,
            1,
        )
        receipt.update(
            {
                "http_classification": classification,
                "status_code": observation["status_code"],
                "response_bytes": observation["response_bytes"],
                "response_sha256": observation["response_sha256"],
                "declared_total": declared_total,
                "vacancy_count": len(vacancies),
                "handoff_count": len(vacancies),
                "candidate_packet_path": str(packet_path),
                "candidate_packet_sha256": packet_sha,
                "reconciliation_state": "PASS_DECLARED_TOTAL_EQUALS_EXACT_LINK_SET",
                "value_verdict": "PASS_MEASURABLE_COVERAGE_SIGNAL",
                "pilot_verdict": "PILOT_PASS_CANDIDATE_FOR_PRODUCTION",
            }
        )
        validate_terminal_receipt(start, receipt, intent)
        _write_json_exclusive(terminal_path, receipt)
        return {
            "state": "PILOT_PASS_CANDIDATE_FOR_PRODUCTION",
            "gate_bp_state": "PASS_BOUNDED_LIVE_PILOT",
            "run_id": run_id,
            "declared_total": declared_total,
            "vacancy_count": len(vacancies),
            "handoff_count": len(vacancies),
            "reconciliation_state": "PASS_DECLARED_TOTAL_EQUALS_EXACT_LINK_SET",
            "value_verdict": "PASS_MEASURABLE_COVERAGE_SIGNAL",
            "candidate_packet_path": str(packet_path),
            "candidate_packet_sha256": packet_sha,
            "terminal_receipt_path": str(terminal_path),
            "terminal_receipt_sha256": _sha256(terminal_path),
            "source_sweep_log_write_count": 0,
            "pipeline_write_count": 0,
            "application_log_write_count": 0,
            "employer_site_write_count": 0,
            "external_write_count": 0,
        }
    except (OSError, http.client.HTTPException, PilotSafetyError) as exc:
        if terminal_path.exists():
            raise SberPilotError(str(exc)) from exc
        ended = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        receipt = _terminal_base(
            run_id,
            intent["pilot_id"],
            "FAILED_SAFE",
            ended,
            request_count,
            0,
        )
        receipt["error"] = f"{type(exc).__name__}: {exc}"
        validate_terminal_receipt(start, receipt, intent)
        _write_json_exclusive(terminal_path, receipt)
        raise SberPilotError(f"pilot failed safely: {exc}") from exc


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
    except SberPilotError as exc:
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
