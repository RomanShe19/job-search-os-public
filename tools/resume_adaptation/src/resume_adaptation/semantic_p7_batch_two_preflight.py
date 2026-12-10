"""Two-vacancy P7 local HH read-only pre-send reconnaissance.

No Sheets writes, no HH submit, no resume/profile mutation.
Ordinary same-vacancy popup only; HH history is not considered current proof.
Requires verified Windows local OAuth, Chromium and previously accepted extension.
"""
from __future__ import annotations

from resume_adaptation.runtime_paths import default_state_root

import json
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path

from hh_retrieval.browser_extension_get_only import (
    _M23_EXTENSION_ID_RE, _M23_EXTENSION_NAME,
    _DEFAULT_PROFILE_PARTS, _discover_m23_extension,
    _profile_directories, _read_json_object,
)
from resume_adaptation.extension_runtime_sync import _backup_root, temporary_exact_extension
from resume_adaptation.hh_application_surface import BrowserNativeApplicationSurface, HHApplicationSurfaceError
from resume_adaptation.semantic_p7_google_desktop import _private_state_dir, verified_session
from resume_adaptation.semantic_p7_google_readonly import P7GoogleReadOnlyPort
from resume_adaptation.semantic_sheets_host import SPREADSHEET_ID

SOURCE = "exact-jd-20261013T185657137280Z.json"
IDS = {"138072991": ("Инсап", "Менеджер B2B-внедрений и интеграций", "APPLY"),
       "138070548": ("Fix Price. IT", "Менеджер IT-проектов", "STRETCH")}


def _guard(value: bool, code: str) -> None:
    if not value:
        raise RuntimeError(code)


def _identity(profile: Path) -> Path:
    matches: dict[tuple[str, str], Path] = {}
    for directory in _profile_directories(profile):
        for filename in ("Secure Preferences", "Preferences"):
            preferences = _read_json_object(directory / filename) or {}
            extensions = preferences.get("extensions") or {}
            settings = extensions.get("settings") or {}
            if not isinstance(settings, dict):
                continue
            for ext_id, entry in settings.items():
                if (not isinstance(ext_id, str) or not _M23_EXTENSION_ID_RE.fullmatch(ext_id)
                        or not isinstance(entry, dict) or entry.get("location") != 4):
                    continue
                candidate = entry.get("path")
                if not isinstance(candidate, str):
                    continue
                root = Path(candidate)
                if not root.is_absolute() or not root.is_dir() or root.is_symlink():
                    continue
                manifest = _read_json_object(root / "manifest.json") or {}
                if manifest.get("name") != _M23_EXTENSION_NAME:
                    continue
                exact = root.resolve(strict=True)
                matches[(ext_id, str(exact).casefold())] = exact
    _guard(len(matches) == 1, "P7_HH_EXTENSION_NOT_UNIQUE")
    installed = next(iter(matches.values()))
    observed = _discover_m23_extension(profile, expected_source_root=installed)
    _guard(observed.root == installed, "P7_HH_EXTENSION_ID_DRIFT")
    return installed


def _read_sheet() -> tuple[list[list[str]], list[list[str]]]:
    state = _private_state_dir()
    session, _, _ = verified_session(state=state, client_config=state / "client_oauth_desktop.json")
    port = P7GoogleReadOnlyPort(session)
    def read(name: str) -> list[list[str]]:
        rows = port.read(spreadsheet_id=SPREADSHEET_ID, range_a1=name,
                         value_render_option="FORMATTED_VALUE")
        return [[str(cell) if cell is not None else "" for cell in row] for row in rows]
    return read("Pipeline!A1:Z996"), read("ApplicationLog!A1:I1000")


