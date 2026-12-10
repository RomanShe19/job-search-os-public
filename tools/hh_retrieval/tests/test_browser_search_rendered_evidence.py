from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

import hh_retrieval.browser_search_transport as browser
from hh_retrieval.contracts import FailureKind, PageCompletion, SearchRequest
from hh_retrieval.phase2 import STRONG_CHALLENGE_MARKERS


@dataclass
class _Capture:
    status_code: int
    final_url: str
    html: str


def _request() -> SearchRequest:
    url = (
        "https://hh.ru/search/vacancy?text=IT+Project+Manager&area=113&"
        "work_format=REMOTE&order_by=publication_time&search_period=30&"
        "items_on_page=50&no_magic=true&page=5"
    )
    return SearchRequest("q", "p", url, 5)


def _search_document(*, body_text: str = "", title: str = "IT Project Manager") -> str:
    state = {
        "vacancySearchResult": {
            "vacancies": [
                {
                    "vacancyId": 123,
                    "name": title,
                    "links": {"desktop": "https://hh.ru/vacancy/123"},
                }
            ]
        }
    }
    return (
        "<html><body>"
        f"{body_text}"
        f'<template id="HH-Lux-InitialState">{json.dumps(state)}</template>'
        "</body></html>"
    )


def _with_evidence(document: str, markers: object) -> str:
    payload = json.dumps(
        {"version": 1, "markers": markers}, ensure_ascii=False, separators=(",", ":")
    )
    return f"{document}<!--JOB_SEARCH_OS_RENDERED_CHALLENGE_V1:{payload}-->"


def _with_diagnostic_comment(document: str, payload: object) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    comment = f"<!--JOB_SEARCH_OS_RENDERED_CHALLENGE_DIAGNOSTIC_V1:{encoded}-->"
    return document.replace("</body>", f"{comment}</body>", 1)


def _content_script_path() -> Path:
    tool_root = Path(__file__).resolve().parents[1]
    return tool_root / "browser_extension" / "phase15_native" / "content.js"


def test_css_hidden_ddos_guard_with_empty_rendered_evidence_parses_valid_search() -> None:
    request = _request()
    capture = _Capture(
        200,
        request.url,
        _with_evidence(
            _search_document(body_text='<div style="display:none">ddos-guard</div>'),
            [],
        ),
    )

    raw = browser._parse_capture(request, capture)
    rendered = browser._parse_rendered_capture(request, capture)

    assert raw.failure is FailureKind.SESSION_CHALLENGED
    assert rendered.completion is PageCompletion.OK
    assert rendered.failure is None
    assert [card.vacancy_id for card in rendered.cards] == ["123"]
    assert rendered.cards[0].transport == "transport_b"


def test_browser_reported_rendered_challenge_keeps_valid_search_fail_closed() -> None:
    request = _request()
    capture = _Capture(
        200,
        request.url,
        _with_evidence(_search_document(body_text="ddos-guard"), ["ddos-guard"]),
    )

    page = browser._parse_rendered_capture(request, capture)

    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.SESSION_CHALLENGED
    assert len(page.cards) == 0


def test_missing_rendered_evidence_preserves_legacy_conservative_failure() -> None:
    request = _request()
    capture = _Capture(200, request.url, _search_document(body_text="ddos-guard"))

    page = browser._parse_rendered_capture(request, capture)

    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.SESSION_CHALLENGED


def test_empty_rendered_evidence_cannot_turn_missing_search_schema_into_success() -> None:
    request = _request()
    document = '<html><body><div style="display:none">ddos-guard</div></body></html>'
    capture = _Capture(200, request.url, _with_evidence(document, []))

    page = browser._parse_rendered_capture(request, capture)

    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.PARSE_DRIFT
    assert len(page.cards) == 0


def test_page_cannot_spoof_trusted_evidence_inside_document() -> None:
    request = _request()
    spoof = '<!--JOB_SEARCH_OS_RENDERED_CHALLENGE_V1:{"version":1,"markers":[]}-->'
    document = _search_document(body_text=f"ddos-guard{spoof}")
    capture = _Capture(200, request.url, document)

    assert browser._split_rendered_challenge_evidence(document) is None
    page = browser._parse_rendered_capture(request, capture)

    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.SESSION_CHALLENGED


@pytest.mark.parametrize(
    "markers",
    [None, ["not-a-canonical-marker"], ["ddos-guard", "ddos-guard"]],
)
def test_malformed_or_untrusted_evidence_does_not_relax_fail_closed(markers: object) -> None:
    request = _request()
    document = _with_evidence(_search_document(body_text="ddos-guard"), markers)
    capture = _Capture(200, request.url, document)

    assert browser._split_rendered_challenge_evidence(document) is None
    page = browser._parse_rendered_capture(request, capture)

    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.SESSION_CHALLENGED


def test_http_403_never_uses_empty_rendered_evidence_override() -> None:
    request = _request()
    capture = _Capture(403, request.url, _with_evidence(_search_document(), []))

    page = browser._parse_rendered_capture(request, capture)

    assert page.completion is PageCompletion.FAILED
    assert page.failure is FailureKind.SESSION_CHALLENGED


def test_diagnostic_comment_is_observational_and_does_not_change_page_decision() -> None:
    request = _request()
    diagnostic = {
        "version": 1,
        "marker_hits": [
            {
                "marker": "ddos-guard",
                "direct_text_hit_count": 1,
                "samples": [{"tag": "div", "viewport_intersects": False}],
                "truncated": False,
            }
        ],
    }
    document = _with_diagnostic_comment(_search_document(), diagnostic)
    capture = _Capture(200, request.url, _with_evidence(document, []))

    page = browser._parse_rendered_capture(request, capture)

    assert page.completion is PageCompletion.OK
    assert page.failure is None
    assert [card.vacancy_id for card in page.cards] == ["123"]


def test_extension_emits_only_bounded_rendered_marker_evidence() -> None:
    content = _content_script_path().read_text(encoding="utf-8")

    assert "document.body.innerText" in content
    assert "JOB_SEARCH_OS_RENDERED_CHALLENGE_V1" in content
    for marker in STRONG_CHALLENGE_MARKERS:
        assert json.dumps(marker, ensure_ascii=False) in content
    assert "navigator.webdriver" not in content
    assert "document.body.outerHTML" not in content


def test_extension_marker_diagnostics_are_bounded_and_privacy_minimal() -> None:
    content = _content_script_path().read_text(encoding="utf-8")

    assert "JOB_SEARCH_OS_RENDERED_CHALLENGE_DIAGNOSTIC_V1" in content
    assert "MAX_DIAGNOSTIC_SAMPLES_PER_MARKER = 8" in content
    assert "document.createTreeWalker" in content
    assert "window.getComputedStyle" in content
    assert "getBoundingClientRect" in content
    assert 'getAttribute("aria-hidden")' in content
    assert 'hasAttribute("inert")' in content
    assert "viewport_intersects" in content
    assert "element.id" not in content
    assert "className" not in content
    assert "textContent" not in content


def test_extension_content_javascript_syntax_when_node_is_available() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this verification environment")

    result = subprocess.run(
        [node, "--check", str(_content_script_path())],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
