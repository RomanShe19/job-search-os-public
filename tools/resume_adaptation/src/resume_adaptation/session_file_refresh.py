from __future__ import annotations

import argparse
from pathlib import Path
from typing import Callable

from hh_retrieval.bootstrap import SessionInputError, parse_session_input, read_secret_input
from hh_retrieval.phase15_secret import Phase15SecretError, seal_session_secret


class SessionFileRefreshError(RuntimeError):
    """Raised when a local plaintext session file cannot be consumed safely."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def seal_session_from_file(
    path: str | Path,
    *,
    repo_root: Path | None = None,
    sealer: Callable[..., Path] = seal_session_secret,
) -> Path:
    source = Path(path).expanduser()
    if not source.is_absolute():
        raise SessionFileRefreshError("SESSION_FILE_PATH_NOT_ABSOLUTE")
    if source.is_symlink():
        raise SessionFileRefreshError("SESSION_FILE_SYMLINK_REJECTED")
    if not source.is_file():
        raise SessionFileRefreshError("SESSION_FILE_NOT_FOUND")

    try:
        resolved = source.resolve(strict=True)
    except OSError as exc:
        raise SessionFileRefreshError("SESSION_FILE_NOT_READABLE") from exc

    root = (repo_root or _repo_root()).resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        pass
    else:
        raise SessionFileRefreshError("SESSION_FILE_INSIDE_REPOSITORY")

    try:
        with resolved.open("r", encoding="utf-8-sig", errors="strict") as handle:
            raw = read_secret_input(handle)
    except UnicodeDecodeError as exc:
        raise SessionFileRefreshError("SESSION_FILE_NOT_UTF8") from exc
    except OSError as exc:
        raise SessionFileRefreshError("SESSION_FILE_NOT_READABLE") from exc

    try:
        material = parse_session_input(raw)
        if material.host != "hh.ru":
            raise SessionFileRefreshError("SESSION_FILE_NONCANONICAL_HH_HOST")
        if "hhtoken" not in material.cookies:
            raise SessionFileRefreshError("SESSION_FILE_AUTH_COOKIE_MISSING")
        return sealer(raw, replace=True)
    finally:
        raw = ""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="resume-adaptation-session-file-refresh",
        description=(
            "Validate a local plaintext HH Cookie/Copy-as-cURL file outside the repository "
            "and atomically replace the existing CurrentUser DPAPI session vault."
        ),
    )
    parser.add_argument("--input-file", required=True, help="Absolute local plaintext session file.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        seal_session_from_file(args.input_file)
    except SessionFileRefreshError as exc:
        print(f"STOPPED_SAFE:{exc.code}")
        return 2
    except (SessionInputError, Phase15SecretError):
        print("STOPPED_SAFE:SESSION_FILE_INPUT_INVALID")
        return 2
    except Exception:
        print("STOPPED_SAFE:SESSION_FILE_REFRESH_UNEXPECTED")
        return 1

    print("HH_SESSION_FILE_SEALED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
