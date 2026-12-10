from pathlib import Path

import hh_retrieval.phase9 as phase9
import hh_retrieval.phase9_cli as phase9_cli
from hh_retrieval.phase8 import load_manifest as load_phase8_manifest

PHASE8_PATH = (Path(__file__).resolve().parents[1] / "config/phase8_scope_v1.json")
PLAN_V2_PATH = (Path(__file__).resolve().parents[1] / "config/phase9_representative_plan_v2.json")
EXPECTED_V2_FINGERPRINT = (
    "sha256:392bb3ee0e268dcb796865450e0d078616f994e6c6ec48b9d844b656eb8cb21f"
)


def test_phase9_v2_plan_fingerprint_is_golden() -> None:
    manifest = load_phase8_manifest(PHASE8_PATH)
    plan = phase9_cli.load_plan_v2(PLAN_V2_PATH, phase8_manifest=manifest)
    assert phase9.plan_fingerprint(plan) == EXPECTED_V2_FINGERPRINT
