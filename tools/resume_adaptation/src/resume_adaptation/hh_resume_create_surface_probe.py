from __future__ import annotations

import hashlib
import json
import re
import time
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlparse

from hh_retrieval.browser_extension_get_only import launch_dedicated_chrome_get_only
from hh_retrieval.phase15_browser_spike import BrowserSpikeInputError, BrowserSpikeTransportError

from .editor_get_only_transport import BrowserNativeEditorGetOnlyFetcher

_CREATE_URL = (
    "https://hh.ru/applicant/resumes/new"
    "?hhtmFrom=resume_profile_front&hhtmFromLabel=create_resume_header"
)
_CREATE_PATH = "/applicant/resumes/new"
_ALLOWED_FINAL_QUERY = frozenset(
    {
        ("hhtmFrom", "resume_profile_front"),
        ("hhtmFromLabel", "create_resume_header"),
    }
)
_RELEVANT = re.compile(
    r"(resume|experience|skill|education|language|contact|position|title|about|save|create|profession|role|special)",
    flags=re.IGNORECASE,
)
_CHALLENGE_MARKERS = (
    "captcha_key",
    "captchasid",
    "подтвердите, что вы не робот",
    "проверка не пройдена",
)

_TRANSPORT_CODES = {
    "GET-only loopback port is unavailable.": "HH_CREATE_SURFACE_LOOPBACK_PORT_UNAVAILABLE",
    "M23 extension wake page did not report ready.": "HH_CREATE_SURFACE_WAKE_PAGE_NOT_READY",
    "M23 extension service worker did not report ready.": "HH_CREATE_SURFACE_WORKER_NOT_READY",
    "Browser-native GET-only extension did not poll the loopback controller.": "HH_CREATE_SURFACE_EXTENSION_DID_NOT_POLL",
    "Browser-native GET-only capture timed out after extension dispatch.": "HH_CREATE_SURFACE_CAPTURE_TIMEOUT_AFTER_DISPATCH",
    "Browser-native GET-only capture result timed out.": "HH_CREATE_SURFACE_CAPTURE_RESULT_TIMEOUT",
    "Dedicated Chrome profile Job Search OS extension source is not current.": "HH_CREATE_SURFACE_EXTENSION_SOURCE_NOT_CURRENT",
    "Dedicated Chrome profile Job Search OS extension is explicitly disabled.": "HH_CREATE_SURFACE_EXTENSION_DISABLED",
    "Dedicated Chrome profile Job Search OS extension version is not current.": "HH_CREATE_SURFACE_EXTENSION_VERSION_NOT_CURRENT",
    "Dedicated Chrome profile does not contain an enabled Job Search OS extension.": "HH_CREATE_SURFACE_EXTENSION_NOT_FOUND",
    "Dedicated Chrome profile contains multiple enabled Job Search OS extensions.": "HH_CREATE_SURFACE_EXTENSION_AMBIGUOUS",
    "Could not stop the previous dedicated Chromium background runtime.": "HH_CREATE_SURFACE_CHROME_STOP_FAILED",
    "Could not start dedicated background Chromium profile.": "HH_CREATE_SURFACE_CHROME_START_FAILED",
}
_RETRYABLE_TRANSPORT_CODES = frozenset({
    "HH_CREATE_SURFACE_LOOPBACK_PORT_UNAVAILABLE",
    "HH_CREATE_SURFACE_WAKE_PAGE_NOT_READY",
    "HH_CREATE_SURFACE_WORKER_NOT_READY",
    "HH_CREATE_SURFACE_EXTENSION_DID_NOT_POLL",
    "HH_CREATE_SURFACE_CAPTURE_TIMEOUT_AFTER_DISPATCH",
    "HH_CREATE_SURFACE_CAPTURE_RESULT_TIMEOUT",
})


def _transport_failure_code(exc: BrowserSpikeTransportError) -> str:
    message = str(exc)
    if message in _TRANSPORT_CODES:
        return _TRANSPORT_CODES[message]
    prefix = "Browser-native GET-only extension reported "
    if message.startswith(prefix) and message.endswith("."):
        token = message[len(prefix):-1]
        if re.fullmatch(r"[A-Z0-9_]+", token):
            return "HH_CREATE_SURFACE_EXTENSION_" + token
    return "HH_CREATE_SURFACE_TRANSPORT_UNCLASSIFIED"


class HHResumeCreateSurfaceProbeError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _CreateSurfaceParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[dict[str, str]] = []
        self.control_names: set[str] = set()
        self.data_qa_tokens: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name.casefold(): value for name, value in attrs}
        lower_tag = tag.casefold()

        if lower_tag == "form":
            action = _sanitize_action(values.get("action"))
            method = (values.get("method") or "GET").strip().upper()
            if action is not None and method in {"GET", "POST"}:
                self.forms.append({"method": method, "action": action})

        if lower_tag not in {"input", "select", "textarea", "button"}:
            return

        name = values.get("name")
        if isinstance(name, str) and name.strip():
            self.control_names.add(name.strip())

        data_qa = values.get("data-qa")
        if isinstance(data_qa, str):
            token = data_qa.strip()
            if token and _RELEVANT.search(token):
                self.data_qa_tokens.add(token)