def _read_jd(path: Path) -> list[dict]:
    _guard(path.is_file() and not path.is_symlink() and path.stat().st_size < 1_000_000,
           "P7_JD_REPORT_MISSING_OR_UNSAFE")
    src = json.loads(path.read_text(encoding="utf-8-sig"))
    _guard(src.get("schema") == "p7-hh-exact-readonly-v1" and src.get("systemic_stop") is None
           and src.get("hh_submit_attempts") == 0 and src.get("google_sheets_writes") == 0,
           "P7_JD_REPORT_UNVERIFIED")
    rows = [r for r in src.get("records", []) if r.get("vacancy_id") in IDS]
    _guard(len(rows) == 2 and {r["vacancy_id"] for r in rows} == set(IDS), "P7_EXACT_VACANCY_SCOPE_DRIFT")
    for r in rows:
        vacancy = r["vacancy_id"]
        expected = IDS[vacancy][0]
        _guard(r.get("company_name") == expected and r.get("status") == "LIVE" and
               r.get("exact_url") == f"https://hh.ru/vacancy/{vacancy}" and
               r.get("review_state") == "UNREVIEWED_FULL_JD" and
               len(r.get("description", "")) > 100 and
               re.fullmatch(r"sha256:[0-9a-f]{64}", r.get("evidence_sha256", "")) is not None,
               "P7_REVIEWED_JD_IDENTITY_DRIFT")
    return rows


def _duplicate_hits(vacancy: str, company: str, pipeline: list[list[str]], log: list[list[str]]) -> list[str]:
    needles = {vacancy, company.casefold()}
    found: list[str] = []
    for idx, row in enumerate(pipeline[1:], start=2):
        values = " ".join(row).casefold()
        if any(token in values for token in needles):
            found.append(f"PIPELINE_ROW_{idx}")
    for idx, row in enumerate(log[1:], start=2):
        values = " ".join(row).casefold()
        if any(token in values for token in needles):
            found.append(f"APPLICATIONLOG_ROW_{idx}")
    return found



def _popup_decision(popup: object, expected_family_title: str) -> str:
    """Visible title/chooser is useful evidence, never exact HH resume ID proof."""
    if (getattr(popup, "state", None) != "VACANCY_POPUP_CHOOSER_OBSERVED"
            or getattr(popup, "observation_scope", None) != "HH_MAGRITTE_RESUME_CARDS"
            or getattr(popup, "resume_option_count", 0) < 1
            or getattr(popup, "selected_radio_count", 0) != 1):
        return "HOLD_HH_POPUP_CHOOSER_UNVERIFIED"
    labels = getattr(popup, "resume_labels", ())
    if not isinstance(labels, (tuple, list)):
        return "HOLD_HH_POPUP_CHOOSER_UNVERIFIED"
    normalized = expected_family_title.strip().casefold()
    if sum(str(value).strip().casefold() == normalized for value in labels) != 1:
        return "HOLD_HH_FAMILY_TITLE_NOT_UNIQUE_IN_CHOOSER"
    return "HH_CHOOSER_FAMILY_TITLE_OBSERVED_NOT_BOUND"


