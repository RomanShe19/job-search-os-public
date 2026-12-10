#!/usr/bin/env python3
"""Read-only Linux OAuth age advisory; never refreshes or emits credential values."""
from __future__ import annotations

import argparse
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

GUIDANCE = (
    "Refresh manually using the project's approved Linux OAuth authorization procedure. "
    "This checker never changes credentials. For applicable Google OAuth Testing-mode "
    "refresh tokens, publish the consent screen from Testing to In production to remove "
    "the seven-day Testing limit (other revocation/expiry rules still apply). "
    "mtime is only an age estimate; access-token expiry is not refresh-token expiry."
)


def inspect_token(path: Path, ttl_days: float, warn_days: float) -> dict[str, object]:
    """Inspect an owned 0600 regular file without following symlinks."""
    result: dict[str, object] = {"status": "PERMISSIONS_ERROR", "guidance": GUIDANCE}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            mode = stat.S_IMODE(info.st_mode)
            if not stat.S_ISREG(info.st_mode) or mode != 0o600 or info.st_uid != os.getuid():
                return result
            now = datetime.now(UTC)
            age = max(0.0, (now.timestamp() - info.st_mtime) / 86400)
            result.update(age_days=round(age, 3), mode="0600", owner_matches=True)
            result["status"] = (
                "EXPIRED" if age >= ttl_days else "EXPIRING_SOON" if age >= warn_days else "OK"
            )
            # Bound parsing; discard all fields except the optional timestamp.
            try:
                payload = json.loads(stream.read(1024 * 1024))
            except (json.JSONDecodeError, UnicodeError, RecursionError):
                result["status"] = "INVALID_TOKEN_JSON"
                result["expiry_metadata"] = "unavailable"
                return result
            if not isinstance(payload, dict):
                result["status"] = "INVALID_TOKEN_JSON"
                result["expiry_metadata"] = "unavailable"
                return result
            try:
                expiry = payload.get("expiry")
                if isinstance(expiry, str):
                    parsed = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
                    if parsed.tzinfo is not None:
                        result["access_expiry"] = parsed.isoformat()
                        result["access_expired"] = parsed <= now
            except (ValueError, OverflowError):
                result["expiry_metadata"] = "unavailable"
    except FileNotFoundError:
        result["status"] = "MISSING"
    except OSError:
        pass
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token-path", type=Path,
                        default=Path.home() / ".config/job-search-os/google-sheets/token.json")
    parser.add_argument("--ttl-days", type=float, default=7)
    parser.add_argument("--warn-days", type=float, default=5)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if not 0 <= args.warn_days < args.ttl_days < float("inf"):
        parser.error("require 0 <= warn-days < ttl-days and finite thresholds")
    result = inspect_token(args.token_path, args.ttl_days, args.warn_days)
    if args.json:
        print(json.dumps(result, sort_keys=True))
    else:
        print(f"{result['status']}: age_days={result.get('age_days', 'unavailable')}")
        print(GUIDANCE)
    return {"OK": 0, "EXPIRING_SOON": 1}.get(str(result["status"]), 2)


if __name__ == "__main__":
    raise SystemExit(main())
