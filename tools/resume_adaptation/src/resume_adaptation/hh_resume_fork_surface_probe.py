from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
import re
from html.parser import HTMLParser
from urllib.parse import urlparse

from hh_retrieval.browser_extension_get_only import launch_dedicated_chrome_get_only

from .editor_get_only_transport import BrowserNativeEditorGetOnlyFetcher
from .hh_curl_inventory_probe import _discover_resume_ids

_INVENTORY_URL = "https://hh.ru/applicant/profile/me"
_ACTION_TOKENS = (
    "create",
    "new",
    "copy",
    "clone",
    "duplicate",
    "add",
    "создать",
    "дубли",
    "копир",
    "новое",
    "новый",
)


class HHResumeForkSurfaceProbeError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _AnchorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.anchors: list[dict[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() != "a":
            return
        values = dict(attrs)
        href = values.get("href")
        if isinstance(href, str):
            self._href = href
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() != "a" or self._href is None:
            return
        self.anchors.append(
            {
                "href": self._href,
                "text": " ".join(" ".join(self._text).split()),
            }
        )
        self._href = None
        self._text = []


def _sanitize_route(href: str, resume_ids: tuple[str, ...]) -> str | None:
    try:
        target = urlparse(href)
    except ValueError:
        return None
    if target.scheme and target.scheme not in {"https", "http"}:
        return None
    if target.hostname not in {None, "hh.ru", "www.hh.ru"}:
        return None
    path = target.path or "/"
    query = target.query
    value = path + (("?" + query) if query else "")
    for resume_id in resume_ids:
        value = value.replace(resume_id, "{resume_id}")
    return value


def _action_signal(text: str, route: str) -> bool:
    """Detect resume actions without treating tracking-query tokens as actions."""
    try:
        path = urlparse(route).path
    except ValueError:
        return False
    haystack = (text + " " + path).casefold()
    return any(token in haystack for token in _ACTION_TOKENS)


def probe_resume_fork_surface(html: str) -> dict[str, object]:
    if not isinstance(html, str) or not html:
        raise HHResumeForkSurfaceProbeError("HH_FORK_PROBE_HTML_MISSING")
    lowered = html.casefold()
    if any(
        marker in lowered
        for marker in (
            "captcha_key",
            "captchasid",
            "подтвердите, что вы не робот",
            "проверка не пройдена",
        )
    ):
        raise HHResumeForkSurfaceProbeError("HH_FORK_PROBE_CHALLENGE")

    resume_ids = _discover_resume_ids(html, expected_host="hh.ru")
    if not resume_ids:
        raise HHResumeForkSurfaceProbeError("HH_FORK_PROBE_INVENTORY_EMPTY")

    parser = _AnchorParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception as exc:
        raise HHResumeForkSurfaceProbeError("HH_FORK_PROBE_HTML_PARSE_FAILED") from exc

    candidates: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for anchor in parser.anchors:
        route = _sanitize_route(anchor["href"], resume_ids)
        if route is None or "resume" not in route.casefold():
            continue
        text = anchor["text"]
        text_hash = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
        key = (route, text_hash)
        if key in seen:
            continue
        seen.add(key)
        candidates.append(
            {
                "route_template": route,
                "action_signal": _action_signal(text, route),
                "anchor_text_sha256": text_hash,
                "anchor_text_length": len(text),
            }
        )

    action_candidates = [item for item in candidates if item["action_signal"] is True]
    return {
        "schema_version": 1,
        "state": "PASS" if action_candidates else "STOPPED_SAFE",
        "contract_ref": "hh-resume-fork-surface-probe-v1",
        "transport": "USER_LOCAL_CHROMIUM_EXTENSION_GET_ONLY",
        "inventory_resume_count": len(resume_ids),
        "resume_route_candidate_count": len(candidates),
        "action_candidate_count": len(action_candidates),
        "action_candidates": action_candidates,
        "raw_resume_id_persisted_count": 0,
        "raw_html_persisted_count": 0,
        "hh_mutation_count": 0,
        "application_submission_count": 0,
    }


class Buttons(HTMLParser):
    def __init__(self):
        super().__init__()
        self.nodes = []
        self.active = None
        self.card_ids = set()

    def handle_starttag(self, tag, attrs):
        qa = dict(attrs).get("data-qa", "") or ""
        match = re.fullmatch(r"resume-card-link-([A-Za-z0-9_-]{8,128})", qa)
        if match:
            self.card_ids.add(match.group(1))
        if tag in ("button", "a"):
            self.active = {"tag": tag, "qa": dict(attrs).get("data-qa"), "text": ""}

    def handle_data(self, text):
        if self.active is not None:
            self.active["text"] += text

    def handle_endtag(self, tag):
        if self.active is not None and tag == self.active["tag"]:
            text = " ".join(self.active["text"].split())
            qa = self.active["qa"] or ""
            if tag == "button" or any(t in text.lower() for t in ("копир", "дубли")):
                self.nodes.append({"tag": tag, "qa": qa, "text": text[:120]})
            self.active = None


def run_live_probe(timeout_seconds: float = 45.0) -> dict[str, object]:
    with BrowserNativeEditorGetOnlyFetcher(timeout_seconds=timeout_seconds) as fetcher:
        extension_id = launch_dedicated_chrome_get_only()
        fetcher.wait_extension_ready(extension_id=extension_id, timeout_seconds=15.0)
        fetcher.wait_extension_worker_ready(extension_id=extension_id, timeout_seconds=15.0)
        capture = fetcher.capture(_INVENTORY_URL)
        ids = _discover_resume_ids(capture.html, expected_host="hh.ru")
        matches = [
            value
            for value in ids
            if "sha256:" + hashlib.sha256(value.encode()).hexdigest()
            == "sha256:4c3083832683286dcadeba189ba73a096349de503220a6c828ea0e4408bc3c62"
        ]
        detail_controls = []
        if len(matches) == 1:
            detail = fetcher.capture("https://hh.ru/resume/" + matches[0])
            if detail.status_code == 200:
                parser = Buttons()
                parser.feed(detail.html)
                detail_controls = parser.nodes

    if capture.status_code != 200:
        raise HHResumeForkSurfaceProbeError("HH_FORK_PROBE_HTTP_STATUS_" + str(capture.status_code))
    if capture.final_url.rstrip("/") != _INVENTORY_URL.rstrip("/"):
        raise HHResumeForkSurfaceProbeError("HH_FORK_PROBE_ROUTE_MISMATCH")
    report = probe_resume_fork_surface(capture.html)
    parser = Buttons()
    parser.feed(capture.html)
    report["copy_controls"] = parser.nodes
    report["legacy_detail_controls"] = detail_controls
    report["resume_card_fingerprints"] = sorted(
        "sha256:" + hashlib.sha256(value.encode()).hexdigest() for value in parser.card_ids
    )
    baseline_path = os.environ.get("JSOS_ISSUE130_BASELINE")
    if baseline_path:
        baseline_file = Path(baseline_path)
        baseline = json.loads(
            next(
                line
                for line in baseline_file.read_text(encoding="utf-8-sig").splitlines()
                if line.startswith("{")
            )
        )
        prior = {
            token.removeprefix("resume-card-link-")
            for token in baseline["all_data_qa_tokens"]
            if re.fullmatch(r"resume-card-link-[A-Za-z0-9_-]{8,128}", token)
        }
        new = parser.card_ids - prior
        report["new_card_count"] = len(new)
        if len(new) == 1:
            value = next(iter(new))
            protected = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "$opaqueId=[Console]::In.ReadToEnd(); ConvertTo-SecureString -String $opaqueId -AsPlainText -Force | ConvertFrom-SecureString",
                ],
                input=value,
                capture_output=True,
                text=True,
                check=True,
            )
            (baseline_file.parent / "canonical-resume-id.dpapi").write_text(
                protected.stdout.strip(), encoding="ascii"
            )
            fingerprint = "sha256:" + hashlib.sha256(value.encode()).hexdigest()
            (baseline_file.parent / "canonical-resume-fingerprint.txt").write_text(
                fingerprint, encoding="ascii"
            )
            report["canonical_fingerprint"] = fingerprint

    return report


def main() -> int:
    try:
        report = run_live_probe()
    except Exception as exc:
        code = (
            exc.code
            if isinstance(exc, HHResumeForkSurfaceProbeError)
            else "HH_FORK_PROBE_UNEXPECTED"
        )
        report = {
            "schema_version": 1,
            "state": "STOPPED_SAFE",
            "contract_ref": "hh-resume-fork-surface-probe-v1",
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
