from types import SimpleNamespace

import pytest

from resume_adaptation.runtime_binding import (
    RuntimeBindingError,
    assert_hh_runtime_package_binding,
)


def _repo(tmp_path):
    root = tmp_path / "repo"
    expected = root / "tools" / "hh_retrieval" / "src" / "hh_retrieval"
    expected.mkdir(parents=True)
    return root, expected


def test_hh_runtime_binding_accepts_only_sibling_checkout_package(tmp_path) -> None:
    root, expected = _repo(tmp_path)
    spec = SimpleNamespace(submodule_search_locations=[str(expected)])
    resolved = assert_hh_runtime_package_binding(
        root,
        spec_finder=lambda name: spec,
    )
    assert resolved == expected.resolve()


def test_hh_runtime_binding_rejects_other_installed_package(tmp_path) -> None:
    root, _expected = _repo(tmp_path)
    other = tmp_path / "site-packages" / "hh_retrieval"
    other.mkdir(parents=True)
    spec = SimpleNamespace(submodule_search_locations=[str(other)])
    with pytest.raises(RuntimeBindingError, match="HH_RUNTIME_PACKAGE_PATH_MISMATCH"):
        assert_hh_runtime_package_binding(
            root,
            spec_finder=lambda name: spec,
        )


def test_hh_runtime_binding_rejects_missing_import(tmp_path) -> None:
    root, _expected = _repo(tmp_path)
    with pytest.raises(RuntimeBindingError, match="HH_RUNTIME_PACKAGE_NOT_IMPORTABLE"):
        assert_hh_runtime_package_binding(
            root,
            spec_finder=lambda name: None,
        )
