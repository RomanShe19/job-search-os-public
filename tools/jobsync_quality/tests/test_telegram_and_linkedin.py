"""Synthetic public fixtures only; no account or authenticated runtime material."""

import json
from argparse import Namespace
from pathlib import Path

import pytest

from jobsync_quality import linkedin_workflow as li
from jobsync_quality import telegram_monitor as tg
from jobsync_quality.vps_control_surface import main

PIPELINE = {"state": "LOADED", "rows": []}


def post(text="Project Manager<br>200 000 ₽<br>@recruiter", channel="jobs_pm", mid=42):
    return (
        f'<div data-post="{channel}/{mid}"><div class="tgme_widget_message_text">'
        f'{text}</div><a><time datetime="2026-12-04T10:00:00+00:00">today</time>'
        "</a></div>"
    )


def test_telegram_fields_and_direct():
    row = tg.parse_posts(post(), "jobs_pm", "core")[0]
    assert row["message_id"] == 42
    assert row["contacts"] == ["@recruiter"]
    assert row["title_guess"] == "Project Manager"
    assert row["evidence_type"] == "DIRECT_VACANCY_POST"
    assert row["matches_role_matrix"]
    assert row["salary_filter_status"] == "PASS_SALARY_MEETS_FLOOR"


@pytest.mark.parametrize(
    "text", ["#резюме", "ищу работу", "рассматриваю предложения", "открыт к предложениям"]
)
def test_cv_filter(text):
    assert tg.parse_posts(post(text), "jobs_pm", "core")[0]["is_resume"]


def test_digest_links_and_external_dedup():
    row = tg.parse_posts(
        post(
            'Project Manager<br><a href="https://example.org/1">job</a>'
            '<a href="https://example.org/2">job</a>'
        ),
        "jobs_pm",
        "core",
    )[0]
    assert row["evidence_type"] == "DISCOVERY_DIGEST_LEAD"
    tg.dedup(row, {"state": "LOADED", "rows": [{"url": "https://example.org/2"}]})
    assert row["dedup_status"] == "DUPLICATE_URL"


@pytest.mark.parametrize("channel", ["it_vakansii_jobs", "hcareers_jobs", "aiproductjobs"])
def test_aggregator(channel):
    assert (
        tg.parse_posts(post(channel=channel), channel, "test")[0]["evidence_type"]
        == "DISCOVERY_DIGEST_LEAD"
    )


@pytest.mark.parametrize(
    ("text", "tier", "hold"),
    [
        ("Project Manager USD remote", "core", True),
        ("Project Manager", "optional", True),
        ("Project Manager remote from Russia", "optional", False),
    ],
)
def test_telegram_wfr(text, tier, hold):
    row = tg.parse_posts(post(text), "jobs_pm", tier)[0]
    assert (row["work_from_russia_gate"] == "HOLD_WFR_VERIFY") == hold


def test_sweep_filters_and_atomic_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(tg, "fetch_public", lambda url: post("Project Manager<br>100 000 ₽"))
    args = Namespace(
        days=14,
        max_pages=2,
        channels=["jobs_pm"],
        tier="core",
        match_matrix_only=True,
        state_dir=tmp_path,
    )
    result = tg.run_telegram(args, PIPELINE)
    assert result["results"][0]["vacancies"] == []
    assert json.loads(Path(result["artifact_path"]).read_text()) == result
    assert json.loads((tmp_path / "jobsync/telegram_latest.json").read_text()) == result
    assert len(list((tmp_path / "jobsync/telegram").iterdir())) == 1


def test_linkedin_guest_html():
    body = (
        '<li><a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/123">'
        '</a><h3 class="base-search-card__title">Project Manager</h3>'
        '<h4 class="base-search-card__subtitle">Company</h4>'
        '<span class="job-search-card__location">Russia</span></li>'
    )
    row = li.qualify(li.parse_jobs(body)[0], PIPELINE)
    assert row["work_from_russia_gate"] == "NOT_REQUIRED"
    assert row["matches_role_matrix"]


@pytest.mark.parametrize("location", ["Remote", "London", "Worldwide", "Germany, Russia"])
def test_linkedin_remote_is_not_russia(location):
    row = li.qualify(
        dict(
            title="Delivery Manager",
            company="X",
            location=location,
            url="https://www.linkedin.com/jobs/view/123",
        ),
        PIPELINE,
    )
    assert row["work_from_russia_gate"] == "HOLD_WFR_VERIFY"


