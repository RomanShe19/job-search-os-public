"""Public guest discovery and deterministic PREPARE_ONLY outreach checks."""

import json
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .linux_portal_adapters import matches_role_matrix
from .linux_sweep import atomic_json, default_state_root
from .salary_filter import salary_filter
from .telegram_monitor import dedup, fetch_public, persist


def linkedin_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if host == "hh.ru" or host.endswith(".hh.ru"):
        raise ValueError("HH_TRANSPORT_LOCK_FORBIDDEN")
    if (
        parts.scheme != "https"
        or host not in {"linkedin.com", "www.linkedin.com"}
        or parts.username
        or parts.password
        or parts.port
        or not re.fullmatch(r"/jobs/view/(?:[\w-]+-)?\d+/?", parts.path)
    ):
        raise ValueError("INVALID_LINKEDIN_URL")
    job_id = re.search(r"(\d+)/?$", parts.path)[1]
    return f"https://www.linkedin.com/jobs/view/{job_id}"


class Jobs(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows = []
        self.row = None
        self.capture = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = dict(attrs)
        classes = a.get("class", "")
        if tag == "li":
            self.row = dict(title="", company="", location="", url="", salary_text="")
        if self.row is None:
            return
        if tag == "a" and "base-card__full-link" in classes:
            self.row["url"] = linkedin_url(a.get("href", ""))
        for marker, key in [
            ("base-search-card__title", "title"),
            ("base-search-card__subtitle", "company"),
            ("job-search-card__location", "location"),
            ("job-search-card__salary-info", "salary_text"),
        ]:
            if marker in classes:
                self.capture = (tag, key)

    def handle_data(self, data: str) -> None:
        if self.row is not None and self.capture:
            self.row[self.capture[1]] += data

    def handle_endtag(self, tag: str) -> None:
        if self.capture and self.capture[0] == tag:
            self.capture = None
        if tag == "li" and self.row is not None:
            if not self.row["url"] or not self.row["title"].strip():
                raise ValueError("FAILED_CLOSED_PARSE")
            self.rows.append({k: v.strip() for k, v in self.row.items()})
            self.row = None


def parse_jobs(body: str) -> list[dict]:
    parser = Jobs()
    parser.feed(body)
    if not parser.rows and "no jobs" not in body.lower():
        raise ValueError("FAILED_CLOSED_EMPTY_OR_INVALID_SEARCH")
    return parser.rows


def browser_import(path: Path) -> list[dict]:
    if path.stat().st_size > 8_000_000:
        raise ValueError("IMPORT_TOO_LARGE")
    rows = json.loads(path.read_text())
    if not isinstance(rows, list) or len(rows) > 1000:
        raise ValueError("INVALID_BROWSER_SCHEMA")
    for row in rows:
        if (
            not isinstance(row, dict)
            or not {"url", "title", "company", "location"} <= row.keys()
            or set(row) - {"url", "title", "company", "location", "salary_text", "text"}
            or not all(isinstance(v, str) and len(v) <= 10000 for v in row.values())
            or not row["title"].strip()
        ):
            raise ValueError("INVALID_BROWSER_SCHEMA")
        row["url"] = linkedin_url(row["url"])
    return rows


def qualify(row: dict, pipeline: dict) -> dict:
    row["matches_role_matrix"] = matches_role_matrix(row["title"])
    row.update(salary_filter(row.get("salary_text", "")))
    location = row["location"].casefold().strip()
    # A foreign location mentioning Russia incidentally does not qualify.
    local = bool(
        re.fullmatch(
            r"(?:moscow|russia|россия|москва|russian federation)"
            r"(?:,\s*(?:russia|россия|russian federation))?",
            location,
        )
    )
    row["work_from_russia_gate"] = "NOT_REQUIRED" if local else "HOLD_WFR_VERIFY"
    row["ready"] = False
    dedup(row, pipeline)
    return row


def run_linkedin(args, pipeline: dict) -> dict:
    if (
        not 1 <= args.max_pages <= 3
        or not 2 <= args.delay_seconds <= 60
        or not 1 <= len(args.queries) <= 10
        or any(not q.strip() or len(q) > 200 for q in args.queries)
    ):
        raise ValueError("INVALID_BOUNDS")
    rows, status, requests = [], "OK", 0
    try:
        if args.browser_import:
            rows = browser_import(args.browser_import)
        else:
            for query in args.queries:
                for page in range(args.max_pages):
                    if requests:
                        time.sleep(args.delay_seconds)
                    requests += 1
                    body = fetch_public(
                        "https://www.linkedin.com/jobs-guest/jobs/api/"
                        "seeMoreJobPostings/search?"
                        + urlencode(dict(keywords=query, location=args.location, start=25 * page))
                    )
                    found = parse_jobs(body)
                    rows.extend(found)
                    if len(found) < 25:
                        break
    except ValueError as exc:
        if str(exc) == "HH_TRANSPORT_LOCK_FORBIDDEN":
            raise
        status = str(exc) if str(exc).startswith("FAILED_CLOSED") else "FAILED_CLOSED_PARSE"
    vacancies = {row["url"]: qualify(row, pipeline) for row in rows}
    selected = [
        r
        for r in vacancies.values()
        if not r["salary_filter_status"].startswith("EXCLUDED")
        and (not args.match_matrix_only or r["matches_role_matrix"])
    ]
    return persist(
        "linkedin",
        [dict(status=status, vacancies=selected, requests=requests)],
        pipeline,
        args.state_dir,
    )


DECISIONS = {
    "OUTREACH_NOW",
    "OUTREACH_AFTER_APPLICATION",
    "OUTREACH_IF_NO_RESPONSE",
    "WARM_INTRO",
    "MORE_VERIFICATION",
    "NO_OUTREACH",
}
SEND_STATES = {
    "READY_TO_SEND",
    "NOT_DUE_YET",
    "WAIT_FOR_CONNECTION",
    "PREMIUM_REQUIRED",
    "CHANNEL_UNAVAILABLE",
    "NOT_SENDING",
}
MESSAGE_TYPES = {
    "ROUTING",
    "APPLICATION_SIGNAL",
    "HM_QUESTION",
    "FOLLOW_UP",
    "WARM_INTRO",
    "POST_REJECTION_NOTE",
}


def outreach_check(data: dict) -> dict:
    errors = []
    if isinstance(data, dict):
        scalar_fields = (
            "opportunity_id",
            "primary_contact",
            "message_type",
            "outreach_send_state",
            "outreach_decision",
            "company_tier",
            "relationship_basis",
            "channel_status",
        )
        if any(key in data and not isinstance(data[key], str) for key in scalar_fields):
            return dict(state="FAIL", violations=["INVALID_SCHEMA"], auto_send=False)
        # Validate both supported fields, even when both are supplied.
        for field in ("active_recipients", "recipients"):
            records = data.get(field, [])
            if not isinstance(records, list) or any(
                not isinstance(row, dict)
                or not isinstance(row.get("opportunity_id"), str)
                or not row["opportunity_id"].strip()
                or type(row.get("active")) is not bool
                or type(row.get("substantive")) is not bool
                or not isinstance(row.get("contact_id"), str)
                or not row["contact_id"].strip()
                for row in records
            ):
                return dict(
                    state="FAIL",
                    violations=["MALFORMED_RECIPIENT_RECORD"],
                    auto_send=False,
                    send_authority=False,
                )
    if not isinstance(data, dict):
        return dict(state="FAIL", violations=["INVALID_SCHEMA"], auto_send=False)
    for key, allowed in [
        ("outreach_decision", DECISIONS),
        ("outreach_send_state", SEND_STATES),
        ("message_type", MESSAGE_TYPES),
    ]:
        if not isinstance(data.get(key), str) or data[key] not in allowed:
            errors.append("INVALID_" + key.upper())
    message = data.get("message", "")
    if not isinstance(message, str) or not message.strip():
        errors.append("MESSAGE_REQUIRED")
        message = ""
    post = data.get("message_type") == "POST_REJECTION_NOTE"
    if not data.get("opportunity_id") or (
        not post and data.get("qualified_opportunity") is not True
    ):
        errors.append("OUT_OF_SCOPE_NO_QUALIFIED_OPP")
    if not isinstance(data.get("primary_contact"), str) or not data["primary_contact"].strip():
        errors.append("PRIMARY_CONTACT_REQUIRED")
    contacts = data.get("active_recipients", []) + data.get("recipients", [])
    if not isinstance(contacts, list) or any(not isinstance(c, dict) for c in contacts):
        errors.append("INVALID_ACTIVE_RECIPIENTS")
    else:
        active = {
            c.get("contact_id")
            for c in contacts
            if c.get("opportunity_id") == data.get("opportunity_id")
            and c.get("active") is True
            and c.get("substantive") is True
        }
        active.add(data.get("primary_contact"))
        if len(active) > 1:
            errors.append("MULTIPLE_ACTIVE_SUBSTANTIVE_RECIPIENTS")
    if len(message) > 600 or re.search(
        r"буду рад обсудить[\s\S]*на интервью|откликаюсь на вакансию"
        r"|заинтересовала позиция",
        message,
        re.I,
    ):
        errors.append("LINKEDIN_DM_COVER_LETTER_FORBIDDEN")
    if post:
        if (
            data.get("no_appeal_confirmed") is not True
            and data.get("human_review_pass") is not True
        ):
            errors.append("POST_REJECTION_NO_APPEAL_REVIEW_REQUIRED")
        if re.search(
            r"пересмотр|reconsider|second chance|всё-таки|все-таки|оспор|appeal"
            r"|reverse your decision|reopen|change your mind|another chance"
            r"|отменить отказ|вернуться к этой вакансии|ещ[ёе] один шанс|почему отказали",
            message,
            re.I,
        ):
            errors.append("POST_REJECTION_APPEAL_FORBIDDEN")
        if (
            data.get("terminal_rejection") is not True
            or data.get("company_tier") not in ["1", "1B"]
            or data.get("strategic_target") is not True
            or data.get("identity_verified") is not True
            or data.get("relationship_basis")
            not in {
                "DIRECT_DIALOGUE",
                "NAMED_REJECTION_SENDER",
                "NAMED_PROCESS_CONTACT",
                "USER_PROVIDED_RECRUITER",
            }
        ):
            errors.append("POST_REJECTION_CONTEXT_REQUIRED")
        if re.search(
            r"\d|резюме|\bCV\b|созвон|feedback|обратную связь|другую вакансию", message, re.I
        ):
            errors.append("POST_REJECTION_PITCH_FORBIDDEN")
    if data.get("outreach_send_state") == "READY_TO_SEND" and (
        data.get("channel_status") != "AVAILABLE"
        or data.get("timing_current") is not True
        or data.get("draft_content_policy_check") != "PASS"
        or data.get("final_send_policy_check") != "PASS"
        or data.get("outreach_decision") in {"NO_OUTREACH", "MORE_VERIFICATION"}
    ):
        errors.append("FINAL_SEND_GATE_FAILED")
    return dict(
        state="FAIL" if errors else "PASS",
        violations=sorted(set(errors)),
        automation_mode="PREPARE_ONLY",
        auto_send=False,
        send_authority=False,
    )


TIER1_COMPANY_RULES = (
    ("Sber", ("сбер", "sber")),
    ("Yandex", ("яндекс", "yandex")),
    ("T-Bank", ("т-банк", "t-bank", "tbank", "тинькофф", "tinkoff")),
    ("Avito", ("avito", "авито")),
    ("Ozon", ("ozon", "озон")),
    ("VK", ("vk", "вк")),
    ("Kontur", ("контур", "kontur")),
    ("YADRO", ("yadro", "ядро")),
)
TIER1B_COMPANY_RULES = (
    ("Alfa-Bank", ("альфа", "alfa")),
    ("MTS", ("мтс", "mts", "mws")),
    ("X5 Tech", ("x5", "х5")),
    ("VTB", ("втб", "vtb")),
    ("Raiffeisen", ("райффайзен", "raiffeisen")),
    ("Sovcombank", ("совкомбанк", "sovcombank")),
    ("Kaspersky", ("kaspersky", "касперск")),
    ("Positive Technologies", ("positive technologies", "positive")),
    ("Selectel", ("selectel", "селектел")),
    ("2GIS", ("2гис", "2gis")),
    ("Rostelecom", ("ростелеком", "rostelecom", "ртк ит")),
    ("MegaFon", ("мегафон", "megafon", "yota")),
    ("Lamoda", ("lamoda", "ламода")),
    ("Wildberries", ("wildberries", "вайлдберриз")),
)
TIER1_COMPANIES = tuple(tok for _, toks in TIER1_COMPANY_RULES for tok in toks)
TIER1B_COMPANIES = tuple(tok for _, toks in TIER1B_COMPANY_RULES for tok in toks)
_BOUNDARY_TOKENS = {"vk", "вк", "x5", "х5", "мтс", "mts", "mws", "втб", "vtb"}


def _matches_company_token(low: str, token: str) -> bool:
    if token in _BOUNDARY_TOKENS:
        return bool(re.search(rf"(?<![\w]){re.escape(token)}(?![\w])", low))
    return token in low


def _company_tier_and_canonical(company: str) -> tuple[str | None, str]:
    low = company.casefold()
    for canonical, tokens in TIER1_COMPANY_RULES:
        if any(_matches_company_token(low, token) for token in tokens):
            return "1", canonical
    for canonical, tokens in TIER1B_COMPANY_RULES:
        if any(_matches_company_token(low, token) for token in tokens):
            return "1B", canonical
    return None, company.strip()


def _company_tier(company: str) -> str | None:
    return _company_tier_and_canonical(company)[0]


def _recruiter_search_urls(canonical_company: str) -> dict[str, str]:
    base = "https://www.linkedin.com/search/results/people/?"
    recruiter_q = f'"{canonical_company}" (IT recruiter OR talent acquisition OR рекрутер)'
    hm_q = f'"{canonical_company}" (PMO OR "Delivery Manager" OR "Project Manager")'
    return {
        "recruiter": base + urlencode({"keywords": recruiter_q}),
        "hiring_manager": base + urlencode({"keywords": hm_q}),
    }


def _row_field(row: dict, *names: str) -> str:
    wanted = {" ".join(n.casefold().split()) for n in names}
    for key, value in row.items():
        if " ".join(str(key).casefold().split()) in wanted:
            return str(value or "").strip()
    return ""


def generate_draft_queue(
    pipeline: dict,
    state_dir: Path | None,
    *,
    mode: str = "all",
    limit: int = 10,
    tiers: str = "tier1-1b",
    max_per_company: int = 1,
) -> dict:
    if (
        mode not in ("all", "active", "post-rejection")
        or tiers not in ("tier1", "tier1-1b", "all")
        or not 1 <= limit <= 25
        or not 1 <= max_per_company <= 10
    ):
        raise ValueError("INVALID_DRAFT_QUEUE_REQUEST")
    if pipeline.get("state") != "LOADED":
        return dict(
            state="DEGRADED_NO_PIPELINE",
            read_only=True,
            auto_send=False,
            send_authority=False,
            mode=mode,
            tiers=tiers,
            max_per_company=max_per_company,
            items=[],
            skipped=0,
            skipped_non_tier1_1b=0,
            skipped_company_cap=0,
        )
    allowed_tiers = (
        {"1"}
        if tiers == "tier1"
        else ({"1", "1B"} if tiers == "tier1-1b" else {"1", "1B", None})
    )
    candidates: list[tuple[tuple[int, int, int], str, dict]] = []
    skipped = 0
    skipped_non_tier = 0
    for idx, row in enumerate(pipeline.get("rows", [])):
        if not isinstance(row, dict):
            skipped += 1
            continue
        opp_id = _row_field(row, "Opportunity ID", "opportunity_id")
        company = _row_field(row, "Компания", "company")
        title = _row_field(row, "Вакансия", "Роль", "title")
        url = _row_field(row, "Ссылка на вакансию", "url")
        stage = _row_field(row, "Этап", "stage")
        outcome = _row_field(row, "Outcome", "outcome")
        vacancy_status = _row_field(row, "Статус вакансии", "status").casefold()
        am_raw = _row_field(row, "Критическое неизвестное", "am").casefold()
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{3,32}", opp_id)
            or not company
            or not title
            or am_raw == "true"
        ):
            skipped += 1
            continue
        is_rejection = "отказ" in stage.casefold() or "отказ" in outcome.casefold()
        is_archived = "архив" in vacancy_status or "закрыт" in vacancy_status
        is_active = stage in ("Отклик отправлен", "К отклику", "Готова") and not is_archived
        tier, canonical_company = _company_tier_and_canonical(company)
        if tier not in allowed_tiers:
            skipped += 1
            skipped_non_tier += 1
            continue

        payload: dict | None = None
        if is_active and mode in ("all", "active"):
            is_applied = stage == "Отклик отправлен"
            msg_type = "APPLICATION_SIGNAL" if is_applied else "ROUTING"
            decision = "OUTREACH_AFTER_APPLICATION" if is_applied else "OUTREACH_NOW"
            draft = (
                f"[Имя], добрый день! Откликнулся на позицию «{title}» в {company}. "
                "По задачам близкий опыт в B2B IT-внедрениях и delivery (Tapper, OSMI Cards). "
                "Буду рад быть на связи, если профиль релевантен команде."
                if is_applied
                else f"[Имя], добрый день! Рассматриваю позицию «{title}» в {company}. "
                "Подскажите, пожалуйста, вы ведёте эту роль или сможете направить "
                "к профильному рекрутеру?"
            )
            payload = dict(
                opportunity_id=opp_id,
                qualified_opportunity=True,
                primary_contact=f"TBD_RECRUITER_{canonical_company}",
                outreach_decision=decision,
                outreach_send_state="WAIT_FOR_CONNECTION",
                message_type=msg_type,
                message=draft,
                active_recipients=[],
            )
        elif is_rejection and tier in ("1", "1B") and mode in ("all", "post-rejection"):
            draft = (
                f"[Имя], добрый день! Спасибо за уделённое время и диалог по процессу в {company}. "
                "Буду рад оставаться на связи в LinkedIn на случай будущих задач "
                "по IT-проектам и delivery."
            )
            payload = dict(
                opportunity_id=opp_id,
                primary_contact=f"TBD_RECRUITER_{canonical_company}",
                outreach_decision="OUTREACH_NOW",
                outreach_send_state="WAIT_FOR_CONNECTION",
                message_type="POST_REJECTION_NOTE",
                message=draft,
                active_recipients=[],
                terminal_rejection=True,
                company_tier=tier,
                strategic_target=True,
                identity_verified=True,
                relationship_basis="NAMED_REJECTION_SENDER",
                no_appeal_confirmed=True,
            )
        else:
            skipped += 1
            continue

        verdict = outreach_check(payload)
        if verdict["state"] != "PASS":
            skipped += 1
            continue
        tier_rank = 0 if tier == "1" else (1 if tier == "1B" else 2)
        stage_rank = (
            0
            if stage == "Отклик отправлен"
            else (1 if stage in ("Готова", "К отклику") else 2)
        )
        search_urls = _recruiter_search_urls(canonical_company)
        item = dict(
            opportunity_id=opp_id,
            company=company,
            canonical_company=canonical_company,
            title=title,
            url=url,
            stage=stage,
            company_tier=tier,
            message_type=payload["message_type"],
            outreach_decision=payload["outreach_decision"],
            recruiter_search_url=search_urls["recruiter"],
            hiring_manager_search_url=search_urls["hiring_manager"],
            draft_text=payload["message"],
            draft_chars=len(payload["message"]),
            check_verdict=verdict["state"],
            related_opportunity_ids=[],
            activity_log_template=dict(
                opportunity_id=opp_id,
                company=company,
                canonical_company=canonical_company,
                channel="LinkedIn",
                message_type=payload["message_type"],
                status="DRAFT_READY_FOR_MANUAL_SEND",
            ),
        )
        candidates.append(((tier_rank, stage_rank, -idx), canonical_company.casefold(), item))

    candidates.sort(key=lambda entry: entry[0])
    items: list[dict] = []
    per_company_counts: dict[str, int] = {}
    first_item_by_company: dict[str, dict] = {}
    skipped_company_cap = 0
    for _, company_key, item in candidates:
        used = per_company_counts.get(company_key, 0)
        if used >= max_per_company:
            skipped += 1
            skipped_company_cap += 1
            if company_key in first_item_by_company:
                first_item_by_company[company_key]["related_opportunity_ids"].append(
                    item["opportunity_id"]
                )
            continue
        if len(items) >= limit:
            break
        per_company_counts[company_key] = used + 1
        first_item_by_company.setdefault(company_key, item)
        items.append(item)

    root = (state_dir or default_state_root()) / "jobsync" / "linkedin"
    artifact = root / "draft_queue_latest.json"
    result = dict(
        state="OK",
        read_only=True,
        automation_mode="PREPARE_ONLY",
        auto_send=False,
        send_authority=False,
        mode=mode,
        tiers=tiers,
        max_per_company=max_per_company,
        weekly_budget=limit,
        count=len(items),
        skipped=skipped,
        skipped_non_tier1_1b=skipped_non_tier,
        skipped_company_cap=skipped_company_cap,
        items=items,
        artifact_path=str(artifact),
    )
    atomic_json(artifact, result)
    return result


