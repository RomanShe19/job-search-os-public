from __future__ import annotations

from resume_adaptation.runtime_paths import default_state_root

import hashlib
import json
import re
import threading
import time
from hh_retrieval.runtime_paths import extension_version
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from hh_retrieval.browser_extension_get_only import (
    _discover_m23_extension,
    _restart_dedicated_chrome_headless,
)
from hh_retrieval.browser_search_transport import _DEFAULT_PROFILE_PARTS, _find_chrome_executable
from hh_retrieval.phase15_browser_spike import BrowserSpikeInputError, BrowserSpikeTransportError
from hh_retrieval.phase15_extension_spike import (
    DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    DEFAULT_LOOPBACK_HOST,
    DEFAULT_LOOPBACK_PORT,
    _CONTRACT_HEADER,
    _CONTRACT_VALUE,
    _validate_timeout,
)

TARGET_RESUME_ID_SHA256 = "4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62"
TARGET_TITLE = "Delivery Manager"
HISTORICAL_E2E_EXCLUDED_SHA256 = (
    "c87b2ad980e520e36e9d4eca3b3aa67bb5c513428b25fecf707bd9f935253c34"
)
ISSUE119_CONTRACT = "hh-target-reconciliation-issue119-v1"
EXTENSION_VERSION = extension_version()
WAKE_PAGE = "issue119_wake.html"
SOURCE_FILES = ("manifest.json", "issue119_wake.html", "issue119_wake.js", "issue119_content.js")
MAX_BODY_BYTES = 64 * 1024
COMMAND_WAIT_SECONDS = 15.0
_ERROR = re.compile(r"^I119_[A-Z0-9_:.-]{1,120}$")
_RESUME = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_COURSE_ID = re.compile(r"^[0-9]{1,12}$")

SKILLS_BEFORE = (
    "Delivery Management",
    "внедрение IT-решений",
    "управление сроками, рисками и зависимостями",
    "сбор и анализ требований",
    "постановка задач команде разработки",
    "go-live",
    "Stakeholder Management",
    "клиентский onboarding",
    "Kanban",
    "Bitrix24",
    "Jira",
    "YouTrack",
    "REST API",
    "SQL",
    "системные интеграции",
    "Docker",
    "Python",
    "Telegram-боты",
    "RAG",
    "AI-ассистенты",
    "Mindbox",
    "iiko",
    "R-Keeper",
    "POS-системы",
    "платёжные шлюзы",
)
SKILLS_ADDED = ("принципы системных интеграций", "PostgreSQL", "aiogram", "Telethon")
SKILLS_AFTER = tuple(x for x in SKILLS_BEFORE if x != "системные интеграции") + SKILLS_ADDED

COURSES_REMOVE = (
    ("Корпоративные тренинги по работе с клиентами", "Мята Lounge", 2021),
    ("Корпоративные тренинги по продажам", "Электронный Город", 2015),
)
COURSES_RETAIN = (
    ("Zerocoder: курс вайб-кодингу и по промпт-инжинирингу", "Zerocoder.ru", 2026),
    ("Интенсив по разработке чат-ботов", "Zerocoder.ru", 2025),
    ("Эффективные межличностные коммуникации", "Сбербанк", 2013),
    ('MBA Region', 'Федеральная программа "Ты - предприниматель"', 2011),
)

PROTECTED_KEYS = (
    "title",
    "experience",
    "primaryEducation",
    "language",
    "accessType",
    "firstName",
    "lastName",
    "middleName",
    "email",
    "phone",
    "preferredContact",
    "hiddenFields",
    "forbidden",
    "setkaAccess",
    "professionalRole",
    "employment",
    "employmentForms",
    "workFormats",
    "workSchedule",
    "businessTripReadiness",
    "relocation",
    "area",
    "gender",
    "driverLicenseTypes",
    "hasVehicle",
    "personalSite",
    "portfolio",
    "portfolioUrls",
    "photo",
    "photoUrls",
    "salary",
    "travelTime",
    "educationLevel",
    "elementaryEducation",
    "attestationEducation",
    "certificate",
    "externalCertificates",
    "recommendation",
    "skills",
    "jobSearchStatus",
)

