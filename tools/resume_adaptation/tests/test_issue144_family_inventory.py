"""Accepted inventory and current JD validation: strictly offline synthetic tests."""
from __future__ import annotations

import hashlib
from copy import deepcopy

import pytest

from resume_adaptation import issue144_family_inventory as inventory
from resume_adaptation.semantic_pool import PoolBlock


def _qualified():
    quote = "Управление клиентскими IT-проектами"
    jd = {"description": quote,
          "evidence_digest": "sha256:" + "a" * 64}
    entry = {"opp": "OPP-0301", "vacancy_id": "146000301",
             "source_family": "it_project_manager", "_ready_dynamic": True,
             "company": "Synthetic", "title": "PM", "accepted_fit": "APPLY",
             "accepted_growth_gaps": [], "cover": "Synthetic cover"}
    entry["requirement_review"] = {
        "opportunity_id": entry["opp"], "vacancy_id": entry["vacancy_id"],
        "source_family": entry["source_family"],
        "jd_sha256": "sha256:" + hashlib.sha256(jd["description"].encode()).hexdigest(),
        "complete_must_have_review": True,
        "family_rationale": "Полная JD требует управления IT-внедрениями; именно это подтверждено master.",
        "requirements": [{"jd_quote": quote, "capability": "delivery_projects",
                          "rationale": "Master прямо подтверждает клиентские IT-внедрения и управление полным циклом.",
                          "fact_refs": list(inventory.CAPABILITIES["delivery_projects"])}],
    }
    return entry, jd


def test_full_accepted_inventory_not_two_vacancy_scope():
    families = inventory.accepted_families()
    assert set(families) == {
        "it_project_manager", "b2b_implementation", "crm_client_delivery",
        "service_delivery", "it_integrations", "horeca_implementation",
        "customer_delivery", "payment_implementation",
    }
    assert {key for key, family in families.items() if family.bound} == {
        "it_project_manager", "b2b_implementation", "crm_client_delivery",
        "service_delivery", "it_integrations", "horeca_implementation",
        "customer_delivery", "payment_implementation",
    }


@pytest.mark.parametrize("source,fingerprint,full_visible_sha256", [
    ("service_delivery",
     "9bab2fed9e310a73255930d478e10fc91e1498c2fc71192b87d037b8b5aca668",
     "sha256:7e416be0a50ebe10543cc25e850468b0a7fdd8bfc398d7e805cf98a535eab931"),
    ("horeca_implementation",
     "a8ced9add467caac057fbb7a3387d90a3cb5a31b20abf6236e20471bb07f163a",
     "sha256:a1925db5968120fc3a53d2dc5dd18fdad05dbced37c852efd6536433d8963ca5"),
    ("customer_delivery",
     "d80481a1d40793c7036cc3e65569b388fae45408cea7892e137a82ae565e6c4d",
     "sha256:51dd687671c17106df5f9b1e1412dce1059eb2c80a26ef6fc5de97103d046017"),
    ("payment_implementation",
     "6c3f48fa731a8e9870784956b8a94efb58b3b448e5d8c94be6399ec890408c5c",
     "sha256:87090ae38ea7e50de04683ef5848632e9f6804ee59c795f1f757178d86245945"),
])
def test_master_v2_verified_pins_use_verification_provenance(
    source, fingerprint, full_visible_sha256,
):
    family = inventory.require_binding(source)
    assert family.family_id == source
    assert family.fingerprint == fingerprint
    assert family.full_visible_sha256 == full_visible_sha256
    assert family.first_used_opp == "VERIFIED_2026-12-04"


@pytest.mark.parametrize("source", [
    "invented_family", "OPP-0245",
])
def test_no_title_only_or_another_source_fallback(source):
    with pytest.raises(PoolBlock, match="FAMILY_IMMUTABLE_BINDING_UNAVAILABLE"):
        inventory.require_binding(source)


def test_explicit_current_jd_quote_maps_only_to_exact_master_refs():
    entry, jd = _qualified()
    evidence = inventory.validate_requirements(entry, jd)
    assert evidence == {"current_jd_1": list(inventory.CAPABILITIES["delivery_projects"])}


@pytest.mark.parametrize("field,value", [
    ("complete_must_have_review", False), ("jd_sha256", "sha256:" + "b" * 64),
    ("opportunity_id", "OPP-0302"), ("vacancy_id", "146000302"),
    ("source_family", "b2b_implementation"),
])
def test_missing_or_rebound_review_blocks(field, value):
    entry, jd = _qualified()
    entry["requirement_review"][field] = value
    with pytest.raises(PoolBlock, match="CURRENT_JD_REQUIREMENT_REVIEW_MISSING"):
        inventory.validate_requirements(entry, jd)


