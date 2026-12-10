"""Bounded public GET adapters; no authenticated browser or write operations."""

from __future__ import annotations

import json
import os
import re
import ssl
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

from .pipeline_readonly_slice import canonical_url
from .salary_filter import salary_filter

URLS = {
    "avito": "https://career.avito.com/sitemap-iblock-29.xml",
    "sber": "https://rabota.sber.ru/public/app-candidate-public-api-gateway/api/v1/publications?skip=0&take=50",
    "yandex": "https://yandex.ru/jobs/api/publications?page_size=50",
    "kontur": "https://kontur.ru/career/vacancies",
    "vk": "https://team.vk.company/career/api/v2/vacancies/?limit=50&offset=0",
    "yadro": "https://careers.yadro.com/api/v1/vacancies/?limit=20&offset=0",
    "habr": "https://career.habr.com/vacancies/rss?page=1&per_page=25&q=Project+Manager",
    "tbank": "https://www.tbank.ru/career/vacancies/all/moscow/",
}
ALLOWED_HOSTS = {
    "avito": ("career.avito.com",),
    "sber": ("rabota.sber.ru", "developers.sber.ru"),
    "yandex": ("yandex.ru",),
    "kontur": ("kontur.ru",),
    "vk": ("team.vk.company",),
    "yadro": ("careers.yadro.com",),
    "habr": ("career.habr.com",),
    "tbank": ("www.tbank.ru", "tbank.ru"),
}
PATTERNS = {
    "avito": r"(?:/vacancies/[^/]+/\d+/?$|/publications/[a-z0-9-]+/[0-9a-f-]{36}/?$)",
    "sber": r"(?:/kak-v-sbere/vacancies/[^/]+/?$|/search/[A-Za-z0-9_-]+/?$)",
    "yandex": r"/jobs/vacancies/(?!city_|profession_|service_)[^/]+/?$",
    "kontur": r"/career/vacancies/\d+/?$",
    "vk": r"/vacancy/\d+/?$",
    "tbank": r"/career/[^/]+/vacancy/[^/]+/[^/]+/[0-9a-f-]{36}/?$",
}
_AVITO_RELEVANT_CATS = frozenset(
    {
        "upravlenie-produktom",
        "upravlenie-proektami",
        "razrabotka",
        "analitika-dannykh",
        "data-science",
        "informatsionnaya-bezopasnost",
        "strategiya-i-m-a",
        "menedzhment",
        "biznes",
    }
)
_RU_CA_URLS = (
    "https://gu-st.ru/content/Other/doc/russian_trusted_root_ca.cer",
    "https://gu-st.ru/content/Other/doc/russian_trusted_sub_ca.cer",
)


class Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links = []
        self.href = None
        self.label = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.label = []

    def handle_data(self, data: str) -> None:
        if self.href:
            self.label.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self.href:
            self.links.append((self.href, " ".join(" ".join(self.label).split())))
            self.href = None


def _format_salary_bounds(lo: object, hi: object) -> str:
    low = int(lo) if isinstance(lo, (int, float)) and not isinstance(lo, bool) and lo > 0 else None
    high = int(hi) if isinstance(hi, (int, float)) and not isinstance(hi, bool) and hi > 0 else None
    if low and high:
        return f"от {low} до {high} ₽"
    if low:
        return f"от {low} ₽"
    if high:
        return f"до {high} ₽"
    return ""


