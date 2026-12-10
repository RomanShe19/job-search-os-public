from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable, Mapping, Sequence
from urllib.parse import urlsplit, urlunsplit

from .operator_models import OperationMode
from .operator_state import (
    OperatorStateError,
    default_runtime_root,
    operation_dir,
    read_active,
    read_candidate_batch_bytes,
    read_operation,
    validate_runtime_root,
)
from .qualification_models import (
    DuplicateState,
    PipelineHistoryRecord,
    QualificationCandidate,
)
from .runtime import is_allowed_hh_host

_MAX_CANDIDATE_BATCH_BYTES = 16 * 1024 * 1024
_MAX_PIPELINE_SNAPSHOT_BYTES = 10 * 1024 * 1024
_MAX_PIPELINE_ROWS = 10000
_MAX_PROFILE_BYTES = 2048
_MAX_POLICY_BYTES = 2 * 1024 * 1024
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_VACANCY_ID = re.compile(r"^[1-9][0-9]*$")
_HH_VACANCY_PATH = re.compile(r"^/vacancy/([1-9][0-9]*)/?$")
_FORBIDDEN_KEYS = frozenset(
    {
        "authorization",
        "auth_header",
        "auth_headers",
        "cookie",
        "cookies",
        "copy_as_curl",
        "curl",
        "dpapi",
        "password",
        "otp",
        "session",
        "session_token",
        "token",
        "raw_html",
        "authenticated_html",
    }
)
_PIPELINE_CSV_COLUMNS = {
    "company": "Компания",
    "vacancy": "Вакансия",
    "exact_url": "Ссылка на вакансию",
    "readiness": "Готовность",
    "stage": "Этап",
    "date_applied": "Дата отклика",
    "opportunity_id": "Opportunity ID",
    "batch_id": "ID пакета",
}


class QualificationInputError(ValueError):
    """Raised when MVP-B input is missing, malformed, stale, or unsafe."""


class QualificationIntegrityError(RuntimeError):
    """Raised when MVP-A provenance or history binding is inconsistent."""


@dataclass(frozen=True, slots=True)
class CandidateBatchSource:
    operation_id: str
    retrieval_run_id: str
    operational_contract_ref: str
    candidate_batch_ref: str | None
    candidate_batch_digest: str | None
    candidates: tuple[QualificationCandidate, ...]


@dataclass(frozen=True, slots=True)
class PipelineSnapshot:
    path: Path
    digest: str
    snapshot_at: datetime
    age_hours: float
    records: tuple[PipelineHistoryRecord, ...]


@dataclass(frozen=True, slots=True)
class TextContext:
    digest: str
    text: str