def test_429_stops_all_requests(tmp_path, monkeypatch):
    calls = []

    def fail(url):
        calls.append(url)
        raise ValueError("FAILED_CLOSED_HTTP_429")

    monkeypatch.setattr(li, "fetch_public", fail)
    args = Namespace(
        max_pages=3,
        delay_seconds=2,
        queries=["PM", "Delivery"],
        location="Russia",
        browser_import=None,
        match_matrix_only=False,
        state_dir=tmp_path,
    )
    result = li.run_linkedin(args, PIPELINE)
    assert len(calls) == 1
    assert result["results"][0]["status"] == "FAILED_CLOSED_HTTP_429"


@pytest.mark.parametrize("url", ["https://hh.ru/vacancy/1", "https://x.hh.ru/vacancy/2"])
def test_hh_lock(url):
    with pytest.raises(ValueError, match="HH_TRANSPORT_LOCK_FORBIDDEN"):
        li.linkedin_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://linkedin.com/jobs/view/1",
        "https://linkedin.com.evil/jobs/view/1",
        "https://user@linkedin.com/jobs/view/1",
    ],
)
def test_import_url_validation(url):
    with pytest.raises(ValueError):
        li.linkedin_url(url)


def test_browser_import(tmp_path):
    path = tmp_path / "export.json"
    path.write_text(
        json.dumps(
            [
                dict(
                    title="PM",
                    company="X",
                    location="Russia",
                    url="https://linkedin.com/jobs/view/123?trackingId=x",
                )
            ]
        )
    )
    assert li.browser_import(path)[0]["url"] == "https://www.linkedin.com/jobs/view/123"


def outreach():
    return dict(
        opportunity_id="OPP1",
        qualified_opportunity=True,
        primary_contact="person1",
        outreach_decision="OUTREACH_IF_NO_RESPONSE",
        outreach_send_state="NOT_DUE_YET",
        message_type="ROUTING",
        message="Подскажите, вы ведёте эту позицию?",
    )


def test_prepare_only():
    result = li.outreach_check(outreach())
    assert result["state"] == "PASS"
    assert result["send_authority"] is False


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"qualified_opportunity": False}, "OUT_OF_SCOPE_NO_QUALIFIED_OPP"),
        ({"outreach_decision": "bad"}, "INVALID_OUTREACH_DECISION"),
        ({"outreach_send_state": "bad"}, "INVALID_OUTREACH_SEND_STATE"),
        ({"message_type": "bad"}, "INVALID_MESSAGE_TYPE"),
        ({"primary_contact": ""}, "PRIMARY_CONTACT_REQUIRED"),
        ({"message": "x" * 601}, "LINKEDIN_DM_COVER_LETTER_FORBIDDEN"),
        (
            {"message": "Буду рад обсудить мой опыт и ваши задачи на интервью."},
            "LINKEDIN_DM_COVER_LETTER_FORBIDDEN",
        ),
        ({"outreach_send_state": "READY_TO_SEND"}, "FINAL_SEND_GATE_FAILED"),
        (
            {
                "active_recipients": [
                    dict(opportunity_id="OPP1", contact_id="other", active=True, substantive=True)
                ]
            },
            "MULTIPLE_ACTIVE_SUBSTANTIVE_RECIPIENTS",
        ),
        (
            {"message_type": "POST_REJECTION_NOTE", "message": "Прошу пересмотреть отказ"},
            "POST_REJECTION_APPEAL_FORBIDDEN",
        ),
        ({"message_type": "POST_REJECTION_NOTE"}, "POST_REJECTION_CONTEXT_REQUIRED"),
    ],
)
def test_outreach_rules(changes, code):
    assert code in li.outreach_check(outreach() | changes)["violations"]


