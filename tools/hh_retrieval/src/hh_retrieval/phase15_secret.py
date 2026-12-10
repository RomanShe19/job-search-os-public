from __future__ import annotations

import argparse
import ctypes
import getpass
import os
import sys
import tempfile
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

from .runtime_paths import default_state_root


from .bootstrap import SessionInputError, parse_session_input


_MAGIC = b"HHP15DP1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class Phase15SecretError(RuntimeError):
    """Raised when the local Phase 15 DPAPI vault cannot be used safely."""


def default_phase15_home() -> Path:
    override = os.environ.get("HH_PHASE15_HOME")
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute():
            raise Phase15SecretError("HH_PHASE15_HOME must be an absolute local path.")
        return path.resolve(strict=False)
    return (default_state_root() / "hh_phase15").resolve(strict=False)


def default_secret_path() -> Path:
    return default_phase15_home() / "hh_session.dpapi"


def seal_session_secret(
    raw_session: str,
    *,
    path: str | Path | None = None,
    replace: bool = False,
    protector: Callable[[bytes], bytes] | None = None,
) -> Path:
    """Validate and seal session material to a CurrentUser DPAPI-backed local blob."""
    if not isinstance(raw_session, str) or not raw_session.strip():
        raise Phase15SecretError("Session material must be non-empty text.")
    try:
        parse_session_input(raw_session)
    except SessionInputError as exc:
        raise Phase15SecretError("Session material is invalid and was not persisted.") from exc

    output = _absolute_regular_target(default_secret_path() if path is None else Path(path))
    if output.exists() and not replace:
        raise Phase15SecretError("Phase 15 session vault already exists; use --replace explicitly.")
    output.parent.mkdir(parents=True, exist_ok=True)

    raw = bytearray(raw_session.encode("utf-8"))
    try:
        encrypted = protector(bytes(raw)) if protector is not None else _dpapi_protect(bytes(raw))
    finally:
        _zero_bytearray(raw)
    if not isinstance(encrypted, bytes) or not encrypted:
        raise Phase15SecretError("Session protection did not produce a valid encrypted payload.")

    payload = _MAGIC + encrypted
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=output.parent,
            prefix=f".{output.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, output)
    except OSError as exc:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise Phase15SecretError("Session vault could not be written safely.") from exc
    return output


def unseal_session_secret(
    *,
    path: str | Path | None = None,
    unprotector: Callable[[bytes], bytes] | None = None,
) -> str:
    """Decrypt the local vault in memory and revalidate the contained HH session material."""
    source = _absolute_existing_file(default_secret_path() if path is None else Path(path))
    try:
        payload = source.read_bytes()
    except OSError as exc:
        raise Phase15SecretError("Session vault could not be read.") from exc
    if len(payload) <= len(_MAGIC) or not payload.startswith(_MAGIC):
        raise Phase15SecretError("Session vault format is invalid.")

    ciphertext = payload[len(_MAGIC) :]
    plaintext = (
        unprotector(ciphertext) if unprotector is not None else _dpapi_unprotect(ciphertext)
    )
    if not isinstance(plaintext, bytes) or not plaintext:
        raise Phase15SecretError("Session vault decryption returned no session material.")
    mutable = bytearray(plaintext)
    try:
        try:
            raw = mutable.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise Phase15SecretError("Session vault plaintext is not valid UTF-8.") from exc
        try:
            parse_session_input(raw)
        except SessionInputError as exc:
            raise Phase15SecretError("Decrypted session material failed validation.") from exc
        return raw
    finally:
        _zero_bytearray(mutable)


def _absolute_regular_target(path: Path) -> Path:
    expanded = path.expanduser()
    if not expanded.is_absolute():
        raise Phase15SecretError("Session vault path must be absolute.")
    if expanded.is_symlink():
        raise Phase15SecretError("Session vault path must not be a symbolic link.")
    if expanded.exists() and not expanded.is_file():
        raise Phase15SecretError("Session vault path must be a regular file.")
    return expanded.resolve(strict=False)


def _absolute_existing_file(path: Path) -> Path:
    expanded = path.expanduser()
    if not expanded.is_absolute():
        raise Phase15SecretError("Session vault path must be absolute.")
    if expanded.is_symlink() or not expanded.is_file():
        raise Phase15SecretError("Session vault must be an existing regular non-symlink file.")
    return expanded.resolve(strict=True)


def _zero_bytearray(value: bytearray) -> None:
    for index in range(len(value)):
        value[index] = 0


def _dpapi_protect(data: bytes) -> bytes:
    if os.name != "nt":
        raise Phase15SecretError("CurrentUser DPAPI is available only on Windows.")
    return _dpapi_call(data, protect=True)


def _dpapi_unprotect(data: bytes) -> bytes:
    if os.name != "nt":
        raise Phase15SecretError("CurrentUser DPAPI is available only on Windows.")
    return _dpapi_call(data, protect=False)


def _dpapi_call(data: bytes, *, protect: bool) -> bytes:
    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    if not data:
        raise Phase15SecretError("DPAPI input must not be empty.")

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    function.argtypes = [
        ctypes.POINTER(DataBlob),
        wintypes.LPCWSTR if protect else ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(DataBlob),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(DataBlob),
    ]
    function.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL

    input_buffer = ctypes.create_string_buffer(data, len(data))
    input_blob = DataBlob(
        len(data), ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte))
    )
    output_blob = DataBlob()
    description = wintypes.LPWSTR()

    try:
        if protect:
            ok = function(
                ctypes.byref(input_blob),
                "Job Search OS HH Phase 15",
                None,
                None,
                None,
                _CRYPTPROTECT_UI_FORBIDDEN,
                ctypes.byref(output_blob),
            )
        else:
            ok = function(
                ctypes.byref(input_blob),
                ctypes.byref(description),
                None,
                None,
                None,
                _CRYPTPROTECT_UI_FORBIDDEN,
                ctypes.byref(output_blob),
            )
        if not ok:
            raise Phase15SecretError("Windows CurrentUser DPAPI operation failed.")
        if output_blob.cbData <= 0 or not output_blob.pbData:
            raise Phase15SecretError("Windows CurrentUser DPAPI returned an empty payload.")
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        ctypes.memset(input_buffer, 0, len(data))
        if output_blob.pbData:
            ctypes.memset(output_blob.pbData, 0, output_blob.cbData)
            kernel32.LocalFree(ctypes.cast(output_blob.pbData, wintypes.HLOCAL))
        if description:
            kernel32.LocalFree(ctypes.cast(description, wintypes.HLOCAL))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase15-session-seal",
        description="Seal local HH session material with Windows CurrentUser DPAPI.",
    )
    parser.add_argument("--output", help="Absolute local vault path; defaults under state_root.")
    parser.add_argument("--replace", action="store_true", help="Explicitly replace an existing vault.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        raw = getpass.getpass("Paste HH Cookie header or Copy-as-cURL (input hidden): ")
        output = seal_session_secret(raw, path=args.output, replace=bool(args.replace))
    except (Phase15SecretError, SessionInputError):
        print("INPUT_ERROR: Phase 15 session vault was not updated.", file=sys.stderr)
        return 2
    except Exception:
        print("UNEXPECTED_ERROR: Phase 15 session vault failed safely.", file=sys.stderr)
        return 1
    print(f"PHASE15_SESSION_SEALED={output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