def load_latest_candidate_batch(
    operator_root: str | Path | None = None,
) -> CandidateBatchSource:
    root = validate_runtime_root(operator_root or default_runtime_root())
    active = read_active(root)
    if active is None:
        raise QualificationInputError("HH Operator has no active epoch.")
    epoch_id = active.get("epoch_id")
    if not isinstance(epoch_id, str):
        raise QualificationIntegrityError("Active HH epoch identity is malformed.")
    operations_root = root / "operations"
    if not operations_root.exists():
        raise QualificationInputError("HH Operator has no routine operations to qualify.")
    if operations_root.is_symlink() or not operations_root.is_dir():
        raise QualificationIntegrityError("HH operations root is unsafe.")

    routine_operations: list[tuple[datetime, str, dict[str, object]]] = []
    for child in sorted(operations_root.iterdir(), key=lambda item: item.name):
        if not child.is_dir() or child.is_symlink():
            raise QualificationIntegrityError("HH operation state contains an unsafe entry.")
        try:
            operation = read_operation(root, child.name)
        except OperatorStateError as exc:
            raise QualificationIntegrityError("HH operation state failed provenance validation.") from exc
        if (
            operation.get("mode") != OperationMode.ROUTINE.value
            or operation.get("epoch_id") != epoch_id
            or operation.get("state") != "COMPLETE"
        ):
            continue
        completed_at = _parse_timestamp(operation.get("completed_at"), "completed_at")
        routine_operations.append((completed_at, child.name, operation))
    if not routine_operations:
        raise QualificationInputError("Active HH epoch has no completed ROUTINE operation.")

    _completed_at, operation_id, operation = max(
        routine_operations,
        key=lambda item: (item[0], item[1]),
    )
    run_id = _require_safe_text(operation.get("retrieval_run_id"), "retrieval_run_id")
    contract_ref = _require_sha256(operation.get("operational_contract_ref"), "contract ref")
    batch_ref = operation.get("candidate_batch_ref")
    batch_digest = operation.get("output_digest")
    counts = operation.get("counts")
    if not isinstance(counts, Mapping):
        raise QualificationIntegrityError("HH operation counts are malformed.")
    ready_count = counts.get("ready")
    if isinstance(ready_count, bool) or not isinstance(ready_count, int) or ready_count < 0:
        raise QualificationIntegrityError("HH operation ready count is malformed.")

    if batch_ref is None and batch_digest is None:
        if ready_count != 0:
            raise QualificationIntegrityError("Non-zero HH delta is missing CandidateBatch metadata.")
        return CandidateBatchSource(
            operation_id=operation_id,
            retrieval_run_id=run_id,
            operational_contract_ref=contract_ref,
            candidate_batch_ref=None,
            candidate_batch_digest=None,
            candidates=(),
        )
    if not isinstance(batch_ref, str) or not isinstance(batch_digest, str):
        raise QualificationIntegrityError("HH CandidateBatch metadata is incomplete.")
    if batch_ref != f"operations/{operation_id}/candidate_batch.jsonl":
        raise QualificationIntegrityError("HH CandidateBatch reference is not canonical.")
    _require_sha256(batch_digest, "CandidateBatch digest")
    expected_path = operation_dir(root, operation_id) / "candidate_batch.jsonl"
    if expected_path.relative_to(root).as_posix() != batch_ref:
        raise QualificationIntegrityError("HH CandidateBatch path/ref binding failed.")
    raw = read_candidate_batch_bytes(root, operation_id)
    if len(raw) > _MAX_CANDIDATE_BATCH_BYTES:
        raise QualificationIntegrityError("HH CandidateBatch exceeds MVP-B safe size limit.")
    actual_digest = _sha256_ref(raw)
    if actual_digest != batch_digest:
        raise QualificationIntegrityError("HH CandidateBatch digest disagrees with operation manifest.")
    candidates = _parse_candidate_batch(
        raw,
        operation_id=operation_id,
        run_id=run_id,
        contract_ref=contract_ref,
    )
    if len(candidates) != ready_count:
        raise QualificationIntegrityError("HH CandidateBatch row count disagrees with operation count.")
    return CandidateBatchSource(
        operation_id=operation_id,
        retrieval_run_id=run_id,
        operational_contract_ref=contract_ref,
        candidate_batch_ref=batch_ref,
        candidate_batch_digest=batch_digest,
        candidates=candidates,
    )


def load_pipeline_snapshot(
    path: str | Path,
    *,
    now: datetime | None = None,
    max_age_hours: float = 24.0,
) -> PipelineSnapshot:
    if max_age_hours <= 0:
        raise QualificationInputError("Pipeline snapshot max age must be positive.")
    source = _existing_regular_file(path, "Pipeline snapshot")
    raw = source.read_bytes()
    if len(raw) > _MAX_PIPELINE_SNAPSHOT_BYTES:
        raise QualificationInputError("Pipeline snapshot exceeds safe size limit.")
    digest = _sha256_ref(raw)
    snapshot_at = datetime.fromtimestamp(source.stat().st_mtime, tz=UTC)
    current = (now or datetime.now(UTC)).astimezone(UTC)
    age_hours = max(0.0, (current - snapshot_at).total_seconds() / 3600.0)
    if age_hours > max_age_hours:
        raise QualificationInputError("Pipeline snapshot is older than the allowed freshness window.")
    suffix = source.suffix.casefold()
    if suffix == ".csv":
        records = _parse_pipeline_csv(raw)
    elif suffix in {".jsonl", ".ndjson"}:
        records = _parse_pipeline_jsonl(raw)
    else:
        raise QualificationInputError("Pipeline snapshot must be .csv or .jsonl.")
    return PipelineSnapshot(
        path=source,
        digest=digest,
        snapshot_at=snapshot_at,
        age_hours=age_hours,
        records=records,
    )


