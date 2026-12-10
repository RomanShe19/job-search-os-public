from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path

from hh_retrieval.browser_extension_get_only import launch_dedicated_chrome_get_only
from hh_retrieval.phase15_browser_spike import BrowserSpikeError

from .editor_get_only_transport import BrowserNativeEditorGetOnlyFetcher
from .hashing import stable_hash
from .hh_e2e_mvp import (
    E2E_AUTHORIZATION_REF,
    E2E_MVP_CONTRACT_REF,
    INVENTORY_URL,
    SURFACE_SUFFIX,
    TARGET_RESUME_ID_SHA256,
    TARGET_RESUME_TITLE,
    HHE2EMVPError,
    _capture_editor,
    _require_capture,
    _target_resume_id,
    launch_dedicated_chrome_e2e,
    stopped_safe_report,
)
from .hh_e2e_readback import (
    HHE2EReadbackError,
    editor_primary_value_exact,
    key_skill_marker_present_exact,
)
from .hh_e2e_write_channel import BrowserNativeE2EWriter

_VACANCY_URL_RE = re.compile(r"^https://hh\.ru/vacancy/[0-9]+/?$")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="resume-adaptation-hh-e2e-mvp",
        description=(
            "Run the explicitly authorized HH designated-resume write/read-back path. "
            "Without --payload it runs the accepted canary; with --payload it writes a "
            "fact-safe vacancy adaptation payload."
        ),
    )
    parser.add_argument("--safe-report", required=True)
    parser.add_argument("--private-report", required=True)
    parser.add_argument("--payload")
    return parser


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _print_prewrite_diff(payload: dict[str, object]) -> None:
    print(json.dumps({"event": "PREWRITE_DIFF", **payload}, ensure_ascii=False, indent=2))
    sys.stdout.flush()


def _failure_code(exc: BaseException) -> str:
    if isinstance(exc, HHE2EMVPError):
        return exc.code
    if isinstance(exc, HHE2EReadbackError):
        return str(exc)
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code
    if isinstance(exc, BrowserSpikeError):
        return "E2E_BROWSER_TRANSPORT_FAILED"
    if isinstance(exc, OSError):
        return "E2E_LOCAL_IO_FAILED"
    return "E2E_UNEXPECTED_FAILURE"


def _require_payload_text(payload: dict[str, object], key: str, *, maximum: int) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise HHE2EMVPError(f"E2E_PAYLOAD_FIELD_INVALID:{key}")
    stripped = value.strip()
    if not stripped or len(stripped) > maximum:
        raise HHE2EMVPError(f"E2E_PAYLOAD_FIELD_INVALID:{key}")
    return stripped


def _content_values(
    payload_path: Path | None,
    *,
    operation_id: str,
) -> dict[str, object]:
    if payload_path is None:
        return {
            "content_mode": "CANARY",
            "payload_sha256": None,
            "vacancy_url": None,
            "position": TARGET_RESUME_TITLE + " · JSOS E2E TEST",
            "about": (
                f"JSOS E2E TEST {operation_id}. Техническая проверка записи и read-back; "
                "профессиональные факты не утверждаются."
            ),
            "key_skill": f"JSOS E2E TEST {operation_id}",
        }

    if not payload_path.is_file() or payload_path.is_symlink():
        raise HHE2EMVPError("E2E_PAYLOAD_MISSING")
    raw = payload_path.read_bytes()
    if len(raw) > 64 * 1024:
        raise HHE2EMVPError("E2E_PAYLOAD_TOO_LARGE")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HHE2EMVPError("E2E_PAYLOAD_JSON_INVALID") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise HHE2EMVPError("E2E_PAYLOAD_SCHEMA_INVALID")

    vacancy_url = payload.get("vacancy_url")
    if not isinstance(vacancy_url, str) or _VACANCY_URL_RE.fullmatch(vacancy_url) is None:
        raise HHE2EMVPError("E2E_PAYLOAD_VACANCY_URL_INVALID")

    position = _require_payload_text(payload, "position", maximum=200)
    about = _require_payload_text(payload, "about", maximum=5000)
    key_skill = _require_payload_text(payload, "key_skill", maximum=200)
    if "JSOS E2E TEST" in position or "JSOS E2E TEST" in about or "JSOS E2E TEST" in key_skill:
        raise HHE2EMVPError("E2E_PAYLOAD_CANARY_CONTENT_FORBIDDEN")

    return {
        "content_mode": "VACANCY_ADAPTATION",
        "payload_sha256": hashlib.sha256(raw).hexdigest(),
        "vacancy_url": vacancy_url,
        "position": position,
        "about": about,
        "key_skill": key_skill,
    }


