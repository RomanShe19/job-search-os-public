from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import subprocess
from contextlib import suppress
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit

from jobsync_quality.br_candidate import canonical_jcs_bytes, jcs_sha256
from jobsync_quality.yandex_pilot import parse_listing

SOURCE = "corp-yandex"
LINEAGE = "yandex-project-tech-manager-filter"
START_URL = (
    "https://yandex.ru/jobs/vacancies?"
    "profession=project-manager&profession=tech-manager"
)
ACCEPTED_RUN_ID = "YANDEX-20260919T164131Z-cd55ea11"
ACCEPTED_PACKET_SHA256 = (
    "a01bdade35ed9e31071d6d9da4f371c80f108f81020a5995913441fb37cba5ed"
)
ACCEPTED_RECEIPT_SHA256 = (
    "0e7adbc8072167f72c719699ad6e9cd39728498635ce751696c3b8f610d4ec27"
)
VACANCY_PATH_RE = re.compile(r"^/jobs/vacancies/[A-Za-zА-Яа-я0-9_-]+/?$")
HREF_RE = re.compile(r"href\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
CHALLENGE_MARKERS = (
    b"cf-chl-",
    b"challenge-platform",
    b"<title>access denied",
    b"<title>captcha",
    b"verify you are human",
)


class YandexPaginationProbeError(RuntimeError):
    """Raised when source-derived Yandex pagination cannot continue safely."""


class PaginationParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._anchor: dict[str, Any] | None = None
        self.anchors: list[dict[str, Any]] = []

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if tag != "a":
            return
        mapping = dict(attrs)
        href = mapping.get("href")
        if not href:
            return
        self._anchor = {
            "url": urljoin(self.base_url, href),
            "rel": (mapping.get("rel") or "").lower().split(),
            "aria_label": (mapping.get("aria-label") or "").strip().lower(),
            "parts": [],
        }

    def handle_data(self, data: str) -> None:
        if self._anchor is not None:
            self._anchor["parts"].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or self._anchor is None:
            return
        text = " ".join("".join(self._anchor["parts"]).split())
        self.anchors.append(
            {
                "url": self._anchor["url"],
                "rel": self._anchor["rel"],
                "aria_label": self._anchor["aria_label"],
                "text": text,
            }
        )
        self._anchor = None


def load_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise YandexPaginationProbeError(f"cannot read JSON: {path}") from exc
    if not isinstance(payload, dict):
        raise YandexPaginationProbeError(f"JSON object required: {path}")
    return payload


def git_blob_sha(repo_root: Path, relative_path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", f"HEAD:{relative_path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise YandexPaginationProbeError(
            f"cannot read committed blob for {relative_path}"
        )
    return result.stdout.strip()


def runtime_ref(repo_root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError as exc:
        raise YandexPaginationProbeError("runtime artifact is outside repository") from exc


def self_digest(payload: dict[str, Any]) -> str:
    preimage = {
        key: value for key, value in payload.items() if key != "payload_digest"
    }
    return jcs_sha256(preimage)


def validate_self_digest(payload: dict[str, Any], label: str) -> None:
    digest = payload.get("payload_digest")
    if not isinstance(digest, str) or len(digest) != 64:
        raise YandexPaginationProbeError(f"{label} payload digest missing")
    if self_digest(payload) != digest:
        raise YandexPaginationProbeError(f"{label} payload digest mismatch")


def materialize_exact(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = canonical_jcs_bytes(payload) + b"\n"
    if path.exists():
        if path.read_bytes() != encoded:
            raise YandexPaginationProbeError(f"existing artifact conflicts: {path}")
        return
    temporary = path.with_suffix(path.suffix + f".tmp-{os.getpid()}")
    try:
        with temporary.open("xb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)
    except FileExistsError as exc:
        if path.read_bytes() != encoded:
            raise YandexPaginationProbeError(
                f"concurrent artifact conflict: {path}"
            ) from exc
    finally:
        with suppress(FileNotFoundError):
            temporary.unlink()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_contract(repo_root: Path, contract: dict[str, Any]) -> None:
    expected = {
        "schema_version": 1,
        "contract_id": "yandex-pagination-probe-v1",
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "start_url": START_URL,
    }
    for field, wanted in expected.items():
        if contract.get(field) != wanted:
            raise YandexPaginationProbeError(f"Yandex contract {field} drifted")

    network = contract.get("network")
    pagination = contract.get("pagination")
    authority = contract.get("authority")
    if not isinstance(network, dict) or network.get("method") != "GET":
        raise YandexPaginationProbeError("Yandex probe must remain GET-only")
    if network.get("allowed_hosts") != ["yandex.ru"]:
        raise YandexPaginationProbeError("Yandex allowed host drifted")
    max_requests = network.get("max_requests")
    if not isinstance(max_requests, int) or not 1 <= max_requests <= 5:
        raise YandexPaginationProbeError("Yandex request bound is invalid")
    if network.get("max_retries") != 0 or network.get("max_redirects") != 0:
        raise YandexPaginationProbeError("Yandex retries/redirects must remain zero")
    if not isinstance(pagination, dict):
        raise YandexPaginationProbeError("Yandex pagination contract missing")
    if pagination.get("source_derived_href_only") is not True:
        raise YandexPaginationProbeError("Yandex pagination must be source-derived")
    if pagination.get("guess_query_parameters") is not False:
        raise YandexPaginationProbeError("Yandex pagination guessing is forbidden")
    if not isinstance(authority, dict):
        raise YandexPaginationProbeError("Yandex authority contract missing")
    for field in (
        "coverage_authority",
        "source_sweep_log_mutation_authority",
        "pipeline_mutation_authority",
        "application_log_mutation_authority",
        "employer_site_write_authority",
        "external_write_authority",
    ):
        if authority.get(field) is not False:
            raise YandexPaginationProbeError(
                f"Yandex probe unexpectedly enables {field}"
            )

    bindings = contract.get("repo_bindings")
    if not isinstance(bindings, list) or not bindings:
        raise YandexPaginationProbeError("Yandex repo bindings missing")
    seen: set[str] = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise YandexPaginationProbeError("invalid Yandex repo binding")
        ref = binding.get("ref")
        blob = binding.get("blob_sha")
        if not isinstance(ref, str) or not ref:
            raise YandexPaginationProbeError("Yandex binding ref missing")
        if not isinstance(blob, str) or len(blob) != 40:
            raise YandexPaginationProbeError("Yandex binding SHA invalid")
        if ref in seen:
            raise YandexPaginationProbeError(f"duplicate Yandex binding: {ref}")
        seen.add(ref)
        if git_blob_sha(repo_root, ref) != blob:
            raise YandexPaginationProbeError(f"Yandex repo binding drifted: {ref}")


def validate_accepted_pilot(repo_root: Path, contract: dict[str, Any]) -> None:
    run_root = (
        repo_root
        / "tools/jobsync_quality/.runtime/yandex_pilot"
        / ACCEPTED_RUN_ID
    )
    packet_path = run_root / "candidate_packet.json"
    receipt_path = run_root / "terminal_receipt.json"
    if not packet_path.is_file() or not receipt_path.is_file():
        raise YandexPaginationProbeError("accepted Yandex pilot evidence is missing")
    if sha256_file(packet_path) != ACCEPTED_PACKET_SHA256:
        raise YandexPaginationProbeError("accepted Yandex pilot packet drifted")
    if sha256_file(receipt_path) != ACCEPTED_RECEIPT_SHA256:
        raise YandexPaginationProbeError("accepted Yandex pilot receipt drifted")
    packet = load_json(packet_path)
    receipt = load_json(receipt_path)
    accepted = contract["accepted_pilot_evidence"]
    if packet.get("run_id") != ACCEPTED_RUN_ID:
        raise YandexPaginationProbeError("accepted Yandex packet run ID drifted")
    if receipt.get("run_id") != ACCEPTED_RUN_ID:
        raise YandexPaginationProbeError("accepted Yandex receipt run ID drifted")
    if packet.get("observed_page_unique_count") != accepted[
        "observed_page_unique_count"
    ]:
        raise YandexPaginationProbeError("accepted Yandex first-page count drifted")
    for field in (
        "pipeline_write_count",
        "application_log_write_count",
        "source_sweep_log_write_count",
        "employer_site_write_count",
        "external_write_count",
    ):
        if receipt.get(field) != 0:
            raise YandexPaginationProbeError(
                f"accepted Yandex pilot unexpectedly mutated {field}"
            )


def canonical_page_url(url: str, contract: dict[str, Any]) -> str | None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "yandex.ru":
        return None
    if parsed.path.rstrip("/") != contract["pagination"]["required_path"]:
        return None
    query = parse_qs(parsed.query, keep_blank_values=True)
    required = set(contract["pagination"]["required_professions"])
    if set(query.get("profession", [])) != required:
        return None
    normalized_pairs: list[tuple[str, str]] = []
    for key in sorted(query):
        for value in sorted(query[key]):
            normalized_pairs.append((key, value))
    normalized_query = urlencode(normalized_pairs)
    return urlunsplit(("https", "yandex.ru", parsed.path.rstrip("/"), normalized_query, ""))


def parse_pagination_anchors(html: str, base_url: str) -> list[dict[str, Any]]:
    parser = PaginationParser(base_url)
    parser.feed(html)
    parser.close()
    return parser.anchors


def discover_next_url(
    html: str,
    current_url: str,
    visited_urls: set[str],
    contract: dict[str, Any],
) -> str | None:
    anchors = parse_pagination_anchors(html, current_url)
    rel_next: set[str] = set()
    numbered: list[tuple[int, str]] = []
    for anchor in anchors:
        canonical = canonical_page_url(anchor["url"], contract)
        if canonical is None or canonical == current_url or canonical in visited_urls:
            continue
        if "next" in anchor["rel"]:
            rel_next.add(canonical)
            continue
        label = anchor["aria_label"]
        if "next" in label or "след" in label:
            rel_next.add(canonical)
            continue
        text = anchor["text"].strip()
        if text.isdigit():
            numbered.append((int(text), canonical))

    if len(rel_next) > 1:
        raise YandexPaginationProbeError("multiple source-derived rel=next URLs")
    if rel_next:
        return next(iter(rel_next))
    if not numbered:
        return None
    minimum = min(number for number, _url in numbered)
    candidates = {url for number, url in numbered if number == minimum}
    if len(candidates) != 1:
        raise YandexPaginationProbeError("ambiguous numeric pagination URLs")
    return next(iter(candidates))


def independent_vacancy_urls(html: str, base_url: str) -> set[str]:
    urls: set[str] = set()
    for href in HREF_RE.findall(html):
        absolute = urljoin(base_url, href)
        parsed = urlsplit(absolute)
        if parsed.scheme != "https" or parsed.hostname != "yandex.ru":
            continue
        if not VACANCY_PATH_RE.fullmatch(parsed.path):
            continue
        urls.add(f"https://yandex.ru{parsed.path.rstrip('/')}")
    return urls


def reconcile_page(html: str, page_url: str) -> list[dict[str, str]]:
    primary = parse_listing(html, page_url)
    primary_urls = {item["url"] for item in primary}
    independent = independent_vacancy_urls(html, page_url)
    if not primary_urls:
        raise YandexPaginationProbeError("Yandex page has no exact vacancy identities")
    if primary_urls != independent:
        raise YandexPaginationProbeError(
            "Yandex page exact identities disagree across independent parsers"
        )
    return primary


def challenge_detected(body: bytes) -> bool:
    lowered = body.lower()
    return any(marker in lowered for marker in CHALLENGE_MARKERS)


def fetch_page(url: str, contract: dict[str, Any]) -> tuple[dict[str, Any], str]:
    network = contract["network"]
    parsed = urlsplit(url)
    connection = http.client.HTTPSConnection(
        parsed.hostname,
        port=parsed.port,
        timeout=network["timeout_seconds"],
    )
    target = parsed.path
    if parsed.query:
        target += f"?{parsed.query}"
    try:
        connection.request(
            "GET",
            target,
            headers={
                "Accept": "text/html",
                "User-Agent": "JobSearchOS-Yandex-Pagination-Probe/1.0",
            },
        )
        response = connection.getresponse()
        body = response.read(network["max_response_bytes"] + 1)
        content_type = (
            response.getheader("Content-Type") or ""
        ).split(";", maxsplit=1)[0].strip()
        if response.status != 200:
            raise YandexPaginationProbeError(
                f"Yandex pagination GET returned HTTP {response.status}"
            )
        if response.getheader("Location") is not None:
            raise YandexPaginationProbeError("Yandex pagination GET redirected")
        if len(body) > network["max_response_bytes"]:
            raise YandexPaginationProbeError("Yandex response exceeded byte ceiling")
        if content_type not in network["allowed_content_types"]:
            raise YandexPaginationProbeError("Yandex content type is not allowed")
        if challenge_detected(body):
            raise YandexPaginationProbeError("Yandex access challenge detected")
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            html = body.decode(charset, errors="strict")
        except (LookupError, UnicodeDecodeError) as exc:
            raise YandexPaginationProbeError("Yandex response decoding failed") from exc
        observation = {
            "status_code": response.status,
            "response_bytes": len(body),
            "response_sha256": hashlib.sha256(body).hexdigest(),
            "content_type": content_type,
        }
        return observation, html
    finally:
        connection.close()


def probe_id(contract: dict[str, Any]) -> str:
    semantic_key = (
        f"{SOURCE}|{LINEAGE}|{contract['contract_id']}|{ACCEPTED_RUN_ID}"
    )
    return "yandex-pagination-v1-" + hashlib.sha256(
        semantic_key.encode()
    ).hexdigest()[:16]


def page_paths(run_root: Path, ordinal: int) -> dict[str, Path]:
    root = run_root / "pages" / f"page-{ordinal:02d}"
    return {
        "start": root / "start.json",
        "packet": root / "packet.json",
        "terminal": root / "terminal.json",
    }


def load_completed_page(
    run_root: Path,
    ordinal: int,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    paths = page_paths(run_root, ordinal)
    if not paths["terminal"].exists():
        return None
    if not paths["packet"].is_file():
        raise YandexPaginationProbeError("Yandex page terminal exists without packet")
    packet = load_json(paths["packet"])
    terminal = load_json(paths["terminal"])
    validate_self_digest(packet, "Yandex page packet")
    validate_self_digest(terminal, "Yandex page terminal")
    if terminal.get("status") != "PASS":
        raise YandexPaginationProbeError("stored Yandex page is not PASS")
    return packet, terminal


def run_page(
    repo_root: Path,
    run_root: Path,
    ordinal: int,
    page_url: str,
    visited_urls: set[str],
    contract: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    completed = load_completed_page(run_root, ordinal)
    if completed is not None:
        if completed[0].get("page_url") != page_url:
            raise YandexPaginationProbeError("stored Yandex page URL drifted")
        return completed

    paths = page_paths(run_root, ordinal)
    if paths["start"].exists():
        raise YandexPaginationProbeError("Yandex page has unresolved durable start")
    start = {
        "schema_version": 1,
        "status": "STARTED",
        "page_ordinal": ordinal,
        "page_url": page_url,
        "source_derived": ordinal > 1,
        "network_request_count": 0,
        "external_write_count": 0,
    }
    start["payload_digest"] = self_digest(start)
    materialize_exact(paths["start"], start)

    try:
        observation, html = fetch_page(page_url, contract)
        vacancies = reconcile_page(html, page_url)
        next_url = discover_next_url(
            html,
            page_url,
            visited_urls | {page_url},
            contract,
        )
    except (RuntimeError, OSError, http.client.HTTPException, ValueError) as exc:
        terminal = {
            "schema_version": 1,
            "status": "FAILED_SAFE",
            "page_ordinal": ordinal,
            "page_url": page_url,
            "network_request_count": 1,
            "error": f"{type(exc).__name__}: {exc}",
            "external_write_count": 0,
        }
        terminal["payload_digest"] = self_digest(terminal)
        materialize_exact(paths["terminal"], terminal)
        raise YandexPaginationProbeError(
            f"Yandex page {ordinal} failed safely: {exc}"
        ) from exc

    records = [
        {
            "record_id": "yandex-"
            + hashlib.sha256(item["url"].encode()).hexdigest()[:24],
            "exact_url": item["url"],
            "visible_title": item["title"],
        }
        for item in vacancies
    ]
    records.sort(key=lambda item: item["record_id"])
    packet: dict[str, Any] = {
        "schema_version": 1,
        "page_ordinal": ordinal,
        "page_url": page_url,
        "exact_identity_count": len(records),
        "records": records,
        "source_derived_next_url_or_NONE": next_url,
    }
    packet["payload_digest"] = self_digest(packet)
    materialize_exact(paths["packet"], packet)

    terminal: dict[str, Any] = {
        "schema_version": 1,
        "status": "PASS",
        "page_ordinal": ordinal,
        "page_url": page_url,
        "packet_ref": runtime_ref(repo_root, paths["packet"]),
        "packet_digest": packet["payload_digest"],
        "exact_identity_count": len(records),
        "source_derived_next_url_or_NONE": next_url,
        "network_request_count": 1,
        "status_code": observation["status_code"],
        "response_bytes": observation["response_bytes"],
        "response_sha256": observation["response_sha256"],
        "external_write_count": 0,
    }
    terminal["payload_digest"] = self_digest(terminal)
    materialize_exact(paths["terminal"], terminal)
    return packet, terminal


def execute_probe(
    repo_root: Path,
    contract_path: Path,
    runtime_root: Path,
) -> dict[str, Any]:
    contract = load_json(contract_path)
    validate_contract(repo_root, contract)
    validate_accepted_pilot(repo_root, contract)
    run_id = probe_id(contract)
    run_root = runtime_root / run_id
    final_path = run_root / "terminal_receipt.json"
    packet_path = run_root / "candidate_packet.json"
    if final_path.is_file():
        receipt = load_json(final_path)
        validate_self_digest(receipt, "Yandex pagination receipt")
        return {
            **receipt,
            "execution_result": "READBACK_NOOP",
            "terminal_receipt_path": str(final_path),
        }

    start_path = run_root / "run_start.json"
    start = {
        "schema_version": 1,
        "run_id": run_id,
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "start_url": START_URL,
        "max_requests": contract["network"]["max_requests"],
        "coverage_authority": False,
        "external_write_count": 0,
    }
    start["payload_digest"] = self_digest(start)
    materialize_exact(start_path, start)

    current_url = canonical_page_url(START_URL, contract)
    if current_url is None:
        raise YandexPaginationProbeError("Yandex start URL violates pagination contract")
    visited: set[str] = set()
    union: dict[str, dict[str, Any]] = {}
    page_receipts: list[dict[str, Any]] = []
    next_url: str | None = current_url
    max_requests = contract["network"]["max_requests"]

    for ordinal in range(1, max_requests + 1):
        if next_url is None:
            break
        if next_url in visited:
            raise YandexPaginationProbeError("Yandex pagination cycle detected")
        current_url = next_url
        packet, terminal = run_page(
            repo_root,
            run_root,
            ordinal,
            current_url,
            visited,
            contract,
        )
        visited.add(current_url)
        for record in packet["records"]:
            previous = union.get(record["exact_url"])
            if previous is None:
                union[record["exact_url"]] = record
            elif previous != record:
                raise YandexPaginationProbeError(
                    "Yandex exact vacancy content conflicts across pages"
                )
        page_receipts.append(terminal)
        next_url = packet["source_derived_next_url_or_NONE"]

    if not union:
        raise YandexPaginationProbeError("Yandex pagination probe observed no vacancies")
    if next_url is not None:
        pagination_state = "UNPROVEN_MAX_REQUEST_BOUND_REACHED"
        state = "PILOT_PARTIAL"
        reconciliation = "PENDING_ADDITIONAL_SOURCE_DERIVED_PAGES"
        value = "PENDING_FULL_TARGET_RECONCILIATION"
    elif len(page_receipts) < 2:
        pagination_state = "UNPROVEN_SINGLE_PAGE_TERMINAL"
        state = "PILOT_PARTIAL"
        reconciliation = "PENDING_EXHAUSTIVE_PAGINATION_PROOF"
        value = "PENDING_FULL_TARGET_RECONCILIATION"
    else:
        pagination_state = "PROVEN_SOURCE_DERIVED_TERMINAL"
        state = "PILOT_PASS_PAGINATION_RECONCILED"
        reconciliation = "PASS_SOURCE_DERIVED_TERMINAL_PAGINATION"
        value = "PASS_FULL_TARGET_RECONCILIATION_SIGNAL"

    records = [union[url] for url in sorted(union)]
    final_packet: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "start_url": START_URL,
        "page_count": len(page_receipts),
        "unique_exact_identity_count": len(records),
        "pagination_completeness": pagination_state,
        "records": records,
        "page_terminal_refs": [
            runtime_ref(repo_root, page_paths(run_root, index)["terminal"])
            for index in range(1, len(page_receipts) + 1)
        ],
    }
    final_packet["payload_digest"] = self_digest(final_packet)
    materialize_exact(packet_path, final_packet)

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "state": state,
        "gate_bp_state": "PASS_BOUNDED_PAGINATION_RECONCILIATION",
        "run_id": run_id,
        "source_id": SOURCE,
        "coverage_target_lineage_id": LINEAGE,
        "page_count": len(page_receipts),
        "unique_exact_identity_count": len(records),
        "pagination_completeness": pagination_state,
        "reconciliation_state": reconciliation,
        "value_verdict": value,
        "candidate_packet_ref": runtime_ref(repo_root, packet_path),
        "candidate_packet_digest": final_packet["payload_digest"],
        "coverage_authority": False,
        "source_sweep_log_write_count": 0,
        "pipeline_write_count": 0,
        "application_log_write_count": 0,
        "employer_site_write_count": 0,
        "external_write_count": 0,
    }
    receipt["payload_digest"] = self_digest(receipt)
    materialize_exact(final_path, receipt)
    return {
        **receipt,
        "execution_result": "RECORDED",
        "terminal_receipt_path": str(final_path),
        "readback_confirmed": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--contract", required=True, type=Path)
    parser.add_argument("--runtime-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = execute_probe(
            args.repo_root.resolve(),
            args.contract.resolve(),
            args.runtime_root.resolve(),
        )
    except (RuntimeError, OSError, KeyError, TypeError, ValueError) as exc:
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