def parse(portal: str, body: str) -> list[dict]:
    records = []
    if is_challenge(body):
        raise ValueError("CHALLENGE")
    is_json_body = portal in ("sber", "yandex", "vk") and body.lstrip().startswith("{")
    is_avito_sitemap = portal == "avito" and "<urlset" in body
    if (
        portal in PATTERNS
        and not is_json_body
        and not is_avito_sitemap
        and not re.search(r"<html\b|<!doctype\b|<a\s", body, re.I)
    ):
        raise ValueError("INVALID_HTML_STRUCTURE")
    if portal == "yadro":
        payload = json.loads(body)
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("results"), list)
            or type(payload.get("count")) is not int
        ):
            raise ValueError("INVALID_YADRO_STRUCTURE")
        for row in payload["results"]:
            records.append(
                (
                    str(row["id"]),
                    row["title"],
                    "https://careers.yadro.com/vacancies/" + row["slug"],
                    str(row.get("salary") or ""),
                )
            )
    elif portal == "sber" and is_json_body:
        payload = json.loads(body)
        data = payload.get("data") if isinstance(payload, dict) else None
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("vacancies"), list)
            or type(data.get("total")) is not int
        ):
            raise ValueError("INVALID_SBER_STRUCTURE")
        for row in data["vacancies"]:
            if not isinstance(row, dict):
                continue
            vid = row.get("internalId") or row.get("requisitionId")
            title = str(row.get("title") or "").strip()
            if vid and title:
                records.append(
                    (
                        str(vid),
                        title,
                        f"https://rabota.sber.ru/search/{vid}",
                        _format_salary_bounds(row.get("salary_min"), row.get("salary_max")),
                    )
                )
    elif portal == "vk" and is_json_body:
        payload = json.loads(body)
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("results"), list)
            or type(payload.get("count")) is not int
        ):
            raise ValueError("INVALID_VK_STRUCTURE")
        for row in payload["results"]:
            if not isinstance(row, dict):
                continue
            vid = row.get("id")
            title = str(row.get("title") or "").strip()
            if vid is not None and title:
                records.append((str(vid), title, f"https://team.vk.company/vacancy/{vid}/", ""))
    elif portal == "yandex" and is_json_body:
        payload = json.loads(body)
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("results"), list)
            or type(payload.get("count")) is not int
        ):
            raise ValueError("INVALID_YANDEX_STRUCTURE")
        for row in payload["results"]:
            if not isinstance(row, dict):
                continue
            slug = str(row.get("publication_slug_url") or "").strip()
            vac = row.get("vacancy") if isinstance(row.get("vacancy"), dict) else {}
            title = str(row.get("title") or vac.get("title") or "").strip()
            if slug and title:
                records.append(
                    (
                        str(row.get("id") or slug),
                        title,
                        f"https://yandex.ru/jobs/vacancies/{slug}",
                        "",
                    )
                )
    elif portal == "avito" and is_avito_sitemap:
        root = ET.fromstring(body)
        for loc in root.iter():
            if not loc.tag.endswith("loc") or not loc.text:
                continue
            url = loc.text.strip()
            parts = urlsplit(url)
            if (
                parts.scheme == "https"
                and parts.hostname in ALLOWED_HOSTS["avito"]
                and re.fullmatch(PATTERNS["avito"], parts.path)
            ):
                segs = parts.path.strip("/").split("/")
                records.append((segs[-1], segs[1] if len(segs) > 2 else segs[-1], url, ""))
    elif portal == "habr":
        root = ET.fromstring(body)
        if root.tag != "rss" or root.find("channel") is None:
            raise ValueError("INVALID_RSS_STRUCTURE")
        for item in root.findall("./channel/item"):
            title, url = item.findtext("title", ""), item.findtext("link", "")
            description = item.findtext("description", "")
            # Salary only: avoid interpreting years/IDs in free-form descriptions.
            salary = " ".join(
                re.findall(
                    r"(?:от |до )?\d[\d \xa0–—\-]*\s*(?:₽|руб\.?|RUB)(?:[^<\n]{0,30})",
                    title + " " + description,
                    re.I,
                )
            )
            records.append((urlsplit(url).path.strip("/").split("/")[-1], title, url, salary))
    else:
        base_url = (
            "https://career.avito.com/vacancies/"
            if portal == "avito"
            else "https://developers.sber.ru/kak-v-sbere/vacancies"
            if portal == "sber"
            else "https://yandex.ru/jobs/vacancies"
            if portal == "yandex"
            else "https://team.vk.company/vacancy/"
            if portal == "vk"
            else URLS[portal]
        )
        parser = Links()
        parser.feed(body)
        for href, title in parser.links:
            url = urljoin(base_url, href)
            if (
                urlsplit(url).hostname in ALLOWED_HOSTS[portal]
                and re.fullmatch(PATTERNS[portal], urlsplit(url).path)
                and title
            ):
                segs = urlsplit(url).path.strip("/").split("/")
                effective_title = (
                    segs[-2].replace("-", " ")
                    if portal == "tbank"
                    and len(segs) >= 2
                    and title.casefold() in ("откликнуться", "подробнее")
                    else title
                )
                records.append((segs[-1], effective_title, url, ""))
        if portal == "sber":
            for script in re.findall(
                r'<script[^>]*id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', body, re.S
            ):

                def walk(value: object) -> None:
                    if isinstance(value, dict):
                        title = value.get("title") or value.get("name")
                        slug = value.get("slug")
                        if title and slug and ("vacanc" in str(value).lower()):
                            records.append(
                                (
                                    str(value.get("id", slug)),
                                    str(title),
                                    base_url + "/" + str(slug),
                                    "",
                                )
                            )
                        for child in value.values():
                            walk(child)
                    elif isinstance(value, list):
                        for child in value:
                            walk(child)

                walk(json.loads(script))
    now = datetime.now(UTC).isoformat()
    unique = {}
    for external_id, title, url, salary in records:
        parts = urlsplit(url)
        expected_path = PATTERNS.get(portal, r"/vacancies/[^/]+/?$")
        if (
            title
            and parts.scheme == "https"
            and parts.hostname in ALLOWED_HOSTS[portal]
            and re.fullmatch(expected_path, parts.path)
        ):
            unique[url] = dict(
                portal_id=portal,
                source_name=portal,
                external_id=external_id,
                title=title,
                url=url,
                company="" if portal == "habr" else portal,
                salary_text=salary,
                fetched_at=now,
                dedup_status="UNKNOWN_NO_PIPELINE_SNAPSHOT",
                matched_pipeline_ref=None,
                **salary_filter(salary),
            )
    return list(unique.values())


