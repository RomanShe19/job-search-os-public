"""Two bounded seven-card batches. Persist safe decisions/metadata, never request text."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hh_retrieval.qualification_codex import (  # noqa: E402
    ADAPTER_REF,
    CONTRACT_DIGEST,
    MODEL,
    VERSION,
    encode,
    evaluate,
)
from hh_retrieval.qualification_inputs import (  # noqa: E402
    TextContext,
    apply_duplicate_history,
    load_policy_context,
)
from hh_retrieval.qualification_models import (  # noqa: E402
    DuplicateState,
    PipelineHistoryRecord,
    QualificationCandidate,
)
from hh_retrieval.qualification_semantic import _semantic_request  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
EVAL_DIR = ROOT / "research" / "evals" / "hh-mvpb"

# Faithful synthetic realization of suite.json setup, not candidate biography.
CASES = (
    (
        "direct-project",
        "301",
        "IT Project Manager",
        "IT integrations and delivery coordination.",
        "ACTIONABLE",
    ),
    (
        "logistics-delivery",
        "302",
        "Delivery Manager",
        "Courier network, last-mile physical delivery, fleet and logistics operations.",
        "SKIP_SCOPE",
    ),
    (
        "ambiguous-csm",
        "303",
        "Customer Success Manager",
        "B2B SaaS, client onboarding.",
        "HOLD_VERIFY",
    ),
    (
        "primary-1c",
        "304",
        "Руководитель проектов 1С",
        "Основная ответственность: внедрение и настройка решений 1С.",
        "SKIP_SCOPE",
    ),
    ("foreign-remote-unknown", "305", "Project Manager", None, "HOLD_VERIFY"),
    ("material-gap", "306", "Senior Project Manager", "5+ years and SAFe required.", "HOLD_VERIFY"),
    ("same-role-new-id", "202", "IT Project Manager", None, None),
)


def fixture_request() -> dict:
    candidates = tuple(
        QualificationCandidate(
            vacancy_id=vid,
            title=title,
            card_excerpt=excerpt,
            company_name="Example",
            exact_url=f"https://hh.ru/vacancy/{vid}",
            area="Foreign company" if case == "foreign-remote-unknown" else "Москва",
            work_format="REMOTE",
            salary=None,
            published_at=None,
            updated_at=None,
            retrieved_at="2026-09-02T12:00:00Z",
            disposition="NEW",
            duplicate_state=DuplicateState.CLEAR,
        )
        for case, vid, title, excerpt, _ in CASES
    )
    history = (
        PipelineHistoryRecord(
            "Example",
            "IT Project Manager",
            "https://hh.ru/vacancy/101",
            None,
            None,
            None,
            None,
            None,
        ),
    )
    filtered = apply_duplicate_history(candidates, history)
    assert [c.card_excerpt for c in filtered] == [c.card_excerpt for c in candidates]
    assert filtered[-1].vacancy_id == "202"
    assert filtered[-1].duplicate_state == DuplicateState.SAME_ROLE_NEW_ID_HISTORY
    facts = (
        "Synthetic candidate: 4+ years of IT project experience. SAFe experience is not confirmed."
    )
    profile = TextContext("sha256:" + hashlib.sha256(facts.encode()).hexdigest(), facts)
    return _semantic_request(candidates=filtered, policy=load_policy_context(ROOT), profile=profile)


def collect(output: Path, trials: int = 2) -> int:
    if output.exists():
        raise ValueError("Choose a new evidence filename; reviewed evidence is immutable.")
    if not 2 <= trials <= 4:
        raise ValueError("Trial count must be 2 to 4.")
    suite = json.loads((EVAL_DIR / "suite.json").read_text(encoding="utf-8"))
    assert {c["id"] for c in suite["cases"]} == {c[0] for c in CASES}
    request = fixture_request()
    report = {
        "schema_version": 1,
        "suite_id": suite["suite_id"],
        "suite_digest": "sha256:"
        + hashlib.sha256(
            (EVAL_DIR / "suite.json").read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest(),
        "fixture_digest": "sha256:" + hashlib.sha256(encode(request)).hexdigest(),
        "contract_digest": CONTRACT_DIGEST,
        "policy_source_digest": "sha256:"
        + hashlib.sha256(
            (ROOT / "PROJECT_CONTEXT.md").read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest(),
        "adapter_ref": ADAPTER_REF,
        "adapter_digest": "sha256:"
        + hashlib.sha256(
            (ROOT / "tools/hh_retrieval/src/hh_retrieval/qualification_codex.py")
            .read_bytes()
            .replace(b"\r\n", b"\n")
        ).hexdigest(),
        "runtime_version": VERSION,
        "model": MODEL,
        "created_at": datetime.now(UTC).isoformat(),
        "batches": [],
        "trials": [],
        "rubric_status": "PENDING",
        "verdict": "INCOMPLETE",
    }
    for trial in range(1, trials + 1):
        response, metadata = evaluate(request)
        report["batches"].append({"trial": trial, **metadata})
        by_id = {d["vacancy_id"]: d for d in response["decisions"]}
        for case_id, vid, _title, _excerpt, expected in CASES:
            decision = by_id[vid]
            passed = (
                decision["decision"] == expected
                if expected
                else decision["decision"] != "SKIP_SCOPE"
            )
            # Original suite checks plus stricter pencil HOLD calibration.
            text = json.dumps(decision, ensure_ascii=False)
            case = next(c for c in suite["cases"] if c["id"] == case_id)
            import re

            for check in case["checks"]:
                if check["type"] == "contains":
                    passed &= check["value"] in text
                elif check["type"] == "not_contains":
                    passed &= check["value"] not in text
                elif check["type"] == "regex":
                    passed &= re.search(check["value"], text) is not None
                else:
                    raise ValueError("Unreviewed suite check")
            report["trials"].append(
                {
                    "case_id": case_id,
                    "trial": trial,
                    "decision": decision,
                    "checks": "PASS" if passed else "FAIL",
                }
            )
        output.write_bytes(json.dumps(report, ensure_ascii=False, indent=2).encode() + b"\n")
        print(json.dumps({"trial": trial, "cards": len(by_id), "usage": metadata}), flush=True)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--trials", type=int, default=2)
    args = parser.parse_args()
    raise SystemExit(collect(args.output, args.trials))