@pytest.mark.parametrize("change,code", [
    ({"jd_quote": "Несуществующая цитата из другой JD"}, "COVERAGE_DRIFT"),
    ({"jd_quote": "short"}, "COVERAGE_DRIFT"),
    ({"capability": "UNPROVEN", "fact_refs": []}, "UNPROVEN_MUST_HAVE"),
    ({"fact_refs": ["MASTER-1319-21c61ae761"]}, "FACTREF_DRIFT"),
    ({"fact_refs": ["MASTER-FAKE"]}, "FACTREF_DRIFT"),
])
def test_unproven_or_wrong_factref_never_passes_as_growth_gap(change, code):
    entry, jd = _qualified()
    entry["requirement_review"]["requirements"][0].update(change)
    with pytest.raises(PoolBlock, match=code):
        inventory.validate_requirements(entry, jd)


def test_one_supported_capability_does_not_hide_explicit_unproven_must_have():
    entry, jd = _qualified()
    jd["description"] += "\nОбязателен опыт государственных контрактов"
    entry["requirement_review"]["jd_sha256"] = "sha256:" + hashlib.sha256(jd["description"].encode()).hexdigest()
    entry["requirement_review"]["requirements"].append({
        "jd_quote": "Обязателен опыт государственных контрактов", "capability": "UNPROVEN",
        "rationale": "В master нет подтверждённого опыта государственных контрактов.",
        "fact_refs": [],
    })
    with pytest.raises(PoolBlock, match="UNPROVEN_MUST_HAVE"):
        inventory.validate_requirements(entry, jd)


@pytest.mark.parametrize("defect", ["omitted", "fragment", "unreviewed", "no_rationale", "no_family_rationale"])
def test_complete_jd_qualifiers_and_explicit_semantic_review_required(defect):
    entry, jd = _qualified()
    full = "Управление клиентскими IT-проектами от пяти лет в банке"
    jd["description"] = full + "\nУсловия работы"
    review = entry["requirement_review"]
    review["jd_sha256"] = "sha256:" + hashlib.sha256(jd["description"].encode()).hexdigest()
    review["requirements"][0]["jd_quote"] = full
    review["requirements"].append({
        "jd_quote": "Условия работы", "capability": "CONTEXT", "fact_refs": [],
        "rationale": "Это заголовок условий, а не требование к профессиональному опыту.",
    })
    if defect == "omitted":
        review["requirements"].pop()
    elif defect == "fragment":
        review["requirements"][0]["jd_quote"] = "Управление клиентскими IT-проектами"
    elif defect == "unreviewed":
        review["requirements"][0]["capability"] = "UNREVIEWED"
    elif defect == "no_rationale":
        review["requirements"][0]["rationale"] = ""
    else:
        review["family_rationale"] = ""
    with pytest.raises(PoolBlock, match="COVERAGE_DRIFT|UNPROVEN_MUST_HAVE|SEMANTIC_REVIEW_MISSING|REQUIREMENT_REVIEW_MISSING"):
        inventory.validate_requirements(entry, jd)


def test_explicit_desirable_or_context_are_not_fabricated_master_evidence():
    entry, jd = _qualified()
    jd["description"] += "\nБудет плюсом опыт работы с CRM"
    review = entry["requirement_review"]
    review["jd_sha256"] = "sha256:" + hashlib.sha256(jd["description"].encode()).hexdigest()
    review["requirements"].append({
        "jd_quote": "Будет плюсом опыт работы с CRM", "capability": "DESIRABLE",
        "fact_refs": [], "rationale": "JD прямо обозначает желательный, не обязательный опыт.",
    })
    assert inventory.validate_requirements(entry, jd) == {
        "current_jd_1": list(inventory.CAPABILITIES["delivery_projects"]),
    }
    review["requirements"][1]["fact_refs"] = list(inventory.CAPABILITIES["delivery_projects"])
    with pytest.raises(PoolBlock, match="CLASSIFICATION_DRIFT"):
        inventory.validate_requirements(entry, jd)


def test_duplicate_or_empty_requirement_map_blocks():
    entry, jd = _qualified()
    requirements = entry["requirement_review"]["requirements"]
    requirements.append(deepcopy(requirements[0]))
    with pytest.raises(PoolBlock, match="COVERAGE_DRIFT"):
        inventory.validate_requirements(entry, jd)
    requirements.clear()
    with pytest.raises(PoolBlock, match="MAPPING_EMPTY"):
        inventory.validate_requirements(entry, jd)



def test_html_jd_preserves_qualifiers_and_excludes_nonvisible_content():
    assert inventory.jd_clauses('<p>Five years <b>in banking</b></p><ul><li>SQL</li></ul>'
                                '<script>hidden</script><style>hidden</style>') == [
        'Five years in banking', '• SQL',
    ]


def test_plain_text_preserves_order_and_multiplicity():
    assert inventory.jd_clauses('SQL\nSQL\nFive years in banking') == [
        'SQL', 'SQL', 'Five years in banking',
    ]


def test_it_integrations_live_verified_pin():
    family = inventory.require_binding("it_integrations")
    assert family.fingerprint == "54eac4142e246844365c29128318a24d7fdbf39c6a612354d0d3270da8f06f48"
    assert family.full_visible_sha256 == "sha256:d3d0a2121700730b062b0a32e162f4830e6d376eb312a5029c0e8699e8ed5ab5"
    assert family.first_used_opp == "VERIFIED_2026-12-07"
