from __future__ import annotations

import argparse
import json
from pathlib import Path

from hh_retrieval.bootstrap import SessionMaterial
from hh_retrieval.operational_runtime import load_session_material
from hh_retrieval.phase15_secret import Phase15SecretError
from hh_retrieval.runtime import LiveNetworkDenied, RuntimePolicy

from .hh_curl_inventory_probe import (
    HHCurlInventoryProbeError,
    MAX_SAMPLE_RESUMES,
    stopped_safe_report,
)
from .hh_curl_inventory_probe_v2 import run_hh_curl_inventory_probe
from .runtime_binding import assert_hh_runtime_package_binding


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="resume-adaptation-hh-curl-inventory-probe",
        description=(
            "Run one bounded user-local GET-only HH applicant resume inventory probe using "
            "the existing DPAPI-sealed Copy-as-cURL/cookie session material."
        ),
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Explicitly enable the bounded authenticated HH GET-only probe.",
    )
    parser.add_argument(
        "--ack-platform-risk",
        action="store_true",
        help="Confirm the existing project-level HH platform-risk decision locally.",
    )
    parser.add_argument(
        "--sample-limit",
        type=int,
        default=MAX_SAMPLE_RESUMES,
        help=f"Number of own resume resources to sample, 1..{MAX_SAMPLE_RESUMES}.",
    )
    parser.add_argument(
        "--output",
        help="Optional local path for the sanitized report. Raw authenticated bodies are never written.",
    )
    return parser


def _emit(payload: dict[str, object], *, output: str | None) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    if output:
        path = Path(output).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
    print(text)


def _sanitized_session_diagnostics(material: SessionMaterial) -> dict[str, object]:
    return {
        "parsed_host": material.host,
        "source_kind": material.source_kind.value,
        "cookie_count": len(material.cookies),
        "auth_cookie_signal": "hhtoken" in material.cookies,
        "preserved_header_names": sorted(material.headers),
    }


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    policy = RuntimePolicy(
        execution_mode="local",
        live_hh_enabled=bool(args.live),
        platform_risk_acknowledged=bool(args.ack_platform_risk),
    )

    diagnostics: dict[str, object] | None = None
    try:
        assert_hh_runtime_package_binding()
        material = load_session_material()
        diagnostics = _sanitized_session_diagnostics(material)
        report = run_hh_curl_inventory_probe(
            material,
            policy=policy,
            sample_limit=args.sample_limit,
        )
    except HHCurlInventoryProbeError as exc:
        _emit(stopped_safe_report(exc.code, diagnostics=diagnostics), output=args.output)
        return 2
    except Phase15SecretError:
        _emit(stopped_safe_report("LOCAL_SESSION_VAULT_NOT_READY"), output=args.output)
        return 2
    except LiveNetworkDenied:
        _emit(
            stopped_safe_report("LOCAL_NETWORK_POLICY_BLOCKED", diagnostics=diagnostics),
            output=args.output,
        )
        return 2
    except Exception:
        # Keep unexpected diagnostics secret-safe: session/cURL/response details must not escape.
        _emit(stopped_safe_report("UNEXPECTED_LOCAL_PROBE_FAILURE"), output=args.output)
        return 1

    payload = report.as_dict()
    _emit(payload, output=args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
