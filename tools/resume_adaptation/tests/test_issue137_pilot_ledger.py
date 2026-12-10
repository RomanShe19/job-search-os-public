"""Adversarial guards for #137 eight-family evidence ledger.

A suggested family is NOT verified mandatory fit or an application.
"""
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
LEDGER = ROOT / "research/process/HH_ISSUE137_P2_25_JD_FAMILY_LEDGER_2026-10-09.json"
MASTER = ROOT / "tools/resume_adaptation/fixtures/master_v2_exact_structure_2026-10-06.json"


def test_pilot_ledger_exact_source_count_and_evidence_classes():
    evidence = json.loads(LEDGER.read_text(encoding="utf-8"))
    m = evidence["metrics"]
    rows = evidence["rows"]
    assert evidence["issue"] == 137
    assert len(rows) == m["sample_count"] == 29
    assert len({r["opp"] for r in rows}) == 29
    live = [r for r in rows if r["source_status"] == "LIVE_AT_AUTHENTICATED_CAPTURE"]
    other = [r for r in rows if r["source_status"] != "LIVE_AT_AUTHENTICATED_CAPTURE"]
    assert len(live) == m["captured_live_at_2026_10_08"] == 25
    assert len(other) == m["restricted_or_unverified"] == 4
    assert len([r for r in live if r["qualification"] == "P6_VERIFIED_READY"]) == 2
    assert {r["opp"] for r in live if r["qualification"] == "P6_VERIFIED_READY"} == {
        "OPP-0057", "OPP-0067",
    }
    assert all(r["qualification"] != "P6_VERIFIED_READY" for r in other)
    assert evidence["sends"] == 0
    assert evidence["sheet_writes"] == 0


def test_candidate_family_is_explicitly_not_qualified_fit():
    evidence = json.loads(LEDGER.read_text(encoding="utf-8"))
    fams = evidence["family_specs"]
    rows = evidence["rows"]
    ids = {x["family_id"] for x in fams}
    assert len(ids) == 8 and len(fams) == 8
    assert all(x["not_a_fit_claim"] for x in fams)
    assigned = [r for r in rows if r["primary_candidate_family"]]
    assert len(assigned) == evidence["metrics"]["candidate_top1_count"] == 20
    assert all(r["primary_candidate_family"] in ids for r in assigned)
    assert evidence["metrics"]["candidate_top1_not_qualified"] is True
    assert evidence["metrics"]["qualified_top1_coverage_not_measured"] is True
    assert evidence["metrics"]["verified_ready_in_25_sample_fraction"] == 2 / 25
    assert len([r for r in rows if r["qualification"] == "P6_VERIFIED_READY"]) == 2
    assert all(r["qualification"] != "P6_VERIFIED_READY" for r in rows
               if r["opp"] in {"OPP-0076", "OPP-0100", "OPP-0060", "OPP-0083", "OPP-0037"})


def test_all_eight_family_fact_refs_present_in_exact_accepted_master():
    evidence = json.loads(LEDGER.read_text(encoding="utf-8"))
    paragraphs = json.loads(MASTER.read_text(encoding="utf-8"))["paragraphs"]
    for family in evidence["family_specs"]:
        refs = family["master_fact_paragraph_ids"]
        assert refs and len(refs) == len(set(refs))
        assert all(type(idx) is int and 0 <= idx < len(paragraphs)
                   and paragraphs[idx]["text"].strip() for idx in refs)
        assert family["scope_exclusion"]


def test_opp0052_new_live_jd_central_gap_is_hold_not_auto_ready():
    """A valid updated HH vacancy can still miss hard requirements."""
    evidence = json.loads(LEDGER.read_text(encoding="utf-8"))
    row = next(x for x in evidence["rows"] if x["opp"] == "OPP-0052")
    assert row["vacancy_id"] == "136638058"
    assert row["rechecked_live_on"] == "2026-10-09"
    assert row["qualification"] == "CENTRAL_GAP_OR_SOURCE_DRIFT_HOLD"
    assert "Excel" in row["hold_reason"] and "Outlook" in row["hold_reason"]
    assert row["primary_candidate_family"] == "it_project_manager"
    assert row["qualification"] != "P6_VERIFIED_READY"
