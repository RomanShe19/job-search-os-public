"""Synthetic tests; live production evidence is independently required."""
import hashlib

import pytest

from resume_adaptation.batch_execution import BatchSystemicStop
from resume_adaptation.semantic_native_host import NativeSource


class ReadPort:
    def __init__(self, *, unknown=False, duplicate=False):
        self.unknown, self.duplicate = unknown, duplicate

    def read(self, *, spreadsheet_id, range_a1, value_render_option):
        if range_a1 == "Pipeline!Y2:Y996":
            return [["OPP-0064"]] * (2 if self.duplicate else 1)
        row = [""] * 39
        row[24] = "OPP-0064"
        row[38] = self.unknown
        return [row]


def test_native_source_preserves_duplicate_rows_for_operator_stop():
    source = NativeSource({}, ReadPort(duplicate=True))
    assert len(source.pipeline_rows("OPP-0064")) == 2


def test_native_source_rejects_critical_unknown():
    source = NativeSource({}, ReadPort(unknown=True))
    with pytest.raises(BatchSystemicStop, match="CRITICAL_UNKNOWN"):
        source.pipeline_rows("OPP-0064")


@pytest.mark.parametrize("defect", ["description", "title", "company", "archived"])
def test_native_source_rejects_reviewed_jd_drift(monkeypatch, defect):
    description = "Synthetic original JD"
    item = {"vacancy_id": "134674373", "title": "Title", "company": "Company",
            "jd_sha256": "sha256:" + hashlib.sha256(description.encode()).hexdigest(),
            "evidence_refs": {}, "unsupported_central": [], "qualification_reviewed": True}
    actual = {"evidence_status": "LIVE", "title": "Title", "company": "Company",
              "description": description, "observed_at": "2026-10-11T00:00:00Z"}
    actual["evidence_status" if defect == "archived" else defect] = "changed"
    monkeypatch.setattr("resume_adaptation.semantic_native_host.scan",
                        lambda *args: {"stop_reason": None, "rows": [actual]})
    source = NativeSource({"items": {"OPP-0064": item}}, ReadPort())
    with pytest.raises(BatchSystemicStop, match="REVIEWED_JD_DRIFT"):
        source.fresh_qualified_jd("OPP-0064")


def test_native_source_keeps_unconfirmed_user_mechanics_blocking(monkeypatch):
    from resume_adaptation.semantic_pool import PoolBlock
    description = "Synthetic original JD"
    item = {"vacancy_id": "134674373", "title": "Title", "company": "Company",
            "jd_sha256": "sha256:" + hashlib.sha256(description.encode()).hexdigest(),
            "evidence_refs": {"delivery": ["MASTER-1"]}, "unsupported_central": [],
            "qualification_reviewed": True, "user_owned_requirements": ["calls"],
            "user_owned_confirmed": [], "desirable_requirements": ["seo"]}
    actual = {"evidence_status": "LIVE", "title": "Title", "company": "Company",
              "description": description, "observed_at": "2026-10-11T00:00:00Z"}
    monkeypatch.setattr("resume_adaptation.semantic_native_host.scan",
                        lambda *args: {"stop_reason": None, "rows": [actual]})
    jd = NativeSource({"items": {"OPP-0064": item}}, ReadPort()).fresh_qualified_jd("OPP-0064")
    assert jd.desirable_requirements == frozenset({"seo"})
    with pytest.raises(PoolBlock, match="USER_OWNED_MECHANIC_UNCONFIRMED"):
        jd.validate(frozenset({"MASTER-1"}))


def test_native_source_rejects_unknown_per_opp_family():
    source = NativeSource(
        {"items": {"OPP-0244": {}},
         "families": {"OPP-0244": {"slot": {"hh_resume_id": "exact-1"}}}},
        ReadPort(),
    )
    with pytest.raises(BatchSystemicStop, match="NATIVE_HOST_PER_OPP_FAMILY_MISSING"):
        source._family("OPP-0245")