TARGET_STATE_BEFORE = "BEFORE"
TARGET_STATE_SKILLS_RECONCILED_COURSES_PENDING = "SKILLS_RECONCILED_COURSES_PENDING"
TARGET_STATE_ONE_COURSE_PENDING = "ONE_COURSE_PENDING"
TARGET_STATE_COMPLETE = "COMPLETE"


class HHReconciliationError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class MutationCommand:
    action: str
    url: str
    expected: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class MutationResult:
    request_id: int
    action: str
    state: str
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class _Active:
    request_id: int
    command: MutationCommand
    dispatched: bool


def _unwrap(value: object) -> object:
    if (
        isinstance(value, list)
        and len(value) == 1
        and isinstance(value[0], dict)
        and set(value[0]) == {"string"}
    ):
        return value[0]["string"]
    return value


def _skill_names(resume: dict[str, Any]) -> tuple[str, ...]:
    rows = resume.get("advancedKeySkills")
    if not isinstance(rows, list):
        raise HHReconciliationError("I119_SKILLS_MISSING")
    names = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise HHReconciliationError("I119_SKILLS_INVALID")
        names.append(row["name"])
    return tuple(names)


def _course_rows(resume: dict[str, Any]) -> list[dict[str, Any]]:
    rows = resume.get("additionalEducation")
    if not isinstance(rows, list):
        raise HHReconciliationError("I119_COURSES_MISSING")
    if not all(isinstance(row, dict) for row in rows):
        raise HHReconciliationError("I119_COURSES_INVALID")
    return rows


def _course_key(row: dict[str, Any]) -> tuple[object, object, object]:
    return (_unwrap(row.get("name")), _unwrap(row.get("organization")), _unwrap(row.get("year")))


def _stable_photo_urls(value: object) -> object:
    if not isinstance(value, list):
        return value
    normalized: list[object] = []
    for row in value:
        if not isinstance(row, dict):
            normalized.append(row)
            continue
        item: dict[str, object] = {}
        for key, raw in row.items():
            if key in {"avatar", "big", "large", "preview"} and isinstance(raw, str):
                parsed = urlparse(raw)
                item[key] = parsed._replace(query="", fragment="").geturl()
            else:
                item[key] = raw
        normalized.append(item)
    return normalized


def protected_projection(resume: dict[str, Any]) -> dict[str, Any]:
    output = {key: resume.get(key) for key in PROTECTED_KEYS}
    output["photoUrls"] = _stable_photo_urls(resume.get("photoUrls"))
    return output


def resume_applicant_skill_projection(resume: dict[str, Any]) -> tuple[tuple[object, object, object], ...]:
    rows = resume.get("resumeApplicantSkills")
    if not isinstance(rows, list):
        raise HHReconciliationError("I119_RESUME_APPLICANT_SKILLS_MISSING")
    projection: list[tuple[object, object, object]] = []
    for row in rows:
        if not isinstance(row, dict):
            raise HHReconciliationError("I119_RESUME_APPLICANT_SKILLS_INVALID")
        projection.append((row.get("id"), row.get("name"), row.get("category")))
    return tuple(sorted(projection, key=lambda item: (str(item[1]), str(item[0]), str(item[2]))))


def validate_authorized_derived_skill_delta(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    skills_mutated: bool,
) -> None:
    before_set = set(resume_applicant_skill_projection(before))
    after_set = set(resume_applicant_skill_projection(after))
    if not skills_mutated:
        if after_set != before_set:
            raise HHReconciliationError("I119_DERIVED_SKILL_DRIFT")
        return
    removed = before_set - after_set
    added = after_set - before_set
    if {item[1] for item in removed} != {"системные интеграции"}:
        raise HHReconciliationError("I119_DERIVED_SKILL_REMOVAL_DRIFT")
    if {item[1] for item in added} != {"PostgreSQL"}:
        raise HHReconciliationError("I119_DERIVED_SKILL_ADDITION_DRIFT")


