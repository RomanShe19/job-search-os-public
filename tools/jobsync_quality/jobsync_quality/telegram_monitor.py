"""Bounded public Telegram discovery. Never grants application authority."""

import re
import uuid
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .linux_portal_adapters import matches_role_matrix
from .linux_sweep import atomic_json, default_state_root
from .pipeline_readonly_slice import deduplicate
from .salary_filter import salary_filter

TIERS = {
    "core": ["jobs_project_managers", "workayte", "forproducts", "jobs_pm", "careerstation_pm"],
    "test": [
        "jobs_in_it_remoute",
        "it_vakansii_jobs",
        "workfortop_pro",
        "product_jobs",
        "projects_jobs_feed",
        "aiproductjobs",
        "hcareers_jobs",
        "agile_jobs",
        "itsmjob",
    ],
    "optional": ["zarubezhom_jobs", "forchiefs", "rfoundersjobs"],
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("FAILED_CLOSED_REDIRECT")


def fetch_public(url: str) -> str:
    """No cookies, redirects, retries, or arbitrary target hosts."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in {"t.me", "www.linkedin.com"}:
        raise ValueError("FAILED_CLOSED_TARGET")
    try:
        with build_opener(NoRedirect).open(Request(url), timeout=25) as response:
            body = response.read(4_000_001)
            if len(body) > 4_000_000:
                raise ValueError("FAILED_CLOSED_BODY_LIMIT")
            text = body.decode("utf-8")
    except HTTPError as exc:
        raise ValueError(f"FAILED_CLOSED_HTTP_{exc.code}") from None
    except (URLError, TimeoutError, OSError, UnicodeError):
        raise ValueError("FAILED_CLOSED_NETWORK") from None
    if re.search(r"authwall|checkpoint|captcha|challenge|sign in to linkedin", text, re.I):
        raise ValueError("FAILED_CLOSED_AUTHWALL")
    return text


class Posts(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows = []
        self.row = None
        self.depth = 0
        self.text_depth = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = dict(attrs)
        if tag == "div":
            self.depth += 1
        if a.get("data-post"):
            channel, message_id = a["data-post"].split("/")
            self.row = dict(
                channel=channel,
                message_id=int(message_id),
                published_at="",
                text="",
                external_urls=[],
            )
        if self.row is None:
            return
        if "tgme_widget_message_text" in a.get("class", "").split():
            self.text_depth = self.depth
        if tag == "br" and self.text_depth:
            self.row["text"] += "\n"
        if tag == "time":
            self.row["published_at"] = a.get("datetime", "")
        if tag == "a" and self.text_depth:
            href = a.get("href", "")
            if urlsplit(href).scheme in {"http", "https"} and urlsplit(href).hostname != "t.me":
                self.row["external_urls"].append(href)

    def handle_data(self, data: str) -> None:
        if self.row is not None and self.text_depth:
            self.row["text"] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "div":
            if self.depth == self.text_depth:
                self.text_depth = None
            self.depth -= 1
        if tag == "time" and self.row is not None:
            self.rows.append(self.row)
            self.row = None


def parse_posts(body: str, channel: str, tier: str) -> list[dict]:
    parser = Posts()
    parser.feed(body)
    rows = []
    for row in parser.rows:
        if row["channel"] != channel:
            raise ValueError("FAILED_CLOSED_SOURCE_INTEGRITY")
        date = datetime.fromisoformat(row["published_at"].replace("Z", "+00:00"))
        if date.tzinfo is None:
            raise ValueError("FAILED_CLOSED_TIMESTAMP")
        text = row["text"].strip()
        row.update(
            tier=tier,
            post_url=f"https://t.me/{channel}/{row['message_id']}",
            published_at=date.isoformat(),
            title_guess=next((line.strip() for line in text.splitlines() if line.strip()), ""),
        )
        row["is_resume"] = bool(
            re.search(
                r"#резюме|^\s*резюме\b|ищу\s+(?:работу|проект|позицию|роль)"
                r"|рассматриваю предложения|открыт[а]? к предложениям"
                r"|^\s*(?:обо мне|мой опыт|CV)\s*:|open to work",
                text,
                re.I | re.M,
            )
        )
        row["contacts"] = sorted(set(re.findall(r"@[\w]+|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", text)))
        row["matches_role_matrix"] = matches_role_matrix(text)
        salary_lines = "\n".join(
            line
            for line in text.splitlines()
            if re.search(r"₽|руб|salary|зарплат|\d\s*[kк]|тыс", line, re.I)
        )
        row.update(salary_filter(salary_lines))
        digest = (
            channel in {"it_vakansii_jobs", "hcareers_jobs", "aiproductjobs"}
            or len(set(row["external_urls"])) > 1
            or bool(re.search(r"дайджест|подборка вакансий", text, re.I))
        )
        row["evidence_type"] = (
            "DIRECT_VACANCY_POST"
            if not digest
            and row["matches_role_matrix"]
            and (row["contacts"] or row["external_urls"])
            else "DISCOVERY_DIGEST_LEAD"
        )
        foreign = re.search(r"USD|EUR|\$|€|relocat|релокац|international|зарубеж", text, re.I)
        explicit = re.search(r"(?:из|по)\s+(?:России|РФ)|remote from Russia", text, re.I)
        negated = re.search(
            r"не\s+из\s+(?:России|РФ)|из\s+(?:России|РФ)\s+не\s+рассматрива"
            r"|кроме\s+(?:России|РФ)|без\s+РФ"
            r"|\b(?:no|not in|excluding|outside)\s+Russia\b",
            text,
            re.I,
        )
        row["work_from_russia_gate"] = (
            "HOLD_WFR_VERIFY"
            if negated or ((tier == "optional" or foreign) and not explicit)
            else "RUSSIA_LOCAL_OR_UNSPECIFIED"
        )
        row.update(url=row["post_url"], title=row["title_guess"], company="", ready=False)
        rows.append(row)
    return rows


def persist(kind: str, results: list, pipeline: dict, state_dir: Path | None) -> dict:
    root = (state_dir or default_state_root()) / "jobsync"
    artifact = (
        root
        / kind
        / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8] + ".json")
    )
    result = dict(
        state="COMPLETE" if all(r["status"] == "OK" for r in results) else "DEGRADED",
        automation_mode="READ_ONLY_MONITOR",
        read_only=True,
        auto_apply=False,
        auto_send=False,
        external_writes=0,
        results=results,
        pipeline={k: v for k, v in pipeline.items() if k != "rows"},
        artifact_path=str(artifact),
    )
    atomic_json(artifact, result)
    atomic_json(root / f"{kind}_latest.json", result)
    return result


def dedup(row: dict, pipeline: dict) -> None:
    deduplicate(row, pipeline)
    for url in row.get("external_urls", []):
        probe = dict(row, url=url)
        deduplicate(probe, pipeline)
        if probe["dedup_status"] == "DUPLICATE_URL":
            row.update(
                dedup_status=probe["dedup_status"],
                matched_pipeline_ref=probe["matched_pipeline_ref"],
            )
            break


def run_telegram(args, pipeline: dict) -> dict:
    if not 1 <= args.days <= 30 or not 1 <= args.max_pages <= 5:
        raise ValueError("INVALID_BOUNDS")
    whitelist = {c: t for t, channels in TIERS.items() for c in channels}
    channels = args.channels or [
        c for c, t in whitelist.items() if args.tier == "all" or t == args.tier
    ]
    if not channels or set(channels) - whitelist.keys():
        raise ValueError("CHANNEL_NOT_ALLOWLISTED")
    results = []
    cutoff = datetime.now(UTC) - timedelta(days=args.days)
    for channel in dict.fromkeys(channels):
        rows, seen, before = [], set(), None
        status = "OK"
        try:
            for _ in range(args.max_pages):
                url = f"https://t.me/s/{channel}" + (f"?before={before}" if before else "")
                posts = parse_posts(fetch_public(url), channel, whitelist[channel])
                if not posts:
                    raise ValueError("FAILED_CLOSED_EMPTY_OR_INVALID_PREVIEW")
                fresh = [p for p in posts if p["message_id"] not in seen]
                if not fresh:
                    break
                seen.update(p["message_id"] for p in fresh)
                for post in fresh:
                    if datetime.fromisoformat(post["published_at"]) < cutoff:
                        continue
                    if post["is_resume"] or post["salary_filter_status"].startswith("EXCLUDED"):
                        continue
                    dedup(post, pipeline)
                    if not args.match_matrix_only or post["matches_role_matrix"]:
                        rows.append(post)
                before = min(seen)
                if any(datetime.fromisoformat(p["published_at"]) < cutoff for p in posts):
                    break
        except ValueError as exc:
            status = str(exc) if str(exc).startswith("FAILED_CLOSED") else "FAILED_CLOSED_PARSE"
        results.append(dict(channel=channel, status=status, vacancies=rows))
    return persist("telegram", results, pipeline, args.state_dir)
