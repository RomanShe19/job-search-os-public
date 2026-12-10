from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Mapping, Protocol, Sequence


class SessionState(str, Enum):
    READY = "SESSION_READY"
    EXPIRED = "SESSION_EXPIRED"
    INVALID = "SESSION_INVALID"
    CHALLENGED = "SESSION_CHALLENGED"
    UNKNOWN = "SESSION_UNKNOWN"


class FailureKind(str, Enum):
    SESSION_EXPIRED = "SESSION_EXPIRED"
    SESSION_INVALID = "SESSION_INVALID"
    SESSION_CHALLENGED = "SESSION_CHALLENGED"
    TRANSPORT_HTTP_FAILED = "TRANSPORT_HTTP_FAILED"
    TRANSPORT_BROWSER_FAILED = "TRANSPORT_BROWSER_FAILED"
    RATE_LIMITED = "RATE_LIMITED"
    CIRCUIT_OPEN = "CIRCUIT_OPEN"
    PAGE_PARTIAL = "PAGE_PARTIAL"
    PARSE_DRIFT = "PARSE_DRIFT"
    CONVERGENCE_FAILED = "CONVERGENCE_FAILED"


class PageCompletion(str, Enum):
    OK = "PAGE_OK"
    FAILED = "PAGE_FAILED"


class PartitionCompletion(str, Enum):
    COMPLETE = "PARTITION_COMPLETE"
    INCOMPLETE = "PARTITION_INCOMPLETE"


class QueryCompletion(str, Enum):
    COMPLETE = "QUERY_COMPLETE"
    INCOMPLETE = "QUERY_INCOMPLETE"


class PrecisionMatrixCompletion(str, Enum):
    COMPLETE = "PRECISION_MATRIX_COMPLETE"
    INCOMPLETE = "PRECISION_MATRIX_INCOMPLETE"


class ControlAuditCompletion(str, Enum):
    COMPLETE = "CONTROL_AUDIT_COMPLETE"
    INCOMPLETE = "CONTROL_AUDIT_INCOMPLETE"


class ScopeCompletion(str, Enum):
    COMPLETE = "HH_DECLARED_SCOPE_COMPLETE_WITHIN_CONVERGENCE_MODEL"
    INCOMPLETE = "HH_DECLARED_SCOPE_INCOMPLETE"


@dataclass(frozen=True, slots=True)
class RawVacancyCard:
    vacancy_id: str
    title: str
    company_name: str
    area: str
    exact_url: str
    retrieved_at: datetime
    source_query_ids: tuple[str, ...]
    transport: str
    company_id: str | None = None
    work_format: str | None = None
    salary: str | None = None
    published_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SearchRequest:
    query_id: str
    partition_id: str
    url: str
    page_index: int


@dataclass(frozen=True, slots=True)
class TransportResponse:
    request: SearchRequest
    status_code: int
    body: str
    final_url: str


@dataclass(frozen=True, slots=True)
class ParsedSearchPage:
    request: SearchRequest
    cards: tuple[RawVacancyCard, ...]
    completion: PageCompletion
    failure: FailureKind | None = None


@dataclass(frozen=True, slots=True)
class Observation:
    run_id: str
    retrieved_at: datetime
    card: RawVacancyCard
    query_id: str
    partition_id: str
    transport: str


@dataclass(frozen=True, slots=True)
class Checkpoint:
    run_id: str
    scope_revision: str
    query_id: str
    partition_id: str
    query_fingerprint: str
    last_completed_page: int | None
    seen_ids_ref: str | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class FullJDRecord:
    vacancy_id: str
    exact_url: str
    title: str
    company_name: str
    description: str
    retrieved_at: datetime
    is_live: bool


class SessionProvider(Protocol):
    def state(self) -> SessionState: ...


class SearchTransport(Protocol):
    def fetch(self, request: SearchRequest) -> TransportResponse: ...


class SearchPageParser(Protocol):
    def parse(self, response: TransportResponse) -> ParsedSearchPage: ...


class QueryRunResultView(Protocol):
    completion: QueryCompletion
    failure: FailureKind | None
    run_id: str
    query_id: str
    partition_id: str
    query_fingerprint: str
    resumed_from_page: int
    last_completed_page: int | None
    pages_fetched: tuple[int, ...]
    seen_id_count: int
    checkpoint: Checkpoint | None


class QueryRunner(Protocol):
    def run(
        self,
        *,
        run_id: str,
        scope_revision: str,
        query_id: str,
        partition_id: str,
        base_url: str,
        sorting: str,
        max_page: int,
    ) -> QueryRunResultView: ...


class ObservationStore(Protocol):
    def append(self, observation: Observation) -> None: ...

    def current(self, vacancy_id: str) -> RawVacancyCard | None: ...


class CheckpointStore(Protocol):
    def save(self, checkpoint: Checkpoint) -> None: ...

    def load(self, run_id: str, query_id: str, partition_id: str) -> Checkpoint | None: ...


class FullJDFetcher(Protocol):
    def fetch(self, vacancy_id: str, exact_url: str) -> FullJDRecord: ...


class NormalizedExporter(Protocol):
    def export(self, records: Sequence[FullJDRecord]) -> Sequence[Mapping[str, object]]: ...
