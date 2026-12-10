"""Cross-platform runtime configuration contracts."""
from pathlib import Path

import pytest

from hh_retrieval.runtime_paths import default_state_root, extension_id, extension_version
from hh_retrieval.qualification_codex import (
    is_supported_codex_cli_version, is_supported_semantic_model, resolve_semantic_model,
)


def test_state_override_has_priority():
    assert default_state_root({'JOB_SEARCH_OS_STATE_DIR': '/private', 'LOCALAPPDATA': '/local'}) == Path('/private')


def test_windows_compatibility_on_all_platforms():
    assert default_state_root({'LOCALAPPDATA': '/local', 'XDG_STATE_HOME': '/xdg'}) == Path('/local/JobSearchOS')


def test_xdg_state():
    assert default_state_root({'XDG_STATE_HOME': '/xdg'}) == Path('/xdg/job-search-os')


def test_posix_default(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    assert default_state_root({}) == tmp_path / '.local/state/job-search-os'


@pytest.mark.parametrize('version,model', [('0.172.0', 'gpt-6-luna'), ('0.150.1', 'gpt-5.6-luna')])
def test_current_and_historical_runtime(version, model):
    assert is_supported_codex_cli_version('codex-cli ' + version)
    assert is_supported_semantic_model(model)
    assert resolve_semantic_model({'JOB_SEARCH_OS_SEMANTIC_MODEL': model}) == model


@pytest.mark.parametrize('version', ['codex-cli 0.149.9', 'garbage', '', '0.172.0'])
def test_invalid_runtime_fails_closed(version):
    assert not is_supported_codex_cli_version(version)


def test_extension_configuration():
    assert extension_version()
    assert extension_id({'JOB_SEARCH_OS_EXTENSION_ID': 'a' * 32}) == 'a' * 32
    with pytest.raises(ValueError):
        extension_id({'JOB_SEARCH_OS_EXTENSION_ID': 'invalid'})


@pytest.mark.parametrize('version,model', [('codex-cli 0.172.0', 'gpt-6-luna'), ('codex-cli 0.150.1', 'gpt-5.6-luna')])
def test_verification_receipt_runtime_validation(version, model):
    from hh_retrieval import verification_codex as runtime
    from hh_retrieval.verification_service import _validate_semantic_metadata
    _validate_semantic_metadata({
        'runtime_version': version, 'model': model, 'adapter_ref': runtime.ADAPTER_REF,
        'contract_digest': runtime.CONTRACT_DIGEST, 'reasoning': 'low',
        'tools_used': 0, 'cost_usd': 'UNKNOWN',
    })
