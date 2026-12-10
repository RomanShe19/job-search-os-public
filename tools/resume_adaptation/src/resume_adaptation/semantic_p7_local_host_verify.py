"""One-command Windows trusted-host preflight. STRICTLY READ-ONLY.

No HH native surface, send authority, post/append, write port, or user-supplied
approval flags are reachable through this entrypoint. The production send
entrypoint is intentionally absent until separately accepted and authorized.
"""
from __future__ import annotations

import sys
from collections.abc import Sequence

from .semantic_authorized_submit import P7Stop
from .semantic_p7_google_desktop import (
    P7DesktopOAuthError,
    _private_state_dir,
    verified_session,
)
from .semantic_p7_google_readonly import P7GoogleReadOnlyPort
from .semantic_p7_local_sheets_preflight import (
    LocalP7SheetsPreflightError,
    verify_connected_p7_readonly,
)
from .semantic_p7_windows_consent import _interactive_windows_session


class P7LocalHostVerificationError(RuntimeError):
    """Sanitized environment/host preflight refusal."""


def verify_local_host_nosend() -> None:
    """Check interactive Windows and live Google-readonly ownership in sequence."""
    name, session_id = _interactive_windows_session()
    if not name or type(session_id) is not int or session_id < 0:
        raise P7LocalHostVerificationError("P7_LOCAL_WINDOWS_SESSION_UNVERIFIED")
    state = _private_state_dir()
    google_session, _credentials, _store = verified_session(
        state=state, client_config=state / "client_oauth_desktop.json",
    )
    port = P7GoogleReadOnlyPort(google_session)
    verify_connected_p7_readonly(port)


def main(argv: Sequence[str] | None = None) -> int:
    args = tuple(sys.argv[1:] if argv is None else argv)
    # No send/submit/write or arbitrary target argument is accepted.
    if args:
        print("P7_LOCAL_HOST_BLOCKED: P7_LOCAL_HOST_UNSUPPORTED_ARGUMENT", file=sys.stderr)
        return 2
    try:
        verify_local_host_nosend()
    except (P7Stop, P7DesktopOAuthError, LocalP7SheetsPreflightError,
            P7LocalHostVerificationError) as exc:
        # Errors are stable P7 codes only; do not print OAuth or Sheets content.
        print(f"P7_LOCAL_HOST_BLOCKED: {exc}", file=sys.stderr)
        return 2
    print("P7_LOCAL_TRUSTED_HOST_NOSEND_PASS")
    print("P7_GOOGLE_PRODUCTION_WRITES_DISABLED")
    print("P7_NO_HH_SUBMIT")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