def is_challenge(body: str) -> bool:
    """Detect challenge content even when a plausible vacancy link is present."""
    return bool(
        re.search(
            r"cf-chl-|challenge-platform|<title[^>]*>\s*(?:access denied|captcha|just a moment)"
            r"|verify you are human|smartcaptcha|вы не робот|доступ ограничен"
            r"|ddos-guard|qrator|g-recaptcha",
            body,
            re.I,
        )
    )


def _to_pem(raw: bytes) -> bytes:
    if b"-----BEGIN CERTIFICATE-----" in raw:
        return raw.strip() + b"\n"
    return ssl.DER_cert_to_PEM_cert(raw).encode("ascii")


def _tbank_ssl_context() -> ssl.SSLContext:
    """Return TLS context with system CAs + official Mincifry Russian Trusted Root CA."""
    override = os.environ.get("JOB_SEARCH_OS_RU_CA_BUNDLE")
    if override and Path(override).is_file():
        return ssl.create_default_context(cafile=override)
    state_base = Path(
        os.environ.get("JOB_SEARCH_OS_STATE_DIR")
        or Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
        / "job-search-os"
    ).expanduser()
    bundle = state_base / "jobsync" / "certs" / "russian_trusted_bundle.pem"
    if not bundle.is_file():
        sys_ca_path = Path("/etc/ssl/certs/ca-certificates.crt")
        sys_ca = sys_ca_path.read_bytes() if sys_ca_path.is_file() else b""
        certs = [sys_ca]
        for ca_url in _RU_CA_URLS:
            with urllib.request.urlopen(ca_url, timeout=15) as resp:
                certs.append(_to_pem(resp.read(65536)))
        bundle.parent.mkdir(parents=True, exist_ok=True)
        tmp = bundle.with_suffix(".tmp")
        tmp.write_bytes(b"\n".join(c for c in certs if c) + b"\n")
        os.replace(tmp, bundle)
    return ssl.create_default_context(cafile=str(bundle))


def _extract_meta_title(html: str, prefer_h1: bool = False) -> str:
    if prefer_h1:
        m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S | re.I)
        if m_h1:
            text = " ".join(
                unescape(re.sub(r"<[^>]+>", " ", m_h1.group(1))).replace("\xa0", " ").split()
            )
            if text:
                return text
    m_og = re.search(
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', html, re.I
    )
    if m_og:
        text = " ".join(unescape(m_og.group(1)).replace("\xa0", " ").split())
        if text:
            return text
    return ""


def fetch(url: str) -> str:
    request = urllib.request.Request(
        url, headers={"User-Agent": "JobSearchOS-VPS-ReadOnly-Monitor/1.0"}
    )
    host = urlsplit(url).hostname or ""
    ctx = _tbank_ssl_context() if host in ("www.tbank.ru", "tbank.ru") else None
    with urllib.request.urlopen(request, timeout=15, context=ctx) as response:
        if urlsplit(response.geturl()).hostname != urlsplit(url).hostname:
            raise ValueError("UNEXPECTED_RESPONSE_HOST")
        if (
            urlsplit(url).hostname == "careers.yadro.com"
            and response.headers.get_content_type() != "application/json"
        ):
            raise ValueError("INVALID_JSON_CONTENT_TYPE")
        data = response.read(8_000_001)
        if len(data) > 8_000_000:
            raise ValueError("RESPONSE_TOO_LARGE")
        return data.decode("utf-8")