def classify_reconciliation_state(resume: dict[str, Any]) -> str:
    if _unwrap(resume.get("title")) != TARGET_TITLE:
        raise HHReconciliationError("I119_TARGET_TITLE_MISMATCH")

    names = _skill_names(resume)
    if len(names) != len(set(names)):
        raise HHReconciliationError("I119_SKILL_DUPLICATE")
    if sorted(names) == sorted(SKILLS_BEFORE):
        skill_state = "BEFORE"
    elif sorted(names) == sorted(SKILLS_AFTER):
        skill_state = "AFTER"
    else:
        raise HHReconciliationError("I119_SKILL_STATE_UNEXPECTED")

    courses = _course_rows(resume)
    keys = [_course_key(row) for row in courses]
    if len(keys) != len(set(keys)):
        raise HHReconciliationError("I119_COURSE_DUPLICATE")
    allowed = set(COURSES_REMOVE + COURSES_RETAIN)
    if not set(keys).issubset(allowed):
        raise HHReconciliationError("I119_COURSE_UNEXPECTED")
    if not set(COURSES_RETAIN).issubset(set(keys)):
        raise HHReconciliationError("I119_MASTER_BACKED_COURSE_MISSING")

    pending = [course for course in COURSES_REMOVE if course in keys]
    for row in courses:
        if _course_key(row) in COURSES_REMOVE:
            item_id = row.get("id")
            if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id < 1:
                raise HHReconciliationError("I119_COURSE_ID_INVALID")

    if skill_state == "BEFORE":
        if len(pending) != len(COURSES_REMOVE):
            raise HHReconciliationError("I119_PARTIAL_ORDER_UNEXPECTED")
        return TARGET_STATE_BEFORE
    if len(pending) == 2:
        return TARGET_STATE_SKILLS_RECONCILED_COURSES_PENDING
    if len(pending) == 1:
        return TARGET_STATE_ONE_COURSE_PENDING
    if len(pending) == 0:
        return TARGET_STATE_COMPLETE
    raise HHReconciliationError("I119_RECONCILIATION_STATE_INVALID")


def validate_prewrite_resume(resume: dict[str, Any]) -> None:
    if classify_reconciliation_state(resume) != TARGET_STATE_BEFORE:
        raise HHReconciliationError("I119_PREWRITE_NOT_EXACT_BEFORE")


def validate_postwrite_resume(resume: dict[str, Any], *, protected_before: dict[str, Any]) -> None:
    if classify_reconciliation_state(resume) != TARGET_STATE_COMPLETE:
        raise HHReconciliationError("I119_POSTWRITE_RECONCILIATION_INCOMPLETE")
    if protected_projection(resume) != protected_before:
        raise HHReconciliationError("I119_PROTECTED_FIELD_DRIFT")


def build_mutation_plan(resume_id: str, resume: dict[str, Any]) -> tuple[MutationCommand, ...]:
    if not _RESUME.fullmatch(resume_id):
        raise HHReconciliationError("I119_RESUME_ID_INVALID")
    if hashlib.sha256(resume_id.encode("utf-8")).hexdigest() != TARGET_RESUME_ID_SHA256:
        raise HHReconciliationError("I119_TARGET_RESUME_MISMATCH")

    state = classify_reconciliation_state(resume)
    course_by_key = {_course_key(row): row for row in _course_rows(resume)}
    commands: list[MutationCommand] = []
    if state == TARGET_STATE_BEFORE:
        commands.append(
            MutationCommand(
                action="reconcile_skills",
                url=f"https://hh.ru/resume/edit/{resume_id}/keySkills",
            )
        )
    for name, organization, year in COURSES_REMOVE:
        key = (name, organization, year)
        row = course_by_key.get(key)
        if row is None:
            continue
        item_id = str(row["id"])
        if not _COURSE_ID.fullmatch(item_id):
            raise HHReconciliationError("I119_COURSE_ID_INVALID")
        commands.append(
            MutationCommand(
                action="detach_course_target",
                url=f"https://hh.ru/profile/edit/additionalEducation/{item_id}?resumeFrom={resume_id}",
                expected={"name": name, "organization": organization, "year": str(year)},
            )
        )
    return tuple(commands)


