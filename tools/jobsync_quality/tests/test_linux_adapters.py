import json
from urllib.error import HTTPError

import pytest

from jobsync_quality import linux_portal_adapters as adapters
from jobsync_quality.linux_sweep import default_state_root, run_sweep
from jobsync_quality.pipeline_readonly_slice import deduplicate, load_pipeline
from jobsync_quality.salary_filter import salary_filter


@pytest.mark.parametrize(
    "text,status",
    [
        ("от 150 000 ₽", "PASS_SALARY_MEETS_FLOOR"),
        ("180 000 - 250 000 руб.", "PASS_SALARY_MEETS_FLOOR"),
        ("до 120 000 ₽", "EXCLUDED_BELOW_SALARY_FLOOR"),
        ("150 000 gross", "EXCLUDED_BELOW_SALARY_FLOOR"),
        ("200k", "PASS_SALARY_MEETS_FLOOR"),
        ("5000 USD", "PASS_SALARY_UNSPECIFIED"),
        ("", "PASS_SALARY_UNSPECIFIED"),
    ],
)
def test_salary(text, status):
    assert salary_filter(text)["salary_filter_status"] == status


def test_state(monkeypatch, tmp_path):
    monkeypatch.setenv("JOB_SEARCH_OS_STATE_DIR", str(tmp_path))
    assert default_state_root() == tmp_path
    monkeypatch.delenv("JOB_SEARCH_OS_STATE_DIR")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert default_state_root() == tmp_path / "job-search-os"


def test_challenge_and_benign_script(monkeypatch):
    monkeypatch.setattr(
        adapters,
        "fetch",
        lambda url: '<script src="captchaSDK/loader"></script><a href="/vacancy/123/">Manager</a>',
    )
    assert adapters.sweep_portal("vk")["parsed_count"] == 1
    monkeypatch.setattr(adapters, "fetch", lambda url: "<title>Captcha</title>")
    assert adapters.sweep_portal("vk")["status"] == "FAILED_CLOSED_CHALLENGE"


