from __future__ import annotations

import sys
from typing import Sequence

from . import operator_cli
from .operator_models import ReasonCode
from .qualification_state import (
    QualificationStateError,
    default_qualification_root,
    validate_qualification_root,
)
from .qualification_work_state import ProcessBusyError, assert_process_available


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    parsed = operator_cli.build_arg_parser().parse_args(args)
    if parsed.command in {"run", "recover"}:
        try:
            qroot = validate_qualification_root(
                parsed.qualification_root or default_qualification_root()
            )
            assert_process_available(qroot)
        except ProcessBusyError:
            return operator_cli._emit_safe_failure(
                ReasonCode.OPERATOR_BUSY,
                machine=parsed.json,
            )
        except QualificationStateError:
            return operator_cli._emit_safe_failure(
                ReasonCode.LOCAL_STATE_INVALID,
                machine=parsed.json,
            )
    return operator_cli.main(args)


if __name__ == "__main__":
    raise SystemExit(main())