def main() -> int:
    root = default_state_root()
    _guard(root.is_dir() and not root.is_symlink(), "P7_LOCAL_ROOT_INVALID")
    _guard(not (_backup_root() / "backup-manifest.json").exists(), "P7_PREVIOUS_EXTENSION_RESTORE_PENDING")
    jd_path = root / "P7HHExactReadOnly" / SOURCE
    records = _read_jd(jd_path)
    pipeline, app_log = _read_sheet()
    _guard(len(pipeline) > 1 and pipeline[0][1] == "Компания" and len(app_log) > 1,
           "P7_SHEETS_HEADERS_UNVERIFIED")
    profile = root.joinpath(*_DEFAULT_PROFILE_PARTS[1:])
    installed = _identity(profile)
    out: list[dict] = []
    stop: str | None = None
    # Reuse the only installed isolated Chromium extension. Byte restore in all paths.
    with temporary_exact_extension(installed):
        for r in records:
            vacancy = r["vacancy_id"]
            hits = _duplicate_hits(vacancy, r["company_name"], pipeline, app_log)
            item: dict = {
                "vacancy_id": vacancy, "company": r["company_name"],
                "title": r["title"], "proposed_family_title": IDS[vacancy][1],
                "fit_decision": IDS[vacancy][2], "source_jd_digest": r["evidence_sha256"],
                "source_retrieved_at": r["retrieved_at_utc"],
                "pipeline_applicationlog_hits": hits,
                "opportunity_id": None, "hh_family_id": None,
                "hh_resume_fingerprint": None,
                "cover_bound_exact": False, "h_s_t_q_staged": False,
                "hh_submit_attempts": 0,
                "hh_applied_status_current": "UNKNOWN_REQUIRES_NEW_PRE_SEND",
                "hh_history_proof": "NOT_RECHECKED_IN_THIS_RUN",
            }
            out.append(item)
            if hits:
                item["decision"] = "HOLD_SHEETS_DUPLICATE_REVIEW"
                continue
            retrieved = datetime.fromisoformat(r["retrieved_at_utc"])
            _guard(retrieved.utcoffset() is not None, "P7_JD_TIME_UNVERIFIED")
            if datetime.now(timezone.utc) - retrieved.astimezone(timezone.utc) >= timedelta(hours=24):
                item["decision"] = "HOLD_JD_EXPIRED_NEEDS_REFRESH"
                continue
            # Direct /applicant/vacancy_response may redirect and time out.
            # Inspect only the actual same-vacancy popup in this discovery pass.
            # Previous HH history evidence is contextual; current history stays
            # UNKNOWN until a separate fresh authenticated pre-send check.
            try:
                with BrowserNativeApplicationSurface(timeout_seconds=60.0) as surface:
                    popup = surface.inspect_vacancy_popup(vacancy_id=vacancy)
                _guard(popup.vacancy_id == vacancy, "P7_HH_POPUP_IDENTITY_DRIFT")
                item["hh_popup"] = popup.safe_summary()
                item["decision"] = _popup_decision(popup, IDS[vacancy][1])
            except HHApplicationSurfaceError as exc:
                item["hh_error"] = exc.code
                if exc.code == "APP_POPUP_VACANCY_ARCHIVED":
                    item["decision"] = "SKIP_HH_VACANCY_ARCHIVED"
                    continue
                if exc.code.startswith("APP_POPUP_"):
                    item["decision"] = "HOLD_HH_POPUP_UI_UNVERIFIED"
                    continue
                item["decision"] = "STOPPED_HH_SYSTEMIC"
                stop = exc.code
                break
            except RuntimeError as exc:
                item["decision"] = "STOPPED_HH_SYSTEMIC"
                stop = str(exc)
                break
    report = {"schema": "p7-two-readonly-prep-v1", "generated_at_utc": datetime.now(timezone.utc).isoformat(),
              "source_report": str(jd_path), "items": out, "systemic_stop": stop,
              "opps_assigned": 0, "hh_submit_attempts": 0, "google_sheets_writes": 0,
              "production_pre_send_ready": 0, "extension_originals_restored": True}
    destination = root / "P7HHBatchPrep"
    _guard(not destination.is_symlink(), "P7_BATCH_REPORT_DIR_SYMLINK")
    destination.mkdir(exist_ok=True)
    path = destination / ("pre-send-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json")
    with path.open("x", encoding="utf-8") as fp:
        json.dump(report, fp, ensure_ascii=False, indent=2)
    print("P7_BATCH_PREP_REPORT=" + str(path))
    for item in out:
        print("P7_ITEM=" + item["vacancy_id"] + ":" + item["decision"])
    print("P7_BATCH_ROOT_CAUSE=" + (stop or "NONE"))
    print("P7_EXTENSION_ORIGINALS_RESTORED=PASS")
    print("P7_GOOGLE_WRITES=0")
    print("P7_HH_SUBMITS=0")
    return 2 if stop else 0


if __name__ == "__main__":
    raise SystemExit(main())