def run_cli(
    *,
    safe_path: Path,
    private_path: Path,
    payload_path: Path | None = None,
) -> dict[str, object]:
    operation_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
    hh_get_count = 0
    hh_mutation_count = 0
    write_results: list[dict[str, object]] = []
    private: dict[str, object] = {
        "schema_version": 1,
        "operation_id": operation_id,
        "target_resume_id_sha256": TARGET_RESUME_ID_SHA256,
        "state": "PREFLIGHT_PENDING",
    }

    try:
        content = _content_values(payload_path, operation_id=operation_id)
        content_mode = str(content["content_mode"])
        payload_sha256 = content["payload_sha256"]
        position_after = str(content["position"])
        about_after = str(content["about"])
        key_skill_after = str(content["key_skill"])
        private.update(
            {
                "content_mode": content_mode,
                "payload_sha256": payload_sha256,
                "vacancy_url": content["vacancy_url"],
            }
        )

        with BrowserNativeEditorGetOnlyFetcher() as fetcher:
            extension_id = launch_dedicated_chrome_get_only()
            fetcher.wait_extension_ready(extension_id=extension_id)
            fetcher.wait_extension_worker_ready(extension_id=extension_id)
            inventory = fetcher.capture(INVENTORY_URL)
            hh_get_count += 1
            inventory_html = _require_capture(inventory, expected_url=INVENTORY_URL)
            resume_id = _target_resume_id(inventory_html)
            editor_urls = {
                surface: f"https://hh.ru/resume/edit/{resume_id}/{suffix}"
                for surface, suffix in SURFACE_SUFFIX.items()
            }
            preflight_html: dict[str, str] = {}
            for surface, url in editor_urls.items():
                preflight_html[surface] = _capture_editor(fetcher, url=url)
                hh_get_count += 1

        position_before = editor_primary_value_exact(preflight_html["position"], surface="position")
        about_before = editor_primary_value_exact(preflight_html["about"], surface="about")
        prewrite_diff = {
            "position": {"before": position_before, "after": position_after},
            "about": {"before": about_before, "after": about_after},
            "keySkills": {
                "before": "PRESERVE_CURRENT_AND_APPEND",
                "after_append": key_skill_after,
            },
        }
        private.update(
            {
                "state": "PREFLIGHT_PASS",
                "prewrite_diff": prewrite_diff,
                "prewrite_diff_sha256": "sha256:" + stable_hash(prewrite_diff),
            }
        )
        _write_json(private_path, private)
        _print_prewrite_diff(prewrite_diff)

        with BrowserNativeE2EWriter() as writer:
            extension_id = launch_dedicated_chrome_e2e()
            writer.coordinator.wait_ready(extension_id=extension_id)
            for surface, mode, value in (
                ("position", "replace", position_after),
                ("about", "replace", about_after),
                ("keySkills", "append_skill", key_skill_after),
            ):
                result = writer.write(
                    url=editor_urls[surface],
                    surface=surface,
                    mode=mode,
                    value=value,
                )
                hh_mutation_count += 1
                write_results.append({"surface": surface, "state": result.state})

        with BrowserNativeEditorGetOnlyFetcher() as fetcher:
            extension_id = launch_dedicated_chrome_get_only()
            fetcher.wait_extension_ready(extension_id=extension_id)
            fetcher.wait_extension_worker_ready(extension_id=extension_id)
            readback_html: dict[str, str] = {}
            for surface, url in editor_urls.items():
                readback_html[surface] = _capture_editor(fetcher, url=url)
                hh_get_count += 1

        position_ok = (
            editor_primary_value_exact(readback_html["position"], surface="position")
            == position_after
        )
        about_ok = (
            editor_primary_value_exact(readback_html["about"], surface="about") == about_after
        )
        key_skills_ok = key_skill_marker_present_exact(
            readback_html["keySkills"], key_skill_after
        )
        if not position_ok:
            raise HHE2EMVPError("E2E_READBACK_MISMATCH:position")
        if not about_ok:
            raise HHE2EMVPError("E2E_READBACK_MISMATCH:about")
        if not key_skills_ok:
            raise HHE2EMVPError("E2E_READBACK_MISMATCH:keySkills")

        report = {
            "schema_version": 1,
            "source_contract_ref": E2E_MVP_CONTRACT_REF,
            "authorization_ref": E2E_AUTHORIZATION_REF,
            "state": "PASS",
            "operation_id": operation_id,
            "content_mode": content_mode,
            "payload_sha256": payload_sha256,
            "target_resume_id_sha256": TARGET_RESUME_ID_SHA256,
            "target_resume_title": TARGET_RESUME_TITLE,
            "writable_surfaces": ["position", "about", "keySkills"],
            "prewrite_diff_sha256": private["prewrite_diff_sha256"],
            "hh_get_count": hh_get_count,
            "hh_mutation_count": hh_mutation_count,
            "pipeline_write_count": 0,
            "application_write_count": 0,
            "master_resume_write_count": 0,
            "write_results": write_results,
            "readback": {
                "position": position_ok,
                "about": about_ok,
                "keySkills": key_skills_ok,
            },
            "application_submission_possible": False,
        }
        private.update(
            {"state": "PASS", "write_results": write_results, "readback": report["readback"]}
        )
        _write_json(private_path, private)
        _write_json(safe_path, report)
        return report
    except Exception as exc:
        report = stopped_safe_report(
            _failure_code(exc),
            hh_mutation_count=hh_mutation_count,
        )
        report["hh_get_count"] = hh_get_count
        report["operation_id"] = operation_id
        report["write_results"] = write_results
        report["content_mode"] = private.get("content_mode")
        report["payload_sha256"] = private.get("payload_sha256")
        private.update(
            {
                "state": "STOPPED_SAFE",
                "error": report["error"],
                "hh_get_count": hh_get_count,
                "hh_mutation_count": hh_mutation_count,
                "write_results": write_results,
            }
        )
        _write_json(private_path, private)
        _write_json(safe_path, report)
        return report


def main() -> int:
    args = _parser().parse_args()
    report = run_cli(
        safe_path=Path(args.safe_report),
        private_path=Path(args.private_report),
        payload_path=Path(args.payload) if args.payload else None,
    )
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0 if report.get("state") == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
