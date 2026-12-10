from __future__ import annotations

import argparse
import json

from .contracts import FailureKind, SessionState
from .phase1 import _classify_live_response
from .phase10 import ExactFetchOutcome, ExactVacancyRequest, Phase10GroundTruthStore
from .phase15 import (
    PHASE15_REVISION,
    PHASE15_STATE_STOPPED,
    Phase15ProgressStore,
    Phase15SafeReport,
    load_config,
    select_targets,
    validate_phase14_input,
    verify_candidates,
    write_safe_report,
)
from .phase15_browser_spike import (
    BrowserPhase15Fetcher,
    BrowserSpikeError,
    BrowserSpikeInputError,
    _validate_capture,
    require_browser_spike_local,
)
from .phase15_extension_runtime import BrowserNativeNonCircuit403Navigator
from .phase15_extension_spike import (
    DEFAULT_CAPTURE_TIMEOUT_SECONDS,
    DEFAULT_LOOPBACK_PORT,
)


_PROFILE_VALIDATION_URL = "https://hh.ru/applicant/profile/me"
_MAX_SCOPED_CHALLENGE_RECOVERIES = 1


class BrowserNativeScopedChallengeFetcher:
    """Downgrade one vacancy-scoped challenge only after a READY profile recheck."""

    def __init__(self, navigator: BrowserNativeNonCircuit403Navigator) -> None:
        self._navigator = navigator
        self._fetcher = BrowserPhase15Fetcher(navigator)
        self._scoped_recoveries = 0

    @property
    def circuit(self):
        return self._fetcher.circuit

    def fetch(self, request: ExactVacancyRequest) -> ExactFetchOutcome:
        outcome = self._fetcher.fetch(request)
        if (
            outcome.failure is not FailureKind.SESSION_CHALLENGED
            or not self._fetcher.circuit.is_open
            or self._scoped_recoveries >= _MAX_SCOPED_CHALLENGE_RECOVERIES
        ):
            return outcome

        attempts = outcome.attempts + 1
        try:
            session_capture = self._navigator.capture(_PROFILE_VALIDATION_URL)
            _validate_capture(session_capture)
            session_report = _classify_live_response(
                status_code=session_capture.status_code,
                final_url=session_capture.final_url,
                body=session_capture.html,
            )
        except (BrowserSpikeError, BrowserSpikeInputError, OSError):
            return ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, attempts)

        if session_report.state is not SessionState.READY:
            return ExactFetchOutcome(None, FailureKind.SESSION_CHALLENGED, attempts)

        self._scoped_recoveries += 1
        self._fetcher = BrowserPhase15Fetcher(self._navigator)
        return ExactFetchOutcome(None, FailureKind.TRANSPORT_HTTP_FAILED, attempts)


def run_extension_live(
    *,
    config_path: str | None,
    navigator: BrowserNativeNonCircuit403Navigator,
) -> Phase15SafeReport:
    config = load_config(config_path)
    candidates, input_digest = validate_phase14_input(
        handoff_path=config.handoff_path,
        safe_report_path=config.phase14_safe_report_path,
    )
    targets = select_targets(
        candidates,
        excluded_vacancy_ids=config.excluded_vacancy_ids,
        expected_target_count=config.expected_target_count,
    )
    phase10_store = Phase10GroundTruthStore(config.phase10_store_path)
    progress_store = Phase15ProgressStore(config.progress_store_path)

    session_capture = navigator.capture(_PROFILE_VALIDATION_URL)
    _validate_capture(session_capture)
    session_report = _classify_live_response(
        status_code=session_capture.status_code,
        final_url=session_capture.final_url,
        body=session_capture.html,
    )
    if session_report.state is not SessionState.READY:
        failure_counts = (
            {session_report.failure.value: 1} if session_report.failure is not None else {}
        )
        return Phase15SafeReport(
            state=PHASE15_STATE_STOPPED,
            revision=PHASE15_REVISION,
            input_digest=input_digest,
            input_candidate_count=len(candidates),
            excluded_count=len(config.excluded_vacancy_ids),
            target_count=len(targets),
            terminal_count=0,
            live_count=0,
            closed_count=0,
            archived_count=0,
            unresolved_count=0,
            remaining_unattempted_count=len(targets),
            reused_count=0,
            network_requests_performed=1,
            session_state=session_report.state.value,
            circuit_open=session_report.failure
            in {
                FailureKind.SESSION_EXPIRED,
                FailureKind.SESSION_INVALID,
                FailureKind.SESSION_CHALLENGED,
                FailureKind.RATE_LIMITED,
            },
            circuit_failure=session_report.failure.value if session_report.failure else None,
            failure_counts=failure_counts,
        )

    fetcher = BrowserNativeScopedChallengeFetcher(navigator)
    return verify_candidates(
        candidates=targets,
        input_candidate_count=len(candidates),
        excluded_count=len(config.excluded_vacancy_ids),
        input_digest=input_digest,
        phase10_store=phase10_store,
        progress_store=progress_store,
        fetcher=fetcher,
        reuse_ttl=config.reuse_ttl,
        inter_request_delay_seconds=config.inter_request_delay_seconds,
        initial_network_requests=1,
        session_state=SessionState.READY.value,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hh-phase15-extension-live",
        description="Continue durable Phase15 verification through the user-local browser-native extension.",
    )
    parser.add_argument("--config", help="Absolute local Phase15 config path.")
    parser.add_argument("--loopback-port", type=int, default=DEFAULT_LOOPBACK_PORT)
    parser.add_argument("--timeout", type=float, default=DEFAULT_CAPTURE_TIMEOUT_SECONDS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    navigator: BrowserNativeNonCircuit403Navigator | None = None
    try:
        require_browser_spike_local()
        navigator = BrowserNativeNonCircuit403Navigator(
            port=args.loopback_port,
            timeout_seconds=args.timeout,
        )
        with navigator:
            report = run_extension_live(config_path=args.config, navigator=navigator)
        config = load_config(args.config)
        report_path = write_safe_report(config, report)
    except Exception as exc:
        if navigator is not None:
            print(
                "PHASE15_EXTENSION_DIAGNOSTIC="
                + json.dumps(navigator.safe_diagnostics(), sort_keys=True)
            )
        print(f"PHASE15_EXTENSION_LIVE_ERROR={type(exc).__name__}")
        return 2

    print(
        "PHASE15_EXTENSION_DIAGNOSTIC="
        + json.dumps(navigator.safe_diagnostics(), sort_keys=True)
    )
    print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
    print(f"PHASE15_SAFE_REPORT={report_path}")
    return 0 if not report.circuit_open else 2


if __name__ == "__main__":
    raise SystemExit(main())