def test_http_and_parse_failure(monkeypatch):
    def forbidden(url):
        raise HTTPError(url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(adapters, "fetch", forbidden)
    assert adapters.sweep_portal("kontur")["status"] == "FAILED_CLOSED_HTTP_403"
    monkeypatch.setattr(adapters, "fetch", lambda url: "<html></html>")
    assert adapters.sweep_portal("avito")["status"] == "PARSE_DRIFT_NO_VACANCIES"


def test_snapshot_and_persistence(tmp_path, monkeypatch):
    path = tmp_path / "pipeline.json"
    path.write_text(json.dumps([{"url": "https://x/a/?utm_source=1", "stage": "APPLIED"}]))
    pipeline = load_pipeline(path)
    vacancy = {"url": "https://x/a", "company": "X", "title": "Y"}
    deduplicate(vacancy, pipeline)
    assert vacancy["dedup_status"] == "DUPLICATE_URL"
    assert pipeline["conversion_summary"]["applied_percent"] == 100
    monkeypatch.setattr(
        adapters,
        "fetch",
        lambda url: json.dumps(
            {"count": 1, "results": [{"id": 1, "title": "Manager", "slug": "manager"}]}
        ),
    )
    result = run_sweep(["yadro"], 1, pipeline, tmp_path)
    assert json.loads((tmp_path / "jobsync/latest_summary.json").read_text()) == result
    assert load_pipeline()["state"] == "NOT_LOADED"


def test_dry_run_never_loads_pipeline_or_fetches(tmp_path, monkeypatch, capsys):
    from jobsync_quality import vps_control_surface as surface

    def forbidden(*args, **kwargs):
        pytest.fail("dry-run must be offline and write-free")

    monkeypatch.setattr(surface, "load_pipeline", forbidden)
    monkeypatch.setattr(adapters, "fetch", forbidden)
    assert (
        surface.main(
            [
                "sweep",
                "--portals",
                "habr",
                "--dry-run",
                "--live-pipeline",
                "--max-pages",
                "3",
                "--state-dir",
                str(tmp_path),
                "--json",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["steps"][0]["max_catalog_pages"] == 3
    assert result["network_calls"] == result["external_writes"] == 0
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "portal,path",
    [
        ("avito", "/vacancies/manager/123/"),
        ("sber", "/kak-v-sbere/vacancies/manager"),
        ("yandex", "/jobs/vacancies/manager-123"),
        ("kontur", "/career/vacancies/123"),
        ("vk", "/vacancy/123/"),
    ],
)
def test_catalog_links(portal, path):
    rows = adapters.parse(portal, f'<a href="{path}"><span>Manager</span></a>')
    assert len(rows) == 1
    assert rows[0]["title"] == "Manager"


def test_navigation_excluded():
    assert adapters.parse("yandex", '<a href="/jobs/vacancies/city_moscow">Moscow</a>') == []


@pytest.mark.parametrize(
    "text,low,high,status",
    [
        ("от 100 000 ₽", 100000, None, "PASS_SALARY_OVERLAPS_FLOOR"),
        ("до 200 000 ₽", None, 200000, "PASS_SALARY_OVERLAPS_FLOOR"),
        ("до 149 999 ₽", None, 149999, "EXCLUDED_BELOW_SALARY_FLOOR"),
        ("от 150 000 ₽", 150000, None, "PASS_SALARY_MEETS_FLOOR"),
        ("100 000 - 200 000 ₽", 100000, 200000, "PASS_SALARY_OVERLAPS_FLOOR"),
        ("от 100 000 до 140 000 ₽", 100000, 140000, "EXCLUDED_BELOW_SALARY_FLOOR"),
        ("150 000 - 220 000 ₽", 150000, 220000, "PASS_SALARY_MEETS_FLOOR"),
        ("130 000 ₽", 130000, 130000, "EXCLUDED_BELOW_SALARY_FLOOR"),
        ("180 000 ₽ на руки", 180000, 180000, "PASS_SALARY_MEETS_FLOOR"),
        ("150 тыс. ₽", 150000, 150000, "PASS_SALARY_MEETS_FLOOR"),
        ("от 180 тыс.", 180000, None, "PASS_SALARY_MEETS_FLOOR"),
        ("150 тыс", 150000, 150000, "PASS_SALARY_MEETS_FLOOR"),
        ("150k", 150000, 150000, "PASS_SALARY_MEETS_FLOOR"),
        ("150к", 150000, 150000, "PASS_SALARY_MEETS_FLOOR"),
        ("172 414 ₽ до вычета налогов", 150000, 150000, "PASS_SALARY_MEETS_FLOOR"),
        ("170 000 ₽ до вычета налогов", 147900, 147900, "EXCLUDED_BELOW_SALARY_FLOOR"),
    ],
)
def test_explicit_salary_bounds(text, low, high, status):
    assert salary_filter(text) == dict(
        salary_min_net_rub=low, salary_max_net_rub=high, salary_filter_status=status
    )


@pytest.mark.parametrize(
    "marker",
    [
        "подтвердите, что вы не робот",
        "вы не робот",
        "доступ ограничен",
        "ddos-guard",
        "qrator",
        "smartcaptcha",
        "cf-chl-",
        "challenge-platform",
        "<title>access denied</title>",
        "<title>captcha</title>",
        "<title>Just a moment...</title>",
        "verify you are human",
        '<form><div class="g-recaptcha"></div>',
    ],
)
def test_challenge_with_valid_link_fails_closed(marker, monkeypatch):
    monkeypatch.setattr(
        adapters, "fetch", lambda url: marker + '<a href="/vacancy/123/">Manager</a>'
    )
    result = adapters.sweep_portal("vk")
    assert result["status"] == "FAILED_CLOSED_CHALLENGE"
    assert result["vacancies"] == []


@pytest.mark.parametrize(
    "portal,body",
    [
        ("yadro", "{"),
        ("yadro", "[]"),
        ("yadro", '{"results":[],"count":"1"}'),
        ("yadro", '{"results":{},"count":1}'),
        ("yadro", '{"results":[]}'),
        ("habr", "<html><item><title>X</title></item></html>"),
        ("habr", "<rss><item/></rss>"),
        ("vk", "plain text"),
    ],
)
def test_invalid_response_structure(portal, body, monkeypatch):
    monkeypatch.setattr(adapters, "fetch", lambda url: body)
    result = adapters.sweep_portal(portal)
    assert result["status"] == "FAILED_CLOSED_SOURCE_ERROR"
    assert result["vacancies"] == []


def test_canonical_identity_and_tracking():
    from jobsync_quality.pipeline_readonly_slice import canonical_url

    assert canonical_url("http://example.com:80/v/1/?utm_source=x") == canonical_url(
        "https://EXAMPLE.COM:443/v/1"
    )
    assert canonical_url("https://example.com:80/job?id=1") != canonical_url(
        "https://example.com/job?id=1"
    )
    assert canonical_url("http://example.com:443/job?id=1") != canonical_url(
        "https://example.com/job?id=1"
    )
    assert canonical_url("https://x/v?id=1") != canonical_url("https://x/v?id=2")
    assert canonical_url("https://x/v?b=2&id=1&ref=x") == "https://x/v?b=2&id=1"
    assert canonical_url("https://x/v?id=1&b=2") == "https://x/v?b=2&id=1"


def test_invalid_snapshot_schema_is_unknown(tmp_path):
    path = tmp_path / "invalid.json"
    path.write_text('[{"unexpected":"value"}]')
    pipeline = load_pipeline(path)
    assert pipeline["state"] == "DEGRADED_INVALID_SCHEMA"
    vacancy = dict(url="https://x/v", company="X", title="Y", dedup_status="NEW")
    deduplicate(vacancy, pipeline)
    assert vacancy["dedup_status"] == "UNKNOWN_NO_PIPELINE_SNAPSHOT"


def test_fetch_rejects_non_json_yadro_content_type(monkeypatch):
    from email.message import Message

    class Response:
        headers = Message()
        headers["Content-Type"] = "text/html"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def geturl(self):
            return adapters.URLS["yadro"]

        def read(self, size):
            pytest.fail("must validate content type before parsing")

    monkeypatch.setattr(adapters.urllib.request, "urlopen", lambda *args, **kwargs: Response())
    assert adapters.sweep_portal("yadro")["status"] == "FAILED_CLOSED_SOURCE_ERROR"


def test_dedup_preserves_query_identity_and_matches_tracking():
    pipeline = dict(state="LOADED", rows=[{"url": "https://x/v?id=1"}])
    vacancy = dict(url="https://x/v?id=2", company="X", title="Y")
    deduplicate(vacancy, pipeline)
    assert vacancy["dedup_status"] == "NEW"
    pipeline["rows"] = [{"url": "http://example.com:80/v/1/?utm_source=x"}]
    vacancy["url"] = "https://EXAMPLE.COM:443/v/1"
    deduplicate(vacancy, pipeline)
    assert vacancy["dedup_status"] == "DUPLICATE_URL"


@pytest.mark.parametrize(
    "row",
    [
        {"company": "X", "title": "Y"},
        {"Компания": "X", "Вакансия": "Y"},
        {"Ссылка на вакансию": "https://x/v"},
    ],
)
def test_recognized_snapshot_identity_columns(tmp_path, row):
    path = tmp_path / "valid.json"
    path.write_text(json.dumps([row]))
    assert load_pipeline(path)["state"] == "LOADED"
