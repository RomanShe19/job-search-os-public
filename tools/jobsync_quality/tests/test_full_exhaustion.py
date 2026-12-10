import json
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from jobsync_quality import linux_portal_adapters as a
from jobsync_quality.linux_sweep import import_browser, run_sweep


def test_yadro_next_and_count(monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        n = len(calls)
        return json.dumps(
            dict(
                count=3,
                next=None if n == 3 else f"?limit=50&offset={n * 50}",
                results=[dict(id=n, title="Project Manager", slug=f"p{n}")],
            )
        )

    monkeypatch.setattr(a, "fetch", fetch)
    result = a.sweep_portal("yadro", 10)
    assert result["pages_fetched"] == result["parsed_unique_count"] == 3
    assert result["exhaustion_reason"] == "EXHAUSTED_COUNT"
    assert "limit=50" in calls[0]


def test_query_dedup_is_global_but_stop_is_per_query(monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        query = parse_qs(urlsplit(url).query)
        page = int(query.get("page", ["1"])[0])
        text = query["text"][0]
        return json.dumps(
            dict(
                count=100,
                next="/jobs/api/publications?" + urlencode(dict(text=text, page=page + 1)),
                results=[dict(id=page, publication_slug_url=f"p{page}", title="Delivery Manager")],
            )
        )

    monkeypatch.setattr(a, "fetch", fetch)
    result = a.sweep_portal("yandex", 2, queries=["Project Manager", "Delivery Manager"])
    assert len(calls) == 4
    assert result["parsed_unique_count"] == 2
    assert result["queries_run"] == 2
    assert result["exhaustion_reason"] == "SAFETY_CAP_REACHED"


def test_repeated_page(monkeypatch):
    monkeypatch.setattr(a, "fetch", lambda url: '<a href="/vacancy/123/">Project Manager</a>')
    result = a.sweep_portal("vk", 10)
    assert result["pages_fetched"] == 2
    assert result["exhaustion_reason"] == "REPEATED_PAGE_SSR_BOUNDARY"
    assert result["recommended_transport"] == "BROWSER_CONNECTOR_IMPORT"


@pytest.mark.parametrize(
    "title,match",
    [
        ("Project Manager", True),
        ("Delivery Lead", True),
        ("Руководитель проектов внедрения", True),
        ("Warehouse Delivery Manager", False),
        ("Project Manager 1C", False),
        ("Support Project Manager", False),
    ],
)
def test_matrix(title, match):
    assert a.matches_role_matrix(title) == match


def test_import_shared_pipeline(tmp_path):
    path = tmp_path / "capture.json"
    path.write_text(
        json.dumps(
            [
                dict(
                    portal_id="avito",
                    title="Project Manager",
                    company="Avito",
                    url="https://career.avito.com/vacancies/test/123/?utm_source=x",
                    salary_text="до 100 000 ₽",
                )
            ]
        )
    )
    result = run_sweep([], 1, dict(state="LOADED", rows=[]), tmp_path, browser_import=path)
    row = result["results"][0]
    assert row["new_vs_pipeline_count"] == row["salary_excluded_count"] == 1
    assert row["pages_fetched"] == 0
    assert row["vacancies"][0]["url"].endswith("/123")


@pytest.mark.parametrize(
    "portal,url,reason",
    [
        ("hh", "https://hh.ru/vacancy/1", "HH_TRANSPORT_LOCK_FORBIDDEN"),
        ("avito", "https://foo.hh.ru/vacancy/1", "HH_TRANSPORT_LOCK_FORBIDDEN"),
        ("unknown", "https://example.com/v", "INVALID_BROWSER_SCHEMA"),
        ("avito", "https://example.com/v", "INVALID_BROWSER_SCHEMA"),
    ],
)
def test_import_rejects(tmp_path, portal, url, reason):
    path = tmp_path / "capture.json"
    path.write_text(json.dumps([dict(portal_id=portal, title="X", company="Y", url=url)]))
    with pytest.raises(ValueError, match=reason):
        import_browser(path)


def test_next_cannot_escape_host(monkeypatch):
    monkeypatch.setattr(
        a,
        "fetch",
        lambda url: json.dumps(
            dict(
                count=5, next="https://hh.ru/vacancies/", results=[dict(id=1, title="X", slug="x")]
            )
        ),
    )
    result = a.sweep_portal("yadro", 10)
    assert result["status"] == "FAILED_CLOSED_SOURCE_ERROR"
    assert result["vacancies"] == []


def test_smoke_is_one_query_one_page(monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        return '<a href="/jobs/vacancies/a">Project Manager</a>'

    monkeypatch.setattr(a, "fetch", fetch)
    result = a.sweep_portal("yandex", 10, mode="smoke")
    assert len(calls) == result["queries_run"] == 1


def test_yadro_explicit_null_stops(monkeypatch):
    monkeypatch.setattr(
        a,
        "fetch",
        lambda url: json.dumps(
            dict(count=20, next=None, results=[dict(id=1, title="X", slug="x")])
        ),
    )
    assert a.sweep_portal("yadro", 10)["exhaustion_reason"] == "EXHAUSTED_NEXT_NULL"


def test_empty_page_stops(monkeypatch):
    monkeypatch.setattr(a, "fetch", lambda url: "<html></html>")
    result = a.sweep_portal("vk", 10)
    assert result["pages_fetched"] == 1
    assert result["exhaustion_reason"] == "EMPTY_PAGE"


def test_import_unknown_fields_rejected(tmp_path):
    path = tmp_path / "capture.json"
    path.write_text(
        json.dumps(
            [
                dict(
                    portal_id="avito",
                    title="X",
                    company="Y",
                    url="https://career.avito.com/vacancies/a/1",
                    cookies="forbidden",
                )
            ]
        )
    )
    with pytest.raises(ValueError, match="INVALID_BROWSER_SCHEMA"):
        import_browser(path)


def test_yadro_http_next_upgraded_before_fetch(monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        n = len(calls)
        return json.dumps(
            dict(
                count=2,
                next="http://careers.yadro.com/api/v1/vacancies/?limit=50&offset=50",
                results=[dict(id=n, title="Project Manager", slug=f"p{n}")],
            )
        )

    monkeypatch.setattr(a, "fetch", fetch)
    assert a.sweep_portal("yadro", 10)["parsed_unique_count"] == 2
    assert calls[1].startswith("https:")


def test_sber_json_api_exhaustion_and_salary(monkeypatch):
    pages = [
        json.dumps(
            dict(
                data=dict(
                    total=2,
                    vacancies=[
                        dict(
                            internalId=101,
                            title="Senior Project Manager",
                            salary_min=200000,
                            salary_max=250000,
                        ),
                        dict(
                            internalId=102,
                            title="Junior Delivery Manager",
                            salary_min=90000,
                            salary_max=120000,
                        ),
                    ],
                ),
                success=True,
            )
        )
    ]
    monkeypatch.setattr(a, "fetch", lambda url: pages[0])
    res = a.sweep_portal("sber", 5, queries=["Project Manager"])
    assert res["status"] == "OK"
    assert res["exhaustion_reason"] == "EXHAUSTED_COUNT"
    assert res["parsed_unique_count"] == 2
    assert res["matrix_relevant_count"] == 2
    assert res["salary_excluded_count"] == 1
    assert res["recommended_transport"] is None


def test_vk_json_v2_http_next_upgrade_and_exhaustion(monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        n = len(calls)
        return json.dumps(
            dict(
                count=2,
                next="http://team.vk.company/career/api/v2/vacancies/?limit=50&offset=50"
                if n == 1
                else None,
                results=[dict(id=500 + n, title="IT Project Manager")],
            )
        )

    monkeypatch.setattr(a, "fetch", fetch)
    res = a.sweep_portal("vk", 5)
    assert res["status"] == "OK"
    assert res["exhaustion_reason"] == "EXHAUSTED_COUNT"
    assert res["parsed_unique_count"] == 2
    assert calls[1].startswith("https://team.vk.company/")
    assert res["recommended_transport"] is None


def test_yandex_json_api_next_normalization_and_exhaustion(monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        n = len(calls)
        return json.dumps(
            dict(
                count=2,
                next="/jobs/api/jobs/publications?cursor=abc" if n == 1 else None,
                results=[
                    dict(id=n, publication_slug_url=f"pm-{n}", title="Technical Project Manager")
                ],
            )
        )

    monkeypatch.setattr(a, "fetch", fetch)
    res = a.sweep_portal("yandex", 5, queries=["Project Manager"])
    assert res["status"] == "OK"
    assert res["exhaustion_reason"] == "EXHAUSTED_COUNT"
    assert res["parsed_unique_count"] == 2
    assert calls[1] == "https://yandex.ru/jobs/api/publications?cursor=abc"
    assert res["recommended_transport"] is None


def test_yandex_exhaust_sweeps_full_catalog_and_matches_implementation_roles(monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        return json.dumps(
            dict(
                count=1,
                next=None,
                results=[
                    dict(
                        id=49405,
                        publication_slug_url="tehnicheskiy-menedzher-po-vnedreniyu-ai-v-finteh-49405",
                        title="Технический менеджер по внедрению AI в Финтех",
                    )
                ],
            )
        )

    monkeypatch.setattr(a, "fetch", fetch)
    res = a.sweep_portal("yandex", 5, mode="exhaust")
    assert res["status"] == "OK"
    assert calls == ["https://yandex.ru/jobs/api/publications?page_size=50"]
    assert res["parsed_unique_count"] == 1
    assert res["matrix_relevant_count"] == 1


def test_avito_sitemap_exhaustion_and_og_title(monkeypatch):
    sitemap = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>https://career.avito.com/publications/upravlenie-produktom/56ce109c-b840-476c-bfe4-0345c5c89b31/</loc></url>"
        "<url><loc>https://career.avito.com/publications/prodazhi/69f0d1c6-bdcc-411f-a4b2-3e58be437712/</loc></url>"
        "</urlset>"
    )
    detail = (
        '<html><head><meta property="og:title" '
        'content="Ведущий менеджер по управлению проектами"></head></html>'
    )
    monkeypatch.setattr(a, "fetch", lambda url: sitemap if "sitemap" in url else detail)
    res = a.sweep_portal("avito", 5)
    assert res["status"] == "OK"
    assert res["exhaustion_reason"] == "EXHAUSTED_SITEMAP"
    assert res["parsed_unique_count"] == 1
    assert res["matrix_relevant_count"] == 1
    assert res["recommended_transport"] is None


def test_tbank_ssr_and_h1_title_enrichment(monkeypatch):
    listing = (
        '<html><a href="/career/it/vacancy/moscow/rukovoditel-proektov/'
        'fc7fe83a-eb5f-4a8f-9d8d-fea26ff56397/">'
        "Откликнуться</a></html>"
    )
    detail = "<html><h1>Руководитель проектов в&nbsp;команду</h1></html>"
    monkeypatch.setattr(a, "fetch", lambda url: listing if "vacancies/all" in url else detail)
    res = a.sweep_portal("tbank", 2)
    assert res["status"] == "OK"
    assert res["parsed_unique_count"] == 1
    assert res["matrix_relevant_count"] == 1
    assert res["vacancies"][0]["title"] == "Руководитель проектов в команду"