def _validate_command(command: MutationCommand) -> None:
    parsed = urlparse(command.url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "hh.ru"
        or parsed.port not in {None, 443}
        or parsed.fragment
    ):
        raise HHReconciliationError("I119_TARGET_OUTSIDE_BOUNDARY")
    if command.action == "reconcile_skills":
        parts = parsed.path.rstrip("/").split("/")
        if (
            parsed.query
            or len(parts) != 5
            or parts[1:3] != ["resume", "edit"]
            or parts[4] != "keySkills"
            or hashlib.sha256(parts[3].encode("utf-8")).hexdigest() != TARGET_RESUME_ID_SHA256
            or command.expected is not None
        ):
            raise HHReconciliationError("I119_SKILL_TARGET_INVALID")
        return
    if command.action == "detach_course_target":
        parts = parsed.path.rstrip("/").split("/")
        query = parse_qs(parsed.query, strict_parsing=True)
        if (
            len(parts) != 5
            or parts[1:4] != ["profile", "edit", "additionalEducation"]
            or not _COURSE_ID.fullmatch(parts[4])
            or set(query) != {"resumeFrom"}
            or len(query["resumeFrom"]) != 1
            or hashlib.sha256(query["resumeFrom"][0].encode("utf-8")).hexdigest()
            != TARGET_RESUME_ID_SHA256
            or not isinstance(command.expected, dict)
        ):
            raise HHReconciliationError("I119_COURSE_TARGET_INVALID")
        expected = (
            command.expected.get("name"),
            command.expected.get("organization"),
            int(command.expected.get("year", "0"))
            if command.expected.get("year", "").isdigit()
            else None,
        )
        if expected not in COURSES_REMOVE:
            raise HHReconciliationError("I119_COURSE_NOT_ALLOWLISTED")
        return
    raise HHReconciliationError("I119_ACTION_INVALID")


def validate_plan(commands: tuple[MutationCommand, ...]) -> None:
    if len(commands) > 3:
        raise HHReconciliationError("I119_PLAN_CARDINALITY_INVALID")
    seen_skill = False
    seen_courses: set[tuple[str, str, int]] = set()
    for index, command in enumerate(commands):
        _validate_command(command)
        if command.action == "reconcile_skills":
            if index != 0 or seen_skill:
                raise HHReconciliationError("I119_PLAN_ORDER_INVALID")
            seen_skill = True
            continue
        if command.action != "detach_course_target" or command.expected is None:
            raise HHReconciliationError("I119_PLAN_ACTION_INVALID")
        key = (
            command.expected["name"],
            command.expected["organization"],
            int(command.expected["year"]),
        )
        if key in seen_courses:
            raise HHReconciliationError("I119_PLAN_DUPLICATE_COURSE")
        seen_courses.add(key)
    if not seen_courses.issubset(set(COURSES_REMOVE)):
        raise HHReconciliationError("I119_PLAN_COURSE_SET_INVALID")


def _safe_error(value: object) -> str | None:
    return value if isinstance(value, str) and _ERROR.fullmatch(value) else None