def _sanitize_action(value: str | None) -> str | None:
    if value is None or not value.strip():
        return "SELF"
    try:
        target = urlparse(value)
    except ValueError:
        return None
    if target.scheme and target.scheme.casefold() not in {"http", "https"}:
        return None
    if target.hostname not in {None, "hh.ru", "www.hh.ru"}:
        return None
    path = target.path or "/"
    return path + (("?" + target.query) if target.query else "")


def _require_final_create_url(value: str) -> None:
    try:
        parsed = urlparse(value)
    except ValueError as exc:
        raise HHResumeCreateSurfaceProbeError("HH_CREATE_SURFACE_FINAL_URL_INVALID") from exc
    if (
        parsed.scheme.casefold() != "https"
        or (parsed.hostname or "").casefold() != "hh.ru"
        or parsed.path.rstrip("/") != _CREATE_PATH
        or parsed.fragment
    ):
        raise HHResumeCreateSurfaceProbeError("HH_CREATE_SURFACE_ROUTE_MISMATCH")
    if parsed.query:
        try:
            pairs = tuple(parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True))
        except ValueError as exc:
            raise HHResumeCreateSurfaceProbeError("HH_CREATE_SURFACE_QUERY_INVALID") from exc
        if len(pairs) != len(_ALLOWED_FINAL_QUERY) or frozenset(pairs) != _ALLOWED_FINAL_QUERY:
            raise HHResumeCreateSurfaceProbeError("HH_CREATE_SURFACE_QUERY_DRIFT")


def probe_resume_create_surface(html: str) -> dict[str, object]:
    if not isinstance(html, str) or not html:
        raise HHResumeCreateSurfaceProbeError("HH_CREATE_SURFACE_HTML_MISSING")
    lowered = html.casefold()
    if any(marker in lowered for marker in _CHALLENGE_MARKERS):
        raise HHResumeCreateSurfaceProbeError("HH_CREATE_SURFACE_CHALLENGE")

    parser = _CreateSurfaceParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception as exc:
        raise HHResumeCreateSurfaceProbeError("HH_CREATE_SURFACE_HTML_PARSE_FAILED") from exc

    forms = tuple(
        sorted(
            {
                (item["method"], item["action"])
                for item in parser.forms
            }
        )
    )
    control_names = tuple(sorted(parser.control_names))
    data_qa_tokens = tuple(sorted(parser.data_qa_tokens))
    evidence_count = len(forms) + len(control_names) + len(data_qa_tokens)

    return {
        "schema_version": 1,
        "state": "PASS" if evidence_count else "STOPPED_SAFE",
        "contract_ref": "hh-resume-create-surface-probe-v1",
        "transport": "USER_LOCAL_CHROMIUM_EXTENSION_GET_ONLY",
        "request_method": "GET",
        "route": _CREATE_PATH,
        "body_sha256": "sha256:" + hashlib.sha256(html.encode("utf-8")).hexdigest(),
        "form_count": len(forms),
        "forms": [
            {"method": method, "action": action}
            for method, action in forms
        ],
        "control_name_count": len(control_names),
        "control_names": list(control_names[:200]),
        "relevant_data_qa_count": len(data_qa_tokens),
        "relevant_data_qa_tokens": list(data_qa_tokens[:200]),
        "raw_html_persisted_count": 0,
        "hh_mutation_count": 0,
        "application_submission_count": 0,
    }


def run_live_probe(timeout_seconds: float = 45.0) -> dict[str, object]:
    capture = None
    for attempt in range(2):
        try:
            with BrowserNativeEditorGetOnlyFetcher(timeout_seconds=timeout_seconds) as fetcher:
                extension_id = launch_dedicated_chrome_get_only()
                fetcher.wait_extension_ready(extension_id=extension_id, timeout_seconds=15.0)
                fetcher.wait_extension_worker_ready(extension_id=extension_id, timeout_seconds=15.0)
                capture = fetcher.capture(_CREATE_URL)
            break
        except BrowserSpikeInputError as exc:
            raise HHResumeCreateSurfaceProbeError("HH_CREATE_SURFACE_INPUT_REJECTED") from exc
        except BrowserSpikeTransportError as exc:
            code = _transport_failure_code(exc)
            if attempt == 0 and code in _RETRYABLE_TRANSPORT_CODES:
                time.sleep(1.0)
                continue
            raise HHResumeCreateSurfaceProbeError(code) from exc

    if capture is None:
        raise HHResumeCreateSurfaceProbeError("HH_CREATE_SURFACE_CAPTURE_MISSING")

    if capture.status_code != 200:
        raise HHResumeCreateSurfaceProbeError(
            "HH_CREATE_SURFACE_HTTP_STATUS_" + str(capture.status_code)
        )
    _require_final_create_url(capture.final_url)
    return probe_resume_create_surface(capture.html)


def main() -> int:
    try:
        report = run_live_probe()
    except Exception as exc:
        code = (
            exc.code
            if isinstance(exc, HHResumeCreateSurfaceProbeError)
            else "HH_CREATE_SURFACE_UNEXPECTED"
        )
        report = {
            "schema_version": 1,
            "state": "STOPPED_SAFE",
            "contract_ref": "hh-resume-create-surface-probe-v1",
            "error": code,
            "hh_mutation_count": 0,
            "application_submission_count": 0,
        }
        print(json.dumps(report, ensure_ascii=True, sort_keys=True))
        return 2

    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    return 0 if report["state"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