def format_draft_queue_markdown(result: dict) -> str:
    budget = result.get("weekly_budget", result.get("count", 0))
    tiers = result.get("tiers", "tier1-1b")
    non_tier = result.get("skipped_non_tier1_1b", 0)
    cap_skip = result.get("skipped_company_cap", 0)
    max_co = result.get("max_per_company", 1)
    lines = [
        f"# LinkedIn Outreach Draft Queue ({result['state']}, "
        f"{result.get('count', 0)}/{budget} weekly budget, tiers=`{tiers}`)",
        "",
        "> Strictly PREPARE_ONLY (zero auto-send). Weekly invite quota protection: "
        "Tier 1 -> Tier 1B only, capped per company. "
        "Step 1: find exact recruiter via LinkedIn search link. "
        "Step 2: send manually only after identity check.",
        f"> Filtered out: `{non_tier}` non-Tier-1/1B rows, `{cap_skip}` extra rows "
        f"beyond company cap (`max_per_company={max_co}`).",
        "",
    ]
    for idx, item in enumerate(result.get("items", []), 1):
        tier_label = f"Tier {item['company_tier']}" if item.get("company_tier") else "Untiered"
        related = item.get("related_opportunity_ids") or []
        if len(related) > 5:
            shown = ", ".join(related[:5]) + f" (+{len(related) - 5} more)"
        else:
            shown = ", ".join(related)
        related_line = f" (+ same company: {shown})" if related else ""
        chars = item.get("draft_chars", len(item["draft_text"]))
        lines.extend(
            [
                f"## {idx}. [{tier_label}] {item['company']} — {item['title']} "
                f"(`{item['opportunity_id']}`){related_line}",
                f"- Stage: `{item['stage']}` | Type: `{item['message_type']}` | "
                f"Decision: `{item['outreach_decision']}` | Check: `{item['check_verdict']}` | "
                f"Chars: `{chars}`",
                f"- Vacancy URL: {item['url'] or 'N/A'}",
                f"- Step 1 (Find Recruiter): {item['recruiter_search_url']}",
                f"- Alt (Find PMO/Delivery HM): {item['hiring_manager_search_url']}",
                "```text",
                item["draft_text"],
                "```",
                "",
            ]
        )
    return "\n".join(lines)