class MutationCoordinator:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._next = 1
        self._active: _Active | None = None
        self._results: dict[int, MutationResult] = {}
        self._ready: tuple[str, str, str] | None = None

    def begin(self, command: MutationCommand) -> int:
        _validate_command(command)
        with self._condition:
            if self._active is not None:
                raise HHReconciliationError("I119_MUTATION_ALREADY_ACTIVE")
            request_id = self._next
            self._next += 1
            self._active = _Active(request_id, command, False)
            self._condition.notify_all()
            return request_id

    def command(self, wait_seconds: float = 0.0) -> dict[str, object]:
        deadline = time.monotonic() + wait_seconds
        with self._condition:
            while True:
                if self._active is not None and not self._active.dispatched:
                    active = self._active
                    self._active = _Active(active.request_id, active.command, True)
                    return {
                        "action": "mutate",
                        "request_id": active.request_id,
                        "mutation_action": active.command.action,
                        "url": active.command.url,
                        "expected": active.command.expected,
                    }
                if wait_seconds <= 0:
                    return {"action": "wait"}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"action": "wait"}
                self._condition.wait(timeout=remaining)

    def submit_ready(self, extension_id: object, version: object, contract: object) -> None:
        if not isinstance(extension_id, str) or not extension_id:
            raise HHReconciliationError("I119_EXTENSION_ID_INVALID")
        if version != EXTENSION_VERSION or contract != ISSUE119_CONTRACT:
            raise HHReconciliationError("I119_EXTENSION_CONTRACT_INVALID")
        with self._condition:
            self._ready = (extension_id, str(version), str(contract))
            self._condition.notify_all()

    def wait_ready(self, extension_id: str, timeout_seconds: float = 15.0) -> None:
        deadline = time.monotonic() + timeout_seconds
        with self._condition:
            while self._ready is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HHReconciliationError("I119_EXTENSION_READY_TIMEOUT")
                self._condition.wait(timeout=remaining)
            actual_id, version, contract = self._ready
        if actual_id != extension_id or version != EXTENSION_VERSION or contract != ISSUE119_CONTRACT:
            raise HHReconciliationError("I119_EXTENSION_IDENTITY_MISMATCH")

    def submit_result(
        self,
        request_id: object,
        state: object,
        action: object,
        error_code: object,
    ) -> None:
        if not isinstance(request_id, int) or request_id < 1 or state not in {"ISSUED", "FAILED"}:
            raise HHReconciliationError("I119_RESULT_INVALID")
        safe_error = _safe_error(error_code)
        with self._condition:
            active = self._active
            if active is None or active.request_id != request_id or not active.dispatched:
                raise HHReconciliationError("I119_RESULT_NOT_ACTIVE")
            if action != active.command.action:
                raise HHReconciliationError("I119_RESULT_ACTION_MISMATCH")
            if state == "FAILED" and safe_error is None:
                safe_error = "I119_EXTENSION_FAILED"
            if state == "ISSUED" and safe_error is not None:
                raise HHReconciliationError("I119_RESULT_ERROR_ON_SUCCESS")
            self._results[request_id] = MutationResult(
                request_id=request_id,
                action=active.command.action,
                state=str(state),
                error_code=safe_error,
            )
            self._active = None
            self._condition.notify_all()

    def wait_result(self, request_id: int, timeout_seconds: float) -> MutationResult:
        deadline = time.monotonic() + timeout_seconds
        with self._condition:
            while request_id not in self._results:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if self._active is not None and self._active.request_id == request_id:
                        self._active = None
                    raise HHReconciliationError("I119_MUTATION_RESULT_TIMEOUT")
                self._condition.wait(timeout=remaining)
            return self._results.pop(request_id)


def _handler_factory(coordinator: MutationCoordinator, port: int) -> type[BaseHTTPRequestHandler]:
    expected_host = f"127.0.0.1:{port}"

    class Handler(BaseHTTPRequestHandler):
        server_version = "JobSearchOSIssue119/1"
        sys_version = ""

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def _authorized(self) -> bool:
            return (
                self.headers.get("Host") == expected_host
                and self.headers.get(_CONTRACT_HEADER) == _CONTRACT_VALUE
            )

        def _json(self, status: int, payload: dict[str, object]) -> None:
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _payload(self) -> dict[str, object]:
            try:
                length = int(self.headers.get("Content-Length", "-1"))
            except ValueError as exc:
                raise HHReconciliationError("I119_LOOPBACK_LENGTH_INVALID") from exc
            if length < 0 or length > MAX_BODY_BYTES:
                raise HHReconciliationError("I119_LOOPBACK_BODY_INVALID")
            try:
                value: Any = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise HHReconciliationError("I119_LOOPBACK_JSON_INVALID") from exc
            if not isinstance(value, dict):
                raise HHReconciliationError("I119_LOOPBACK_JSON_INVALID")
            return value

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorized():
                self._json(403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            if parsed.path != "/issue119-command" or parsed.query:
                self._json(404, {"error": "not_found"})
                return
            self._json(200, coordinator.command(COMMAND_WAIT_SECONDS))

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                self._json(403, {"error": "forbidden"})
                return
            parsed = urlparse(self.path)
            if parsed.query:
                self._json(404, {"error": "not_found"})
                return
            try:
                payload = self._payload()
                if parsed.path == "/issue119-page-ready":
                    coordinator.submit_ready(
                        payload.get("extension_id"),
                        payload.get("version"),
                        payload.get("contract"),
                    )
                elif parsed.path == "/issue119-result":
                    coordinator.submit_result(
                        payload.get("request_id"),
                        payload.get("state"),
                        payload.get("mutation_action"),
                        payload.get("error_code"),
                    )
                else:
                    self._json(404, {"error": "not_found"})
                    return
            except HHReconciliationError:
                self._json(409, {"error": "rejected"})
                return
            self._json(200, {"action": "accepted"})

    return Handler


class BrowserNativeIssue119Writer:
    def __init__(
        self,
        *,
        host: str = DEFAULT_LOOPBACK_HOST,
        port: int = DEFAULT_LOOPBACK_PORT,
        timeout_seconds: float = DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    ) -> None:
        if host != DEFAULT_LOOPBACK_HOST:
            raise BrowserSpikeInputError("Issue119 loopback host must be 127.0.0.1.")
        self._timeout = _validate_timeout(timeout_seconds)
        self._coordinator = MutationCoordinator()
        try:
            self._server = ThreadingHTTPServer((host, port), _handler_factory(self._coordinator, port))
        except OSError as exc:
            raise BrowserSpikeTransportError("Issue119 loopback port is unavailable.") from exc
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="hh-issue119-loopback", daemon=True
        )
        self._started = False

    def __enter__(self) -> BrowserNativeIssue119Writer:
        self._thread.start()
        self._started = True
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        if self._started:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5.0)
            self._started = False

    @property
    def coordinator(self) -> MutationCoordinator:
        return self._coordinator

    def mutate(self, command: MutationCommand) -> MutationResult:
        if not self._started:
            raise HHReconciliationError("I119_CONTROLLER_NOT_RUNNING")
        request_id = self._coordinator.begin(command)
        result = self._coordinator.wait_result(request_id, self._timeout)
        if result.state != "ISSUED":
            raise HHReconciliationError(
                f"I119_MUTATION_FAILED:{command.action}:{result.error_code or 'I119_EXTENSION_FAILED'}"
            )
        return result


