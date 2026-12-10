"""P7 trusted production assembly: synthetic denial and snapshot contract tests.

These tests never instantiate real HH or connected Google Sheets transports.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from resume_adaptation import semantic_p7_connected_backend as connected
from resume_adaptation.issue130_master_projection import MASTER_V2_HASH
from resume_adaptation.semantic_authorized_submit import ApprovedTarget, P7Stop, SendAuthority
from resume_adaptation.semantic_sheets_host import SPREADSHEET_ID

TARGET = ApprovedTarget("OPP-0064", "134674373", "Полилог, КГ", "Руководитель проектов (ИТ)")
RESUME = "3fbdc248ff1139aefa0039ed1f6e733162764b"
FULL = "sha256:" + "a" * 64
COVER = "Здравствуйте!\n\nТестовый согласованный текст.\n\nС уважением."
SUB = "SUB-0022"
REF = "resume-snapshot:v2:OPP-0064:RSNAP2-" + "a" * 64 + ":sha256:" + "b" * 64


class FakePort:
    def __init__(self):
        self.log = []
        self.formula = '=IF(Y2="","","Готова")'
        self.row = [""] * 39
        self.row[1] = TARGET.company
        self.row[2] = TARGET.vacancy_title
        self.row[6] = "https://hh.ru/vacancy/" + TARGET.vacancy_id
        self.row[7] = date.today().strftime("%d.%m.%Y")
        self.row[16] = "Готова"
        self.row[18] = (
            f"HH_POOL | it_project_delivery:v1 | hh_id={RESUME}"
            f" | full={FULL} | master={MASTER_V2_HASH}"
        )
        self.row[19] = COVER
        self.row[20] = "К отклику"
        self.row[24] = TARGET.opportunity_id
        self.row[38] = "FALSE"

    def read(self, *, spreadsheet_id, range_a1, value_render_option):
        assert spreadsheet_id == SPREADSHEET_ID
        if range_a1 == "Pipeline!Y2:Y996":
            return [[TARGET.opportunity_id]]
        if range_a1 == "Pipeline!A2:AM2":
            return [self.row[:]]
        if range_a1 == "Pipeline!Q2:Q2":
            assert value_render_option == "FORMULA"
            return [[self.formula]]
        if range_a1 == "ApplicationLog!A2:I1000":
            return self.log
        raise AssertionError(f"unexpected read: {range_a1}")


class FakeNative:
    def __init__(self):
        self.intent_calls = []

    def persist_intent_once(self, *args):
        self.intent_calls.append(args)


@pytest.fixture
def configured(monkeypatch, tmp_path):
    def fake_source(packet, port):
        return SimpleNamespace(master=SimpleNamespace(
            snapshot=SimpleNamespace(facts={"master-fact": True}),
        ))
    monkeypatch.setattr(connected, "NativeSource", fake_source)
    packet = {
        "family": {
            "family_id": "it_project_delivery", "version": 1,
            "professional_title": "Менеджер проектов",
            "slot": {
                "hh_resume_id": RESUME, "title": "Менеджер проектов",
                "state": "FROZEN_ACTIVE", "full_visible_sha256": FULL,
                "master_sha256": MASTER_V2_HASH, "history_scope": "HH_AND_SHEETS_VERIFIED",
                "first_used_opp": "OPP-0011", "full_visible_verified": True,
            },
            "core_requirements": ["delivery"], "fact_refs": ["master-fact"],
        },
        "items": {TARGET.opportunity_id: {}},
    }
    native = FakeNative()
    backend = connected.ConnectedP7Backend(packet, FakePort(), native, tmp_path)
    return backend, native


def authority():
    now = datetime.now(timezone.utc)
    return SendAuthority(
        targets=(TARGET,),
        presented_at=(now - timedelta(minutes=5)).isoformat(),
        approved_at=(now - timedelta(minutes=4)).isoformat(),
        expires_at=(now + timedelta(hours=1)).isoformat(),
        source="USER_CHAT_EXACT_ALLOWLIST_SEND",
        intent="IRREVERSIBLE_HH_SUBMIT", max_sends=1,
    )


def test_no_authority_returns_without_touching_any_transport():
    result = connected.run_trusted_p7(
        packet={}, port=None, installed_root=None, state_root=None,
        authority=None, trusted_user_decision=None,
    )
    assert result["status"] == "AUTHORIZATION_PENDING"
    assert result["submit_attempts"] == 0


def test_untrusted_consent_rejected_before_any_native_host(monkeypatch):
    def bomb(*args, **kwargs):
        raise AssertionError("must not instantiate native host")
    monkeypatch.setattr(connected, "NativeP7HH", bomb)
    with pytest.raises(P7Stop, match="EXPLICIT_USER_SEND_AUTHORITY_UNVERIFIED"):
        connected.run_trusted_p7(
            packet={"items": {}}, port=None, installed_root=None, state_root=None,
            authority=authority(), trusted_user_decision=None,
        )


def test_packet_scope_mismatch_rejected_before_any_native_host(monkeypatch):
    def bomb(*args, **kwargs):
        raise AssertionError("must not instantiate native host")
    monkeypatch.setattr(connected, "NativeP7HH", bomb)
    with pytest.raises(P7Stop, match="PACKET_NOT_EXACT_APPROVED_ALLOWLIST"):
        connected.run_trusted_p7(
            packet={"items": {}}, port=None, installed_root=None, state_root=None,
            authority=authority(), trusted_user_decision=lambda record: True,
        )


def test_prepared_sheet_exact_family_cover_q_and_fresh_h(configured):
    backend, _ = configured
    assert backend._prepared_sheet(TARGET, COVER) == ("Готова", backend.sheets.port.formula)
    assert backend.current_pipeline("OPP-0064")[0]["vacancy_id"] == TARGET.vacancy_id


@pytest.mark.parametrize("mutation", [
    "wrong_cover", "wrong_family", "wrong_q", "wrong_formula", "stale_h", "wrong_vacancy",
])
def test_prepared_sheet_fail_closed(configured, mutation):
    backend, _ = configured
    port = backend.sheets.port
    if mutation == "wrong_cover":
        port.row[19] = "OTHER"
    elif mutation == "wrong_family":
        port.row[18] += " extra"
    elif mutation == "wrong_q":
        port.row[16] = "На проверке"
    elif mutation == "wrong_formula":
        port.formula = "=SUM(1,2)"
    elif mutation == "stale_h":
        port.row[7] = "01.01.2020"
    elif mutation == "wrong_vacancy":
        port.row[6] = "https://hh.ru/vacancy/123456789"
    with pytest.raises(P7Stop):
        backend._prepared_sheet(TARGET, COVER)


def test_durable_intent_rechecks_formula_and_applicationlog(configured):
    backend, native = configured
    backend._proof[TARGET.opportunity_id] = SimpleNamespace(
        cover_text=COVER, q_value="Готова",
        q_formula=backend.sheets.port.formula,
    )
    backend.persist_intent_once(TARGET, SUB, REF)
    assert native.intent_calls == [(TARGET, SUB, REF)]
    backend.sheets.port.log.append([SUB, TARGET.opportunity_id] + [""] * 7)
    with pytest.raises(P7Stop, match="APPLOG_ALREADY_PRESENT"):
        backend.persist_intent_once(TARGET, SUB, REF)
    assert len(native.intent_calls) == 1


def test_snapshot_v2_calls_existing_store_and_canonical_spec_hash(configured, monkeypatch):
    backend, _ = configured
    proof = SimpleNamespace(
        hh_resume_id=RESUME, family_fingerprint="sha256:" + "e" * 64,
        master_hash=MASTER_V2_HASH, full_visible_payload={"schema_version": 2},
        full_visible_hash=FULL,
    )
    backend._proof[TARGET.opportunity_id] = proof
    seen = {}

    class Store:
        def freeze(self, **kwargs):
            seen.update(kwargs)
            return SimpleNamespace(resume_version=REF)
        def resolve(self, reference, *, expected_opportunity_id, expected_submission_id):
            assert (reference, expected_opportunity_id, expected_submission_id) == (
                REF, TARGET.opportunity_id, SUB,
            )
            return SimpleNamespace(
                content=b"snapshot-content", vacancy_id=TARGET.vacancy_id,
                full_visible_hash=FULL,
                source_fork_fingerprint=proof.family_fingerprint,
                master_hash=MASTER_V2_HASH,
            )

    monkeypatch.setattr(backend.__class__, "_snapshot_store", lambda self: Store())
    assert backend.freeze_v2(TARGET, proof, SUB) == REF
    assert seen["source_fork_fingerprint"] == proof.family_fingerprint
    assert seen["adaptation_spec_hash"].startswith("sha256:")
    assert len(seen["adaptation_spec_hash"]) == 71
    assert seen["adaptation_spec_id"] == "RAS-P7-FROZEN-SEMANTIC-REUSE"
    resolved = backend.resolve_v2(REF, TARGET.opportunity_id, SUB)
    assert resolved["content_sha256"] == hashlib.sha256(b"snapshot-content").hexdigest()


def test_real_full_visible_snapshot_v2_roundtrip(configured):
    """Exercise actual jobsync_quality v2 owner, not a monkeypatched Store."""
    backend, _ = configured
    payload = {
        "schema_version": 2,
        "target_title": "Synthetic Project Manager",
        "profile": ["Synthetic approved test profile"],
        "portfolio": ["example.invalid/synthetic"],
        "skills": ["Project delivery"],
        "experience": [
            {
                "company": f"Synthetic employer {i}",
                "location_url": None,
                "start_date": "2020-01-01",
                "end_date": "2021-01-01",
                "historical_title": "Synthetic role",
                "blocks": ["Synthetic responsibilities only"],
            }
            for i in range(5)
        ],
        "education": [{"blocks": ["Synthetic education"]}],
        "courses": [{"blocks": ["Synthetic course"]}],
        "languages": [{"blocks": ["Synthetic language", "Basic"]}],
    }
    blob = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    digest = "sha256:" + hashlib.sha256(blob).hexdigest()
    family_fingerprint = "sha256:" + hashlib.sha256(RESUME.encode()).hexdigest()
    proof = SimpleNamespace(
        hh_resume_id=RESUME,
        family_fingerprint=family_fingerprint,
        master_hash=MASTER_V2_HASH,
        full_visible_payload=payload,
        full_visible_hash=digest,
    )
    backend._proof[TARGET.opportunity_id] = proof

    ref = backend.freeze_v2(TARGET, proof, SUB)
    assert ref.startswith("resume-snapshot:v2:OPP-0064:RSNAP2-")
    first = backend.resolve_v2(ref, TARGET.opportunity_id, SUB)
    assert first["source_fork_fingerprint"] == family_fingerprint
    assert first["content_sha256"] == digest.removeprefix("sha256:")
    assert first["full_visible_hash"] == digest
    assert first["master_hash"] == MASTER_V2_HASH
    # Freeze same exact immutable content again is idempotent; no live send.
    assert backend.freeze_v2(TARGET, proof, SUB) == ref
    with pytest.raises(Exception, match="OPPORTUNITY_MISMATCH"):
        backend.resolve_v2(ref, "OPP-0065", SUB)


def test_production_pre_send_uses_exact_popup_not_legacy_form(configured, monkeypatch):
    """P7 must never return to /applicant/vacancy_response after chooser success."""
    from dataclasses import replace

    backend, _ = configured
    # The production pre-send verifies exact packet identity BEFORE any HH call.
    # Populate the synthetic fixture with the matching reviewed target.
    backend.packet["items"][TARGET.opportunity_id] = {
        "vacancy_id": TARGET.vacancy_id,
        "title": TARGET.vacancy_title,
        "company": TARGET.company,
    }
    payload = {"schema_version": 2, "target_title": "Synthetic"}
    digest = connected._digest(json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8"))
    # The real backend resolves families by OPP; the compatibility alias
    # alone does not alter the slot used by pre_send or _prepared_sheet.
    actual = backend._family(TARGET.opportunity_id)
    updated = replace(
        actual, slot=replace(actual.slot, full_visible_sha256=digest),
    )
    backend.families_by_opp[TARGET.opportunity_id] = updated
    backend.family = updated
    backend.sheets.port.row[18] = backend.sheets.port.row[18].replace(FULL, digest)
    fingerprint = connected._digest(RESUME.encode("utf-8"))
    popup = SimpleNamespace(
        vacancy_id=TARGET.vacancy_id,
        target_fingerprint=fingerprint,
        selected_resume_id=RESUME,
        cover_sha256=connected._digest(COVER.encode("utf-8")),
        selected_state_ref="sha256:" + "c" * 64,
        resume_option_count=2,
    )
    calls = []
    def hh_form(opp, vacancy):
        calls.append((opp, vacancy))
        return {
            "vacancy_id": vacancy, "vacancy_title": TARGET.vacancy_title,
            "already_applied": False, "selected_resume_id": RESUME,
        }
    backend.source = SimpleNamespace(
        master=SimpleNamespace(snapshot=SimpleNamespace(facts={"master-fact": True})),
        reviewed_cover=lambda *_: (COVER, {"state": "TEST"}),
        fresh_qualified_jd=lambda *_: SimpleNamespace(observed_at=datetime.now(timezone.utc).isoformat()),
        observed_frozen_resume=lambda *_: {
            "hh_resume_id": RESUME, "full_visible_sha256": digest,
            "full_visible_verified": True,
        },
        hh_form=hh_form,
        prepared={TARGET.opportunity_id: popup},
        fresh={TARGET.opportunity_id: {"vacancy_id": TARGET.vacancy_id,
            "title": TARGET.vacancy_title, "company": TARGET.company, "description": "Exact JD"}},
    )
    monkeypatch.setattr(
        connected, "route_family",
        lambda *_, **__: SimpleNamespace(
            hh_resume_id=RESUME, full_visible_sha256=digest,
        ),
    )
    monkeypatch.setattr(
        connected, "_read_full_visible",
        lambda *_: (SimpleNamespace(resume=object()), {}),
    )
    monkeypatch.setattr(connected, "full_visible_resume_hash", lambda _: digest)
    monkeypatch.setattr(connected, "full_visible_payload", lambda _: payload)
    # Production pre_send must not call the obsolete response-form inspection.
    # Check the actual method instead of monkeypatching a deleted import.
    assert "inspect_form" not in backend.pre_send.__code__.co_names
    proof = backend.pre_send(TARGET)
    from hh_retrieval.action3_jd_invalidation import compute_normalized_jd_sha256
    assert proof.accepted_exact_jd_sha256 == compute_normalized_jd_sha256(
        vacancy_id=TARGET.vacancy_id, title=TARGET.vacancy_title,
        company_name=TARGET.company, description="Exact JD")
    assert proof.already_applied is False
    assert proof.hh_resume_id == RESUME
    assert proof.cover_sha256 == popup.cover_sha256
    assert calls == [(TARGET.opportunity_id, TARGET.vacancy_id)]
    assert backend._proof[TARGET.opportunity_id] is proof
    # A mismatch must stop before any submission or durable intent.
    popup.cover_sha256 = "sha256:" + "0" * 64
    with pytest.raises(P7Stop, match="P7_NATIVE_POPUP_PRE_SEND_NOT_EXACT"):
        backend.pre_send(TARGET)


def test_p7_distinct_families_scoped_to_exact_opps(configured):
    backend, _ = configured
    from copy import deepcopy
    first = deepcopy(backend.packet["family"])
    other = deepcopy(first)
    other["family_id"] = "b2b_integrations"
    other["professional_title"] = "Менеджер B2B-внедрений и интеграций"
    other["slot"]["title"] = other["professional_title"]
    other["slot"]["hh_resume_id"] = "abcdef0123456789abcdef0123456789abcd1234"
    packet = {"items": {"OPP-0244": {}, "OPP-0245": {}},
              "families": {"OPP-0244": other, "OPP-0245": first}}
    backend2 = connected.ConnectedP7Backend(packet, backend.port, backend.native, backend.state_root)
    assert backend2._family("OPP-0244").slot.hh_resume_id != backend2._family("OPP-0245").slot.hh_resume_id
    with pytest.raises(P7Stop, match="P7_OPP_FAMILY_MISSING"):
        backend2._family("OPP-0064")
    bad = deepcopy(packet)
    del bad["families"]["OPP-0245"]
    with pytest.raises(P7Stop, match="P7_PER_OPP_FAMILY_SCOPE_INVALID"):
        connected.ConnectedP7Backend(bad, backend.port, backend.native, backend.state_root)