DEFAULT_QUERY_MATRIX = (
    "Project Manager",
    "IT Project Manager",
    "Technical Project Manager",
    "Руководитель IT-проектов",
    "Руководитель проектов",
    "Delivery Manager",
    "IT Delivery Manager",
    "Delivery Lead",
    "Implementation Manager",
    "Руководитель проектов внедрения",
    "Менеджер проектов внедрения",
)


def matches_role_matrix(title: str) -> bool:
    text = title.casefold()
    noise = (
        r"courier|warehouse|last.mile|first.mile|fleet|logistic|transport operations"
        r"|курьер|склад|логист|1[сc]|crm|support|поддержк|presale|sales|продаж|growth"
    )
    role = (
        r"project.*manager|delivery.*(?:manager|lead)"
        r"|engineering delivery|implementation.*manager|integration.*manager"
        r"|(?:руководитель|менеджер).*(?:проект|внедрен|интеграц)"
        r"|технический\s+менеджер"
    )
    return bool(re.search(role, text) and not re.search(noise, text))


def portal_result(
    portal: str, rows: list[dict], status: str, reason: str, pages: int, queries: list[dict]
) -> dict:
    for row in rows:
        row["url"] = canonical_url(row["url"])
        row["matches_role_matrix"] = matches_role_matrix(row["title"])
    excluded = sum(r["salary_filter_status"] == "EXCLUDED_BELOW_SALARY_FLOOR" for r in rows)
    return dict(
        portal_id=portal,
        status=status,
        exhaustion_reason=reason,
        pages_fetched=pages,
        queries_run=len(queries),
        query_results=queries,
        parsed_count=len(rows),
        parsed_unique_count=len(rows),
        matrix_relevant_count=sum(r["matches_role_matrix"] for r in rows),
        filtered_count=excluded,
        salary_excluded_count=excluded,
        recommended_transport="BROWSER_CONNECTOR_IMPORT"
        if portal == "kontur" or status != "OK" or reason == "REPEATED_PAGE_SSR_BOUNDARY"
        else None,
        vacancies=rows,
    )


def _safe_next_url(current_url: str, raw_next: str) -> str:
    candidate = urljoin(current_url, raw_next)
    parts = urlsplit(candidate)
    cur_parts = urlsplit(current_url)
    # Public APIs occasionally emit same-host http next links; upgrade before GET.
    if parts.scheme == "http" and parts.hostname == cur_parts.hostname:
        candidate = "https:" + candidate[5:]
        parts = urlsplit(candidate)
    if (
        parts.scheme != "https"
        or parts.hostname != cur_parts.hostname
        or parts.username
        or parts.password
        or parts.port
    ):
        raise ValueError("UNSAFE_NEXT_URL")
    if cur_parts.hostname == "yandex.ru" and parts.path == "/jobs/api/jobs/publications":
        candidate = candidate.replace("/jobs/api/jobs/publications", "/jobs/api/publications", 1)
        parts = urlsplit(candidate)
    if parts.path != cur_parts.path:
        raise ValueError("UNSAFE_NEXT_URL")
    return candidate


