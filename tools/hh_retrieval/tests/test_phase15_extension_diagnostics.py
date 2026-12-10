from __future__ import annotations

from hh_retrieval.phase15_browser_spike import BrowserCapture
from hh_retrieval.phase15_extension_spike import _capture_diagnostic_branch


VACANCY_URL = "https://hh.ru/vacancy/123"


def test_diagnostic_distinguishes_parser_challenge_from_bare_403() -> None:
    parser_challenge = BrowserCapture(
        status_code=200,
        final_url=VACANCY_URL,
        html="<html><body>Подтвердите, что вы не робот</body></html>",
    )
    bare_403 = BrowserCapture(
        status_code=403,
        final_url=VACANCY_URL,
        html="<html><body>vacancy-specific access response</body></html>",
    )

    assert _capture_diagnostic_branch(parser_challenge) == "parser_session_challenged"
    assert _capture_diagnostic_branch(bare_403) == "status_403"


def test_diagnostic_labels_access_denied_without_exposing_identity() -> None:
    denied = BrowserCapture(
        status_code=200,
        final_url=VACANCY_URL,
        html=(
            "<html><body>"
            "Вам недоступна эта вакансия. "
            "Войдите как пользователь, у которого есть доступ на просмотр, "
            "либо как работодатель, создавший эту вакансию."
            "</body></html>"
        ),
    )

    branch = _capture_diagnostic_branch(denied)

    assert branch == "access_denied"
    assert "123" not in branch
    assert "hh.ru" not in branch
