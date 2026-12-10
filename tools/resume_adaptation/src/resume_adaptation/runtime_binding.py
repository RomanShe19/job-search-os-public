from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Callable

from .errors import ResumeAdaptationError


class RuntimeBindingError(ResumeAdaptationError):
    """The accepted sibling HH runtime cannot be proven to come from this checkout."""


SpecFinder = Callable[[str], object | None]


def assert_hh_runtime_package_binding(
    repo_root: str | Path | None = None,
    *,
    spec_finder: SpecFinder = importlib.util.find_spec,
) -> Path:
    """Prove that ``hh_retrieval`` resolves to this checkout's sibling package.

    The check runs before importing HH contract/runtime modules. It prevents an
    unrelated installed package with the same name from becoming evidence or
    model-runtime authority for the operational HH dry-run.
    """
    root = Path(repo_root) if repo_root is not None else _default_repo_root()
    try:
        root = root.resolve(strict=True)
    except OSError as exc:
        raise RuntimeBindingError("HH_RUNTIME_REPO_ROOT_UNAVAILABLE") from exc

    expected = root / "tools" / "hh_retrieval" / "src" / "hh_retrieval"
    try:
        expected = expected.resolve(strict=True)
    except OSError as exc:
        raise RuntimeBindingError("HH_RUNTIME_SIBLING_PACKAGE_MISSING") from exc
    if not expected.is_dir():
        raise RuntimeBindingError("HH_RUNTIME_SIBLING_PACKAGE_INVALID")

    spec = spec_finder("hh_retrieval")
    if spec is None:
        raise RuntimeBindingError("HH_RUNTIME_PACKAGE_NOT_IMPORTABLE")
    locations = getattr(spec, "submodule_search_locations", None)
    if locations is None:
        raise RuntimeBindingError("HH_RUNTIME_PACKAGE_SPEC_INVALID")

    resolved_locations: set[Path] = set()
    try:
        for location in locations:
            resolved_locations.add(Path(location).resolve(strict=True))
    except (OSError, TypeError) as exc:
        raise RuntimeBindingError("HH_RUNTIME_PACKAGE_LOCATION_INVALID") from exc

    if resolved_locations != {expected}:
        raise RuntimeBindingError("HH_RUNTIME_PACKAGE_PATH_MISMATCH")
    return expected


def _default_repo_root() -> Path:
    # repo/tools/resume_adaptation/src/resume_adaptation/runtime_binding.py
    return Path(__file__).resolve().parents[4]


__all__ = ["RuntimeBindingError", "assert_hh_runtime_package_binding"]
