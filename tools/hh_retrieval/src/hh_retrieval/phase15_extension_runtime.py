from __future__ import annotations

import json

from .phase15 import Phase15IntegrityError
from .phase15_browser_spike import (
    BrowserCapture,
    BrowserSpikeError,
    BrowserSpikeInputError,
    BrowserSpikeTransportError,
    require_browser_spike_local,
    run_from_config,
)
from .phase15_extension_spike import (
    BrowserNativeExtensionNavigator,
    _capture_diagnostic_branch,
    _parser,
)
from .runtime import LiveNetworkDenied


class BrowserNativeNonCircuit403Navigator(BrowserNativeExtensionNavigator):
    """Keep unclassified exact-vacancy 403 responses unresolved instead of circuiting."""

    def capture(self, url: str) -> BrowserCapture:
        capture = super().capture(url)
        if _capture_diagnostic_branch(capture) == "status_403":
            raise BrowserSpikeTransportError(
                "Browser-native exact vacancy returned an unclassified 403 response."
            )
        return capture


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
            report = run_from_config(
                config_path=args.config,
                navigator=navigator,
                sample_size=args.sample_size,
                control_count=args.control_count,
            )
    except (
        BrowserSpikeError,
        BrowserSpikeInputError,
        LiveNetworkDenied,
        Phase15IntegrityError,
        OSError,
    ) as exc:
        if navigator is not None:
            print(
                "PHASE15_EXTENSION_DIAGNOSTIC="
                + json.dumps(navigator.safe_diagnostics(), sort_keys=True)
            )
        print(f"PHASE15_EXTENSION_SPIKE_ERROR={type(exc).__name__}")
        return 2
    print(
        "PHASE15_EXTENSION_DIAGNOSTIC="
        + json.dumps(navigator.safe_diagnostics(), sort_keys=True)
    )
    print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
    return 0 if report.passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
