"""Private state roots resolve consistently across platforms."""
from pathlib import Path

import pytest

from resume_adaptation.runtime_paths import default_state_root


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"JOB_SEARCH_OS_STATE_DIR": "~/private", "LOCALAPPDATA": "/local"}, Path.home() / "private"),
        ({"LOCALAPPDATA": "/local", "XDG_STATE_HOME": "/xdg"}, Path("/local/JobSearchOS")),
        ({"XDG_STATE_HOME": "/xdg"}, Path("/xdg/job-search-os")),
        ({}, Path.home() / ".local/state/job-search-os"),
    ],
)
def test_state_root_precedence(env, expected):
    assert default_state_root(env) == expected


def test_state_root_reads_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("JOB_SEARCH_OS_STATE_DIR", str(tmp_path))
    assert default_state_root() == tmp_path
