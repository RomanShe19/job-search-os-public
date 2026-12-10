"""Linux state paths and atomic monitor artifact persistence."""

import json
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from .linux_portal_adapters import ALLOWED_HOSTS, URLS, portal_result, sweep_portal
from .pipeline_readonly_slice import deduplicate
from .salary_filter import salary_filter


def default_state_root() -> Path:
    override = os.environ.get("JOB_SEARCH_OS_STATE_DIR")
    if override:
        return Path(override).expanduser()
    return (
        Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "job-search-os"
    )


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=path.parent, delete=False, encoding="utf-8"
        ) as stream:
            name = stream.name
            json.dump(value, stream, ensure_ascii=False)
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def import_browser(path: Path) -> list[dict]:
    if path.stat().st_size > 8_000_000:
        raise ValueError("IMPORT_TOO_LARGE")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("INVALID_BROWSER_SCHEMA")
    grouped = {}
    required = {"portal_id", "title", "url", "company"}
    for row in data:
        if (
            not isinstance(row, dict)
            or not required <= row.keys()
            or row.keys() - (required | {"salary_text", "external_id"})
        ):
            raise ValueError("INVALID_BROWSER_SCHEMA")
        if not all(isinstance(v, str) and len(v) <= 10000 for v in row.values()):
            raise ValueError("INVALID_BROWSER_SCHEMA")
        portal = row["portal_id"]
        parts = urlsplit(row["url"])
        host = parts.hostname or ""
        if portal.casefold() == "hh" or host == "hh.ru" or host.endswith(".hh.ru"):
            raise ValueError("HH_TRANSPORT_LOCK_FORBIDDEN")
        if (
            portal not in URLS
            or host not in ALLOWED_HOSTS[portal]
            or parts.scheme != "https"
            or parts.username
            or parts.password
            or parts.port
            or not row["title"].strip()
            or not row["company"].strip()
        ):
            raise ValueError("INVALID_BROWSER_SCHEMA")
        from .pipeline_readonly_slice import canonical_url

        vacancy = dict(
            row, url=canonical_url(row["url"]), **salary_filter(row.get("salary_text", ""))
        )
        grouped.setdefault(portal, {})[vacancy["url"]] = vacancy
    return [
        portal_result(p, list(rows.values()), "OK", "BROWSER_IMPORT_NO_EXHAUSTION_CLAIM", 0, [])
        for p, rows in grouped.items()
    ]


def run_sweep(
    portals: list[str],
    max_pages: int,
    pipeline: dict,
    state_dir: Path | None,
    *,
    mode: str = "exhaust",
    queries: list[str] | None = None,
    browser_import: Path | None = None,
    match_matrix_only: bool = False,
) -> dict:
    results = (
        import_browser(browser_import)
        if browser_import
        else [sweep_portal(portal, max_pages, mode=mode, queries=queries) for portal in portals]
    )
    for result in results:
        for vacancy in result["vacancies"]:
            deduplicate(vacancy, pipeline)
        result["new_vs_pipeline_count"] = (
            sum(v["dedup_status"] == "NEW" for v in result["vacancies"])
            if pipeline["state"] == "LOADED"
            else None
        )
        if match_matrix_only:
            result["vacancies"] = [v for v in result["vacancies"] if v["matches_role_matrix"]]
    root = (state_dir or default_state_root()) / "jobsync"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    artifact = root / "sweeps" / f"{stamp}_{uuid.uuid4().hex[:8]}.json"
    summary = dict(
        state="COMPLETE" if all(r["status"] == "OK" for r in results) else "DEGRADED",
        read_only=True,
        auto_apply=False,
        external_writes=0,
        results=results,
        total_unique_parsed=sum(r["parsed_unique_count"] for r in results),
        matrix_relevant_count=sum(r["matrix_relevant_count"] for r in results),
        pipeline={k: v for k, v in pipeline.items() if k != "rows"},
        artifact_path=str(artifact),
    )
    atomic_json(artifact, summary)
    atomic_json(root / "latest_summary.json", summary)
    return summary
