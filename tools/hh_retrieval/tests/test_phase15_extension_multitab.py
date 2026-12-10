from __future__ import annotations

import pytest

from hh_retrieval.phase15_browser_spike import BrowserSpikeInputError
from hh_retrieval.phase15_extension_spike import ExtensionCaptureCoordinator


PROFILE_URL = "https://hh.ru/applicant/profile/me"
SEARCH_URL = (
    "https://hh.ru/search/vacancy?text=IT+Project+Manager&area=113&"
    "work_format=REMOTE&order_by=publication_time&search_period=30&"
    "items_on_page=50&no_magic=true&page=5"
)
CHALLENGE_URL = "https://hh.ru/account/captcha?backurl=%2Fsearch%2Fvacancy"


def test_unrelated_tab_waits_after_navigation_is_issued() -> None:
    coordinator = ExtensionCaptureCoordinator()
    request_id = coordinator.begin_capture(SEARCH_URL)

    first = coordinator.command(PROFILE_URL)
    assert first == {"action": "navigate", "request_id": request_id, "url": SEARCH_URL}

    assert coordinator.command(PROFILE_URL) == {"action": "wait"}
    assert coordinator.command(SEARCH_URL) == {"action": "capture", "request_id": request_id}


def test_unrelated_tab_capture_is_rejected_without_cancelling_active_request() -> None:
    coordinator = ExtensionCaptureCoordinator()
    request_id = coordinator.begin_capture(SEARCH_URL)
    coordinator.command(PROFILE_URL)

    with pytest.raises(BrowserSpikeInputError, match="unrelated browser tab"):
        coordinator.submit_capture(
            request_id=request_id,
            status_code=200,
            final_url=PROFILE_URL,
            html="<html>profile</html>",
        )

    assert coordinator.command(SEARCH_URL) == {"action": "capture", "request_id": request_id}
    coordinator.submit_capture(
        request_id=request_id,
        status_code=200,
        final_url=SEARCH_URL,
        html="<html>search</html>",
    )
    capture = coordinator.wait_capture(request_id, 1.0)
    assert capture.final_url == SEARCH_URL


def test_known_challenge_redirect_remains_capturable_after_navigation() -> None:
    coordinator = ExtensionCaptureCoordinator()
    request_id = coordinator.begin_capture(SEARCH_URL)

    coordinator.command(PROFILE_URL)
    assert coordinator.command(CHALLENGE_URL) == {
        "action": "capture",
        "request_id": request_id,
    }

    coordinator.submit_capture(
        request_id=request_id,
        status_code=403,
        final_url=CHALLENGE_URL,
        html="<html>challenge</html>",
    )
    capture = coordinator.wait_capture(request_id, 1.0)
    assert capture.status_code == 403
    assert capture.final_url == CHALLENGE_URL