def load_profile_context(path: str | Path) -> TextContext:
    source = _existing_regular_file(path, "Profile context")
    raw = source.read_bytes()
    if not raw or len(raw) > _MAX_PROFILE_BYTES:
        raise QualificationInputError("Profile context is empty or exceeds safe size limit.")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise QualificationInputError("Profile context must be UTF-8 text.") from exc
    if not text.strip():
        raise QualificationInputError("Profile context is empty.")
    return TextContext(digest=_sha256_ref(raw), text=text)


def load_policy_context(repo_root: str | Path | None = None) -> TextContext:
    root = Path(repo_root) if repo_root is not None else _default_repo_root()
    project = _existing_regular_file(root / "PROJECT_CONTEXT.md", "PROJECT_CONTEXT")
    raw = project.read_bytes()
    if len(raw) > _MAX_POLICY_BYTES:
        raise QualificationIntegrityError("Canonical policy context exceeds safe size limit.")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise QualificationIntegrityError("Canonical policy context is not UTF-8.") from exc
    # Extract verbatim from the owner; never maintain a second Search Scope policy.
    sections = re.findall(r"^## 4\. Search Scope[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if len(sections) != 1 or not all(f"### 4.{n} " in sections[0] for n in range(1, 5)):
        raise QualificationIntegrityError("Canonical Search Scope structure changed; review required.")
    compact = sections[0].strip()
    # Title synonyms serve retrieval; semantic classification needs functional rules.
    compact = re.sub(
        r"Рабочие названия для поиска.*?(?=### 4\.2)", "", compact, flags=re.S
    )
    encoded = compact.encode("utf-8")
    if len(encoded) > 8192:
        raise QualificationIntegrityError("Compact Search Scope exceeds safe size limit.")
    return TextContext(digest=_sha256_ref(encoded), text=compact)


def apply_duplicate_history(
    candidates: Sequence[QualificationCandidate],
    records: Sequence[PipelineHistoryRecord],
) -> tuple[QualificationCandidate, ...]:
    exact_urls: set[str] = set()
    exact_hh_ids: set[str] = set()
    same_role: dict[tuple[str, str], list[PipelineHistoryRecord]] = {}
    for record in records:
        key = (_normalize_identity_text(record.company), _normalize_identity_text(record.vacancy))
        same_role.setdefault(key, []).append(record)
        if record.exact_url:
            canonical = canonicalize_url(record.exact_url)
            exact_urls.add(canonical)
            hh_id = _hh_vacancy_id_from_url(canonical)
            if hh_id is not None:
                exact_hh_ids.add(hh_id)

    output: list[QualificationCandidate] = []
    for candidate in candidates:
        canonical = canonicalize_url(candidate.exact_url)
        if candidate.vacancy_id in exact_hh_ids or canonical in exact_urls:
            output.append(
                _with_duplicate_state(
                    candidate,
                    DuplicateState.EXACT_HISTORY_DUPLICATE,
                    _history_context(
                        same_role.get(
                            (
                                _normalize_identity_text(candidate.company_name),
                                _normalize_identity_text(candidate.title),
                            ),
                            [],
                        )
                    ),
                )
            )
            continue
        matching_role = same_role.get(
            (
                _normalize_identity_text(candidate.company_name),
                _normalize_identity_text(candidate.title),
            ),
            [],
        )
        if matching_role:
            output.append(
                _with_duplicate_state(
                    candidate,
                    DuplicateState.SAME_ROLE_NEW_ID_HISTORY,
                    _history_context(matching_role),
                )
            )
        else:
            output.append(_with_duplicate_state(candidate, DuplicateState.CLEAR, ()))
    return tuple(output)


def newest_first(candidates: Iterable[QualificationCandidate]) -> tuple[QualificationCandidate, ...]:
    materialized = tuple(candidates)
    return tuple(
        sorted(
            materialized,
            key=lambda candidate: (_effective_freshness(candidate), int(candidate.vacancy_id)),
            reverse=True,
        )
    )


def canonicalize_url(value: str) -> str:
    text = _require_safe_text(value, "URL")
    try:
        parsed = urlsplit(text)
    except ValueError as exc:
        raise QualificationInputError("Pipeline/candidate URL is malformed.") from exc
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.netloc:
        raise QualificationInputError("Pipeline/candidate URL must be absolute HTTP(S).")
    host = parsed.hostname.casefold() if parsed.hostname else ""
    port = parsed.port
    netloc = host
    if port is not None and not (
        parsed.scheme.casefold() == "http" and port == 80
    ) and not (parsed.scheme.casefold() == "https" and port == 443):
        netloc = f"{host}:{port}"
    path = parsed.path.rstrip("/") or "/"
    return urlunsplit((parsed.scheme.casefold(), netloc, path, "", ""))


def _parse_candidate_batch(
    raw: bytes,
    *,
    operation_id: str,
    run_id: str,
    contract_ref: str,
) -> tuple[QualificationCandidate, ...]:
    candidates: list[QualificationCandidate] = []
    seen_ids: set[str] = set()
    try:
        lines = raw.decode("utf-8").split("\n")
    except UnicodeDecodeError as exc:
        raise QualificationIntegrityError("CandidateBatch is not UTF-8.") from exc
    for line in lines:
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise QualificationIntegrityError("CandidateBatch contains malformed JSONL.") from exc
        if not isinstance(item, dict):
            raise QualificationIntegrityError("CandidateBatch row must be a JSON object.")
        _reject_forbidden_keys(item)
        if item.get("operator_batch_schema_version") != 1:
            raise QualificationIntegrityError("Unsupported CandidateBatch schema version.")
        if item.get("operation_id") != operation_id or item.get("retrieval_run_id") != run_id:
            raise QualificationIntegrityError("CandidateBatch operation/run provenance mismatch.")
        if item.get("operational_contract_ref") != contract_ref:
            raise QualificationIntegrityError("CandidateBatch operational contract mismatch.")
        disposition = item.get("disposition")
        if disposition not in {"NEW", "CHANGED"}:
            raise QualificationIntegrityError("CandidateBatch contains non-delta disposition.")
        _require_sha256(item.get("current_fingerprint"), "current fingerprint")
        previous = item.get("previous_fingerprint")
        if previous is not None:
            _require_sha256(previous, "previous fingerprint")
        candidate = item.get("candidate")
        if not isinstance(candidate, dict):
            raise QualificationIntegrityError("CandidateBatch normalized candidate is malformed.")
        if candidate.get("full_jd") is not None or candidate.get("full_jd_source_kind") is not None:
            raise QualificationIntegrityError("MVP-B CandidateBatch must not contain full-JD evidence.")
        vacancy_id = _require_vacancy_id(candidate.get("vacancy_id"))
        if vacancy_id in seen_ids:
            raise QualificationIntegrityError("CandidateBatch contains duplicate vacancy IDs.")
        seen_ids.add(vacancy_id)
        exact_url = canonicalize_url(_require_safe_text(candidate.get("exact_url"), "exact_url"))
        parsed = urlsplit(exact_url)
        if not is_allowed_hh_host(parsed.hostname or ""):
            raise QualificationIntegrityError("CandidateBatch exact URL is outside accepted HH hosts.")
        match = _HH_VACANCY_PATH.fullmatch(parsed.path)
        if match is None or match.group(1) != vacancy_id:
            raise QualificationIntegrityError("CandidateBatch exact URL/vacancy identity mismatch.")
        candidates.append(
            QualificationCandidate(
                vacancy_id=vacancy_id,
                company_name=_require_safe_text(candidate.get("company_name"), "company_name"),
                title=_require_safe_text(candidate.get("title"), "title"),
                exact_url=exact_url,
                area=_require_safe_text(candidate.get("area"), "area"),
                work_format=_optional_text(candidate.get("work_format")),
                salary=_optional_text(candidate.get("salary")),
                published_at=_optional_timestamp(candidate.get("published_at"), "published_at"),
                updated_at=_optional_timestamp(candidate.get("updated_at"), "updated_at"),
                retrieved_at=_require_timestamp_text(candidate.get("retrieved_at"), "retrieved_at"),
                disposition=str(disposition),
                duplicate_state=DuplicateState.CLEAR,
            )
        )
    if not candidates:
        raise QualificationIntegrityError("Non-empty CandidateBatch metadata produced no rows.")
    return tuple(candidates)


def _parse_pipeline_csv(raw: bytes) -> tuple[PipelineHistoryRecord, ...]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise QualificationInputError("Pipeline CSV must be UTF-8.") from exc
    reader = csv.DictReader(io.StringIO(text))
    fieldnames = reader.fieldnames
    if fieldnames is None:
        raise QualificationInputError("Pipeline CSV has no header row.")
    missing = [column for column in _PIPELINE_CSV_COLUMNS.values() if column not in fieldnames]
    if missing:
        raise QualificationInputError("Pipeline CSV is missing required columns.")
    records: list[PipelineHistoryRecord] = []
    for index, row in enumerate(reader, start=2):
        if index > _MAX_PIPELINE_ROWS + 1:
            raise QualificationInputError("Pipeline snapshot exceeds maximum row count.")
        if not any((value or "").strip() for value in row.values()):
            continue
        records.append(
            PipelineHistoryRecord(
                company=_required_csv(row, _PIPELINE_CSV_COLUMNS["company"]),
                vacancy=_required_csv(row, _PIPELINE_CSV_COLUMNS["vacancy"]),
                exact_url=_optional_csv(row, _PIPELINE_CSV_COLUMNS["exact_url"]),
                readiness=_optional_csv(row, _PIPELINE_CSV_COLUMNS["readiness"]),
                stage=_optional_csv(row, _PIPELINE_CSV_COLUMNS["stage"]),
                date_applied=_optional_csv(row, _PIPELINE_CSV_COLUMNS["date_applied"]),
                opportunity_id=_optional_csv(row, _PIPELINE_CSV_COLUMNS["opportunity_id"]),
                batch_id=_optional_csv(row, _PIPELINE_CSV_COLUMNS["batch_id"]),
            )
        )
    return tuple(records)


def _parse_pipeline_jsonl(raw: bytes) -> tuple[PipelineHistoryRecord, ...]:
    try:
        lines = raw.decode("utf-8").split("\n")
    except UnicodeDecodeError as exc:
        raise QualificationInputError("Pipeline JSONL must be UTF-8.") from exc
    records: list[PipelineHistoryRecord] = []
    for index, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        if len(records) >= _MAX_PIPELINE_ROWS:
            raise QualificationInputError("Pipeline snapshot exceeds maximum row count.")
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise QualificationInputError("Pipeline JSONL contains malformed JSON.") from exc
        if not isinstance(row, dict):
            raise QualificationInputError("Pipeline JSONL row must be an object.")
        allowed = {
            "company",
            "vacancy",
            "exact_url",
            "readiness",
            "stage",
            "date_applied",
            "opportunity_id",
            "batch_id",
        }
        if set(row) - allowed:
            raise QualificationInputError("Pipeline JSONL contains unsupported fields.")
        records.append(
            PipelineHistoryRecord(
                company=_require_safe_text(row.get("company"), f"company row {index}"),
                vacancy=_require_safe_text(row.get("vacancy"), f"vacancy row {index}"),
                exact_url=_optional_text(row.get("exact_url")),
                readiness=_optional_text(row.get("readiness")),
                stage=_optional_text(row.get("stage")),
                date_applied=_optional_text(row.get("date_applied")),
                opportunity_id=_optional_text(row.get("opportunity_id")),
                batch_id=_optional_text(row.get("batch_id")),
            )
        )
    return tuple(records)


def _with_duplicate_state(
    candidate: QualificationCandidate,
    state: DuplicateState,
    context: tuple[str, ...],
) -> QualificationCandidate:
    return QualificationCandidate(
        vacancy_id=candidate.vacancy_id,
        company_name=candidate.company_name,
        title=candidate.title,
        exact_url=candidate.exact_url,
        area=candidate.area,
        work_format=candidate.work_format,
        salary=candidate.salary,
        published_at=candidate.published_at,
        updated_at=candidate.updated_at,
        retrieved_at=candidate.retrieved_at,
        disposition=candidate.disposition,
        duplicate_state=state,
        duplicate_context=context,
        card_excerpt=candidate.card_excerpt,
    )


def _history_context(records: Sequence[PipelineHistoryRecord]) -> tuple[str, ...]:
    values: list[str] = []
    for record in records:
        if record.opportunity_id:
            values.append(f"opportunity:{record.opportunity_id}")
        elif record.batch_id:
            values.append(f"batch:{record.batch_id}")
        else:
            values.append("pipeline-history")
    return tuple(sorted(set(values)))


def _effective_freshness(candidate: QualificationCandidate) -> datetime:
    source_times: list[datetime] = []
    for value, label in (
        (candidate.updated_at, "updated_at"),
        (candidate.published_at, "published_at"),
    ):
        if value is not None:
            source_times.append(_parse_timestamp(value, label))
    if source_times:
        return max(source_times)
    return _parse_timestamp(candidate.retrieved_at, "retrieved_at")


def _hh_vacancy_id_from_url(canonical_url: str) -> str | None:
    parsed = urlsplit(canonical_url)
    if not is_allowed_hh_host(parsed.hostname or ""):
        return None
    match = _HH_VACANCY_PATH.fullmatch(parsed.path)
    return None if match is None else match.group(1)


def _normalize_identity_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    tokens = re.findall(r"[\w]+", normalized, flags=re.UNICODE)
    return " ".join(tokens)


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _existing_regular_file(path: str | Path, label: str) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.exists() or not candidate.is_file() or candidate.is_symlink():
        raise QualificationInputError(f"{label} must be an existing regular non-symlink file.")
    return candidate.resolve(strict=True)


def _require_safe_text(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise QualificationInputError(f"{label} must be text.")
    text = value.strip()
    if not text or len(text) > 4096 or "\x00" in text:
        raise QualificationInputError(f"{label} is empty or unsafe.")
    return text


def _optional_text(value: object) -> str | None:
    if value is None or value == "":
        return None
    return _require_safe_text(value, "optional text")


def _require_safe_id(value: object, label: str) -> str:
    text = _require_safe_text(value, label)
    if len(text) > 128 or not text[0].isalnum() or not all(
        char.isalnum() or char in "._-" for char in text
    ):
        raise QualificationIntegrityError(f"{label} is not a safe identifier.")
    return text


def _require_vacancy_id(value: object) -> str:
    text = _require_safe_text(value, "vacancy_id")
    if _VACANCY_ID.fullmatch(text) is None:
        raise QualificationIntegrityError("vacancy_id is not canonical numeric identity.")
    return text


def _require_sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise QualificationIntegrityError(f"{label} must be a sha256 reference.")
    return value


def _optional_timestamp(value: object, label: str) -> str | None:
    if value is None or value == "":
        return None
    text = _require_safe_text(value, label)
    _parse_timestamp(text, label)
    return text


def _require_timestamp_text(value: object, label: str) -> str:
    text = _require_safe_text(value, label)
    _parse_timestamp(text, label)
    return text


def _parse_timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise QualificationIntegrityError(f"{label} must be an ISO timestamp.")
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise QualificationIntegrityError(f"{label} must be an ISO timestamp.") from exc
    if parsed.tzinfo is None:
        raise QualificationIntegrityError(f"{label} must include timezone.")
    return parsed.astimezone(UTC)


def _required_csv(row: Mapping[str, str | None], column: str) -> str:
    value = row.get(column)
    return _require_safe_text(value, column)


def _optional_csv(row: Mapping[str, str | None], column: str) -> str | None:
    value = row.get(column)
    return _optional_text(value)


def _reject_forbidden_keys(value: object) -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            normalized = str(key).casefold().replace("-", "_")
            if normalized in _FORBIDDEN_KEYS:
                raise QualificationIntegrityError("CandidateBatch contains forbidden sensitive field.")
            _reject_forbidden_keys(nested)
    elif isinstance(value, list):
        for nested in value:
            _reject_forbidden_keys(nested)


def _sha256_ref(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()