def test_no_network_dry_run(capsys):
    assert main(["telegram-sweep", "--dry-run", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["network_calls"] == 0


def test_linux_only_modules():
    for module in [tg, li]:
        source = Path(module.__file__).read_text()
        for forbidden in ["LOCALAPPDATA", "WinDLL", "crypt32", "win32", "PowerShell"]:
            assert forbidden not in source


def test_repeated_telegram_page_stops(tmp_path, monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        return post()

    monkeypatch.setattr(tg, "fetch_public", fetch)
    args = Namespace(
        days=14,
        max_pages=5,
        channels=["jobs_pm"],
        tier="core",
        match_matrix_only=False,
        state_dir=tmp_path,
    )
    result = tg.run_telegram(args, PIPELINE)
    assert len(calls) == 2
    assert len(result["results"][0]["vacancies"]) == 1


def test_invalid_outreach_schema_fails_closed():
    assert li.outreach_check(outreach() | {"primary_contact": []})["state"] == "FAIL"


@pytest.mark.parametrize(
    "negation",
    [
        "кандидаты из России не рассматриваются",
        "не из России",
        "кроме России",
        "без РФ",
        "no Russia",
        "not in Russia",
        "excluding Russia",
        "outside Russia",
    ],
)
def test_negated_russia_always_holds(negation):
    text = "Remote PM, " + negation + "; remote from Russia"
    row = tg.parse_posts(post(text), "jobs_pm", "core")[0]
    assert row["work_from_russia_gate"] == "HOLD_WFR_VERIFY"


@pytest.mark.parametrize(
    "text",
    [
        "Резюме: Project Manager, 5 лет опыта",
        "Ищу проект",
        "Ищу позицию",
        "Ищу роль",
        "Обо мне: Project Manager",
        "Мой опыт: Delivery",
        "Open to work",
        "cv: Project Manager",
    ],
)
def test_candidate_headings_excluded_from_sweep(text, tmp_path, monkeypatch):
    monkeypatch.setattr(tg, "fetch_public", lambda url: post(text))
    args = Namespace(
        days=14,
        max_pages=1,
        channels=["jobs_pm"],
        tier="core",
        match_matrix_only=False,
        state_dir=tmp_path,
    )
    assert tg.run_telegram(args, PIPELINE)["results"][0]["vacancies"] == []


@pytest.mark.parametrize("field", ["recipients", "active_recipients"])
@pytest.mark.parametrize(
    "defect", ["missing_active", "string_substantive", "missing_opp", "empty_contact", "not_dict"]
)
def test_malformed_recipients_fail_closed(field, defect):
    record = dict(opportunity_id="OTHER", contact_id="other", active=True, substantive=True)
    if defect == "missing_active":
        del record["active"]
    elif defect == "string_substantive":
        record["substantive"] = "yes"
    elif defect == "missing_opp":
        del record["opportunity_id"]
    elif defect == "empty_contact":
        record["contact_id"] = " "
    else:
        record = "invalid"
    result = li.outreach_check(outreach() | {field: [record]})
    assert result["state"] == "FAIL"
    assert "MALFORMED_RECIPIENT_RECORD" in result["violations"]


@pytest.mark.parametrize(
    "message",
    [
        "Буду рад обсудить задачи и результаты на интервью.",
        "Откликаюсь на вакансию PM",
        "Заинтересовала позиция Delivery Manager",
    ],
)
def test_cover_letter_variants_rejected(message):
    result = li.outreach_check(outreach() | {"message": message})
    assert "LINKEDIN_DM_COVER_LETTER_FORBIDDEN" in result["violations"]


@pytest.mark.parametrize(
    "appeal",
    [
        "Please reverse your decision",
        "reconsider",
        "reopen",
        "change your mind",
        "another chance",
        "пересмотр",
        "отменить отказ",
        "вернуться к этой вакансии",
        "ещё один шанс",
        "почему отказали",
    ],
)
def test_post_rejection_paraphrases_rejected(appeal):
    result = li.outreach_check(
        outreach()
        | dict(message_type="POST_REJECTION_NOTE", message=appeal, no_appeal_confirmed=True)
    )
    assert "POST_REJECTION_APPEAL_FORBIDDEN" in result["violations"]


def test_post_rejection_requires_explicit_review():
    payload = outreach() | dict(
        message_type="POST_REJECTION_NOTE",
        terminal_rejection=True,
        company_tier="1",
        strategic_target=True,
        identity_verified=True,
        relationship_basis="DIRECT_DIALOGUE",
        message="Буду рад остаться в профессиональном контакте.",
    )
    assert "POST_REJECTION_NO_APPEAL_REVIEW_REQUIRED" in li.outreach_check(payload)["violations"]
    assert li.outreach_check(payload | {"no_appeal_confirmed": True})["state"] == "PASS"
    assert li.outreach_check(payload | {"human_review_pass": True})["state"] == "PASS"


def test_linkedin_draft_queue_generates_and_self_validates(tmp_path):
    rows = [
        {
            "Opportunity ID": "OPP-0410",
            "Компания": "Сбер",
            "Вакансия": "Senior Project Manager",
            "Ссылка на вакансию": "https://rabota.sber.ru/search/4572545",
            "Этап": "Отклик отправлен",
            "Критическое неизвестное": "FALSE",
        },
        {
            "Opportunity ID": "OPP-0679",
            "Компания": "Avito",
            "Вакансия": "Ведущий PM",
            "Ссылка на вакансию": "https://career.avito.com/publications/upravlenie-produktom/1/",
            "Этап": "К отклику",
            "Критическое неизвестное": "FALSE",
        },
        {
            "Opportunity ID": "OPP-0100",
            "Компания": "Яндекс",
            "Вакансия": "Delivery Lead",
            "Ссылка на вакансию": "https://yandex.ru/jobs/vacancies/x",
            "Этап": "Отказ",
            "Outcome": "Отказ",
            "Критическое неизвестное": "FALSE",
        },
        {
            "Opportunity ID": "OPP-0101",
            "Компания": "Unknown LLC",
            "Вакансия": "PM",
            "Ссылка на вакансию": "https://example.com/1",
            "Этап": "Отказ",
            "Outcome": "Отказ",
            "Критическое неизвестное": "FALSE",
        },
        {
            "Opportunity ID": "",
            "Компания": "VK",
            "Вакансия": "PM",
            "Ссылка на вакансию": "https://team.vk.company/vacancy/1/",
            "Этап": "К отклику",
            "Критическое неизвестное": "FALSE",
        },
    ]
    res = li.generate_draft_queue({"state": "LOADED", "rows": rows}, tmp_path, mode="all", limit=10)
    assert res["state"] == "OK"
    assert res["auto_send"] is False
    assert res["count"] == 3
    assert res["skipped"] == 2
    assert [i["message_type"] for i in res["items"]] == [
        "APPLICATION_SIGNAL",
        "ROUTING",
        "POST_REJECTION_NOTE",
    ]
    assert all(i["check_verdict"] == "PASS" for i in res["items"])
    md = li.format_draft_queue_markdown(res)
    assert "OPP-0410" in md and "OPP-0679" in md and "OPP-0100" in md
    assert "linkedin.com/search/results/people/" in md
    assert Path(res["artifact_path"]).is_file()


def test_linkedin_draft_queue_enforces_tier1_1b_company_cap_and_recruiter_search(tmp_path):
    rows = [
        {
            "Opportunity ID": "OPP-0683",
            "Компания": "Surf",
            "Вакансия": "Project Manager",
            "Ссылка на вакансию": "https://t.me/jobs_project_managers/499",
            "Этап": "К отклику",
            "Критическое неизвестное": "FALSE",
        },
        {
            "Opportunity ID": "OPP-0684",
            "Компания": "Альфа-Банк",
            "Вакансия": "PM AI",
            "Ссылка на вакансию": "https://t.me/jobs_project_managers/504",
            "Этап": "К отклику",
            "Критическое неизвестное": "FALSE",
        },
        {
            "Opportunity ID": "OPP-0900",
            "Компания": "Совкомбанк Технологии",
            "Вакансия": "Delivery Manager",
            "Ссылка на вакансию": "https://example.com/sovcom",
            "Этап": "К отклику",
            "Критическое неизвестное": "FALSE",
        },
        {
            "Opportunity ID": "OPP-0410",
            "Компания": "СберТех",
            "Вакансия": "Senior PM 1",
            "Ссылка на вакансию": "https://rabota.sber.ru/search/1",
            "Этап": "К отклику",
            "Критическое неизвестное": "FALSE",
        },
        {
            "Opportunity ID": "OPP-0411",
            "Компания": "СберЗдоровье",
            "Вакансия": "Senior PM 2",
            "Ссылка на вакансию": "https://rabota.sber.ru/search/2",
            "Этап": "К отклику",
            "Критическое неизвестное": "FALSE",
        },
    ]
    res = li.generate_draft_queue({"state": "LOADED", "rows": rows}, tmp_path, mode="all", limit=10)
    assert res["state"] == "OK"
    assert res["tiers"] == "tier1-1b"
    assert res["skipped_non_tier1_1b"] == 1  # Surf excluded
    assert res["skipped_company_cap"] == 1  # СберЗдоровье folded under Sber
    # Tier 1 (Sber, newest row OPP-0411 first) sorted before Tier 1B (Sovcombank, Alfa-Bank)
    assert [i["canonical_company"] for i in res["items"]] == ["Sber", "Sovcombank", "Alfa-Bank"]
    assert [i["company_tier"] for i in res["items"]] == ["1", "1B", "1B"]
    assert res["items"][0]["opportunity_id"] == "OPP-0411"
    assert res["items"][0]["related_opportunity_ids"] == ["OPP-0410"]
    for item in res["items"]:
        assert item["recruiter_search_url"].startswith(
            "https://www.linkedin.com/search/results/people/?keywords="
        )
        assert item["hiring_manager_search_url"].startswith(
            "https://www.linkedin.com/search/results/people/?keywords="
        )
        # ROUTING must not include self-pitch / years of experience per OUTREACH.md §7
        assert "Tapper" not in item["draft_text"]
        assert "4 лет" not in item["draft_text"]