def _extension_root() -> Path:
    return (
        Path(__file__).resolve().parents[4]
        / "tools"
        / "hh_retrieval"
        / "browser_extension"
        / "phase15_native"
    )


def _source_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for name in SOURCE_FILES:
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise HHReconciliationError("I119_EXTENSION_SOURCE_MISSING")
        raw = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
    return digest.hexdigest()


def launch_dedicated_chrome_issue119(*, port: int = DEFAULT_LOOPBACK_PORT) -> str:
    local_root = default_state_root()
    chrome = _find_chrome_executable(str(local_root.parent))
    profile = local_root.joinpath(*_DEFAULT_PROFILE_PARTS[1:])
    profile.mkdir(parents=True, exist_ok=True)
    if profile.is_symlink():
        raise HHReconciliationError("I119_PROFILE_SYMLINK_REJECTED")
    profile_root = profile.resolve(strict=True)
    expected_root = _extension_root().resolve(strict=True)
    installed = _discover_m23_extension(profile_root, expected_source_root=expected_root)
    if _source_digest(installed.root) != _source_digest(expected_root):
        raise HHReconciliationError("I119_EXTENSION_SOURCE_NOT_CURRENT")
    wake_url = f"chrome-extension://{installed.extension_id}/{WAKE_PAGE}"
    try:
        _restart_dedicated_chrome_headless(chrome, profile_root, wake_url)
    except OSError as exc:
        raise HHReconciliationError("I119_CHROME_LAUNCH_FAILED") from exc
    return installed.extension_id


__all__ = [
    "BrowserNativeIssue119Writer",
    "COURSES_REMOVE",
    "COURSES_RETAIN",
    "HHReconciliationError",
    "HISTORICAL_E2E_EXCLUDED_SHA256",
    "MutationCommand",
    "MutationResult",
    "SKILLS_ADDED",
    "SKILLS_AFTER",
    "SKILLS_BEFORE",
    "TARGET_RESUME_ID_SHA256",
    "TARGET_STATE_BEFORE",
    "TARGET_STATE_COMPLETE",
    "TARGET_STATE_ONE_COURSE_PENDING",
    "TARGET_STATE_SKILLS_RECONCILED_COURSES_PENDING",
    "TARGET_TITLE",
    "build_mutation_plan",
    "classify_reconciliation_state",
    "launch_dedicated_chrome_issue119",
    "protected_projection",
    "resume_applicant_skill_projection",
    "validate_authorized_derived_skill_delta",
    "validate_plan",
    "validate_postwrite_resume",
    "validate_prewrite_resume",
]
