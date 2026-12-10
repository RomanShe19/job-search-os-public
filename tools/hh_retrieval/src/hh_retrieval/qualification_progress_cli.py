from __future__ import annotations

import io
import sys
from contextlib import redirect_stdout
from typing import Sequence

from . import operator_cli
from .activity_progress import activity_progress
from .qualification_models import QualificationReasonCode
from .qualification_state import (
    QualificationStateError,
    default_qualification_root,
    validate_qualification_root,
)
from .qualification_work_state import ProcessBusyError, assert_process_available


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    delegated = ["qualify", *args]
    parsed = operator_cli.build_arg_parser().parse_args(delegated)
    try:
        qroot = validate_qualification_root(
            parsed.qualification_root or default_qualification_root()
        )
        assert_process_available(qroot)
    except ProcessBusyError:
        return operator_cli._emit_qualification_failure(
            QualificationReasonCode.QUALIFICATION_BUSY,
            machine=parsed.json,
        )
    except QualificationStateError:
        return operator_cli._emit_qualification_failure(
            QualificationReasonCode.LOCAL_STATE_INVALID,
            machine=parsed.json,
        )

    if "--json" in args:
        return operator_cli.main(delegated)

    final_output = io.StringIO()
    with activity_progress(
        operation="qualify",
        label="Qualifying vacancies...",
        enabled=True,
    ):
        with redirect_stdout(final_output):
            exit_code = operator_cli.main(delegated)
    text = final_output.getvalue()
    if text:
        print(text, end="", flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
