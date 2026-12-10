"""Explicit snapshot/live reads and row-wise monitor metrics."""

import csv
import json
from collections import Counter
from contextlib import suppress
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def canonical_url(value: str) -> str:
    parts = urlsplit(value.strip())
    orig_scheme = parts.scheme.lower()
    scheme = "https" if orig_scheme in ("http", "https") else orig_scheme
    host = (parts.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    default_port = {"http": 80, "https": 443}.get(orig_scheme)
    if parts.port is not None and parts.port != default_port:
        host += f":{parts.port}"
    tracking = {
        "fbclid",
        "gclid",
        "yclid",
        "ref",
        "from",
        "hhtmfrom",
        "hhtmfromlabel",
        "searchsessionid",
    }
    query = sorted(
        (key, val)
        for key, val in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in tracking
    )
    path = parts.path.rstrip("/") if parts.path != "/" else "/"
    return urlunsplit((scheme, host, path, urlencode(query), ""))


def norm(value: object) -> str:
    return " ".join(str(value).casefold().split())


def field(row: dict, *names: str) -> str:
    for key, value in row.items():
        if norm(key) in {norm(name) for name in names}:
            return str(value or "")
    return ""


def load_pipeline(path: Path | None = None, live: bool = False) -> dict:
    if path is None and not live:
        return {"state": "NOT_LOADED", "rows": []}
    try:
        if live:
            from resume_adaptation.issue147_google_sheets_port import SPREADSHEET_ID
            from resume_adaptation.vps_sheets_oauth_port import vps_sheets_oauth_port

            values = vps_sheets_oauth_port().read(
                spreadsheet_id=SPREADSHEET_ID,
                range_a1="Pipeline!A1:AN1000",
                value_render_option="UNFORMATTED_VALUE",
            )
            rows = [dict(zip(values[0], row, strict=False)) for row in values[1:]]
        elif path.suffix.lower() == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
            rows = data if isinstance(data, list) else data.get("rows", data.get("Pipeline"))
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("INVALID_SNAPSHOT")
        rows = [row for row in rows if any(row.values())]
        url_columns = {"url", "ссылка", "ссылка на вакансию"}
        company_columns = {"company", "компания"}
        title_columns = {"title", "вакансия", "название вакансии", "должность"}
        if rows and not all(
            (set(map(norm, row)) & url_columns)
            or (set(map(norm, row)) & company_columns and set(map(norm, row)) & title_columns)
            for row in rows
        ):
            return {"state": "DEGRADED_INVALID_SCHEMA", "rows": []}
        stages = Counter(field(row, "stage", "Этап", "Статус", "Этап воронки") for row in rows)
        ready = sum(count for stage, count in stages.items() if norm(stage) in ("ready", "готова"))
        applied = sum(
            count
            for stage, count in stages.items()
            if norm(stage) in ("applied", "отклик отправлен")
        )
        dates = [field(row, "checked_at", "Дата проверки") for row in rows]
        # Only ISO calendar dates count; free text and invalid calendar days do not.
        from datetime import date

        valid = []
        for value in dates:
            with suppress(ValueError):
                valid.append(date.fromisoformat(value).isoformat())
        return dict(
            state="LOADED",
            rows=rows,
            total_rows=len(rows),
            stage_distribution=dict(stages),
            active_count=sum(
                field(r, "vacancy_status", "Статус вакансии") == "Активна" for r in rows
            ),
            ready_count=ready,
            applied_count=applied,
            freshest_check_date=max(valid, default=None),
            conversion_summary={
                "applied_rows": applied,
                "total_rows": len(rows),
                "applied_percent": applied / len(rows) * 100 if rows else 0,
            },
        )
    except Exception:
        # Provider exceptions can contain private request metadata; never expose them.
        return {"state": "UNAVAILABLE", "rows": [], "reason": "PIPELINE_READ_FAILED"}


def deduplicate(vacancy: dict, pipeline: dict) -> None:
    if pipeline["state"] != "LOADED":
        vacancy.update(dedup_status="UNKNOWN_NO_PIPELINE_SNAPSHOT", matched_pipeline_ref=None)
        return
    vacancy["dedup_status"] = "NEW"
    for index, row in enumerate(pipeline["rows"], 2):
        url = field(row, "url", "Ссылка", "Ссылка на вакансию")
        company = field(row, "company", "Компания")
        title = field(row, "title", "Вакансия", "Название вакансии", "Должность")
        if url and canonical_url(url) == canonical_url(vacancy["url"]):
            status = "DUPLICATE_URL"
        elif (
            company
            and title
            and (norm(company), norm(title)) == (norm(vacancy["company"]), norm(vacancy["title"]))
        ):
            status = "DUPLICATE_COMPANY_TITLE"
        else:
            continue
        vacancy.update(
            dedup_status=status,
            matched_pipeline_ref=field(row, "Opportunity ID", "opportunity_id")
            or f"Pipeline!{index}",
        )
        if status == "DUPLICATE_URL":
            break