def sweep_portal(
    portal: str, max_pages: int = 1, *, mode: str = "exhaust", queries: list[str] | None = None
) -> dict:
    if portal not in URLS or not 1 <= max_pages <= 50 or mode not in ("smoke", "exhaust"):
        raise ValueError("INVALID_BOUNDED_REQUEST")
    selected = list(queries or DEFAULT_QUERY_MATRIX)
    if mode == "smoke":
        selected = selected[:1]
        max_pages = 1
    if portal not in ("habr", "yandex", "sber") or (
        portal == "yandex" and queries is None and mode == "exhaust"
    ):
        selected = [""]
    vacancies = {}
    ids = set()
    status, reason, pages = "OK", "SAFETY_CAP_REACHED", 0
    query_results = []
    try:
        for query in selected:
            seen = set()
            seen_ids = set()
            query_result = dict(query=query, exhaustion_reason="SAFETY_CAP_REACHED")
            query_results.append(query_result)
            next_url = None
            reason = "SAFETY_CAP_REACHED"
            for page in range(1, max_pages + 1):
                url = URLS[portal]
                if portal == "yadro":
                    url = next_url or url.replace("limit=20", "limit=50")
                elif portal == "vk":
                    url = next_url or url
                elif portal == "sber":
                    url = (
                        url.split("?")[0]
                        + "?"
                        + urlencode({"skip": (page - 1) * 50, "take": 50, "searchString": query})
                    )
                elif portal == "yandex":
                    params = {"page_size": 50}
                    if query:
                        params["text"] = query
                    url = next_url or (url.split("?")[0] + "?" + urlencode(params))
                elif portal == "habr":
                    url = (
                        url.split("?")[0]
                        + "?"
                        + urlencode({"q": query, "page": page, "per_page": 25})
                    )
                elif page > 1:
                    url += f"?page={page}"
                pages += 1
                body = fetch(url)
                rows = parse(portal, body)
                if not rows:
                    reason = "EMPTY_PAGE"
                    if portal == "kontur" or (
                        portal in ("avito", "sber")
                        and not body.lstrip().startswith("{")
                        and "<urlset" not in body
                    ):
                        status = "PARSE_DRIFT_NO_VACANCIES"
                    break
                if portal == "avito" and "<urlset" in body:
                    filtered = [r for r in rows if r["title"] in _AVITO_RELEVANT_CATS] or rows
                    cap = 5 if mode == "smoke" else min(len(filtered), max_pages * 10)
                    enriched = []
                    for row in filtered[:cap]:
                        detail_html = fetch(row["url"])
                        if is_challenge(detail_html):
                            raise ValueError("CHALLENGE")
                        real_title = _extract_meta_title(detail_html, prefer_h1=False)
                        if real_title:
                            row = dict(row, title=real_title)
                        enriched.append(row)
                    for row in enriched:
                        key = canonical_url(row["url"])
                        identity = row["external_id"]
                        if key not in vacancies and identity not in ids:
                            vacancies[key] = row
                            ids.add(identity)
                    reason = "EXHAUSTED_SITEMAP" if cap >= len(filtered) else "SAFETY_CAP_REACHED"
                    break
                if portal == "tbank":
                    for row in rows:
                        if "/career/it/vacancy/" in row["url"] or re.search(
                            r"project|delivery|proekt|implementation|manager|lead|rukovoditel|menedzher",
                            row["title"],
                            re.I,
                        ):
                            detail_html = fetch(row["url"])
                            if is_challenge(detail_html):
                                raise ValueError("CHALLENGE")
                            real_title = _extract_meta_title(detail_html, prefer_h1=True)
                            if real_title:
                                row["title"] = real_title
                keys = {canonical_url(r["url"]) for r in rows}
                page_ids = {r["external_id"] for r in rows}
                if not keys - seen or not page_ids - seen_ids:
                    reason = "REPEATED_PAGE_SSR_BOUNDARY"
                    break
                seen.update(keys)
                seen_ids.update(page_ids)
                for row in rows:
                    key = canonical_url(row["url"])
                    identity = row["external_id"]
                    if key not in vacancies and identity not in ids:
                        vacancies[key] = row
                        ids.add(identity)
                if body.lstrip().startswith("{"):
                    payload = json.loads(body)
                    if portal == "sber":
                        total = payload["data"]["total"]
                        if len(seen) >= total or (page * 50) >= total:
                            reason = "EXHAUSTED_COUNT"
                            break
                    elif portal in ("yadro", "vk", "yandex"):
                        total = payload["count"]
                        if len(seen) >= total:
                            reason = "EXHAUSTED_COUNT"
                            break
                        if "next" in payload and not payload["next"]:
                            reason = "EXHAUSTED_NEXT_NULL"
                            break
                        raw_next = payload.get("next")
                        if not raw_next and portal in ("yadro", "vk"):
                            raw_next = f"?limit=50&offset={page * 50}"
                        if not raw_next:
                            reason = "EXHAUSTED_NEXT_NULL"
                            break
                        next_url = _safe_next_url(url, raw_next)
            query_result["exhaustion_reason"] = reason
    except urllib.error.HTTPError as error:
        status = f"FAILED_CLOSED_HTTP_{error.code}"
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError) as error:
        status = (
            "FAILED_CLOSED_CHALLENGE" if str(error) == "CHALLENGE" else "FAILED_CLOSED_SOURCE_ERROR"
        )
    if status != "OK":
        reason = status
        if query_results:
            query_results[-1]["exhaustion_reason"] = status
    elif any(q["exhaustion_reason"] == "SAFETY_CAP_REACHED" for q in query_results):
        reason = "SAFETY_CAP_REACHED"
    return portal_result(
        portal,
        list(vacancies.values()) if status == "OK" else [],
        status,
        reason,
        pages,
        query_results,
    )
