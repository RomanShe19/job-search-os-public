"""Accepted ADR-137 family inventory, independent of consumed P7 target scope.

The eight-family audit establishes profiles, NOT JD fit. All 8/8 profiles have
repository-safe immutable identity/hash bindings. Missing bindings are a HOLD,
never inferred from title or filled using another family's HH resume ID.
"""
from __future__ import annotations

from html.parser import HTMLParser
import re
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .issue130_master_projection import load_issue130_master_projection
from .semantic_pool import PoolBlock

INVENTORY_SOURCE = "research/process/HH_ISSUE137_P2_25_JD_FAMILY_LEDGER_2026-10-09.json"
AUDIT_SOURCE = "research/process/HH_ISSUE137_EIGHT_FAMILY_PILOT_AUDIT_2026-10-09.md"


@dataclass(frozen=True)
class FamilyBinding:
    inventory_id: str
    family_id: str
    title: str
    fingerprint: str | None = None
    full_visible_sha256: str | None = None
    # Legacy name: non-empty binding provenance; verified pins need not claim a send.
    first_used_opp: str | None = None

    @property
    def bound(self) -> bool:
        return bool(self.fingerprint and self.full_visible_sha256 and self.first_used_opp)


# Existing published family aliases and immutable pins are retained verbatim.
# Binding evidence: P7_TWO_PRE_SEND_ACCEPTANCE_2026-10-14.md and
# P7_TWO_PRODUCTION_COMPLETE_2026-10-14.json for the original aliases.
# Four additional Master-V2-parity-verified pins were supplied on 2026-12-04;
# VERIFIED provenance records verification, not a first submission.
# The eighth pin (it_integrations) passed live full-visible Master-V2 parity on
# 2026-12-07 through the authorized VPS Chromium extension: 8/8 bound families.
# No raw HH IDs are stored here.
_BINDINGS = {
    "it_integrations": (
        "it_integrations",
        "54eac4142e246844365c29128318a24d7fdbf39c6a612354d0d3270da8f06f48",
        "sha256:d3d0a2121700730b062b0a32e162f4830e6d376eb312a5029c0e8699e8ed5ab5",
        "VERIFIED_2026-12-07",
    ),
    "it_project_manager": (
        "it_project_delivery",
        "e3ca4b78d44f1fad15892e54c4fde899a39a6e2ee8f716183f8976753d9f6bbb",
        "sha256:342488429956e5b6412831022ef5a66e591ace3ab18673eed2c4fe46faa47049",
        "OPP-0064",
    ),
    "b2b_implementation": (
        "b2b_delivery_integrations",
        "a3051921f0bfd66a2f801301b3361b43e8e6a228c67ea9d17cf902bf06182fc3",
        "sha256:b1a68bef692c3ae6f94d5aeb79342a0d1a20c93a9cc94ffeb9ad4ab4abef4cbd",
        "OPP-0244",
    ),
    "crm_client_delivery": (
        "crm_client_delivery",
        "a55b6aa86ef3553ae5ee72fe8b3ace3480d1664e2a9a1081e0c86fa3d771843d",
        "sha256:8f920f325325e2645ba8ea194faf810b6f1422fe891b581ad303a5650159fb4f",
        "OPP-0678",
    ),
    "service_delivery": (
        "service_delivery",
        "9bab2fed9e310a73255930d478e10fc91e1498c2fc71192b87d037b8b5aca668",
        "sha256:7e416be0a50ebe10543cc25e850468b0a7fdd8bfc398d7e805cf98a535eab931",
        "VERIFIED_2026-12-04",
    ),
    "horeca_implementation": (
        "horeca_implementation",
        "a8ced9add467caac057fbb7a3387d90a3cb5a31b20abf6236e20471bb07f163a",
        "sha256:a1925db5968120fc3a53d2dc5dd18fdad05dbced37c852efd6536433d8963ca5",
        "VERIFIED_2026-12-04",
    ),
    "customer_delivery": (
        "customer_delivery",
        "d80481a1d40793c7036cc3e65569b388fae45408cea7892e137a82ae565e6c4d",
        "sha256:51dd687671c17106df5f9b1e1412dce1059eb2c80a26ef6fc5de97103d046017",
        "VERIFIED_2026-12-04",
    ),
    "payment_implementation": (
        "payment_implementation",
        "6c3f48fa731a8e9870784956b8a94efb58b3b448e5d8c94be6399ec890408c5c",
        "sha256:87090ae38ea7e50de04683ef5848632e9f6804ee59c795f1f757178d86245945",
        "VERIFIED_2026-12-04",
    ),
}


def accepted_families() -> dict[str, FamilyBinding]:
    root = Path(__file__).resolve().parents[4]
    doc = json.loads((root / INVENTORY_SOURCE).read_text(encoding="utf8"))
    audit = (root / AUDIT_SOURCE).read_text(encoding="utf8")
    if (doc.get("schema_version") != 1 or doc.get("issue") != 137
            or doc.get("status") != "FAMILY_CANDIDATE_ROUTING_LEDGER_NOT_QUALIFIED_TOP1"):
        raise RuntimeError("READY_WAVE_ACCEPTED_INVENTORY_INVALID")
    output: dict[str, FamilyBinding] = {}
    for spec in doc["family_specs"]:
        key, title = spec["family_id"], spec["title"]
        if (key in output or not title.strip() or title not in audit
                or spec.get("profile_state") != "COMPLETED_MASTER_PARITY_VERIFIED"
                or spec.get("not_a_fit_claim") is not True):
            raise RuntimeError("READY_WAVE_ACCEPTED_INVENTORY_INVALID")
        pin = _BINDINGS.get(key)
        output[key] = (FamilyBinding(key, pin[0], title, *pin[1:]) if pin
                       else FamilyBinding(key, key, title))
    if not output or len({f.title for f in output.values()}) != len(output):
        raise RuntimeError("READY_WAVE_ACCEPTED_INVENTORY_AMBIGUOUS")
    return output


def require_binding(source: str) -> FamilyBinding:
    family = accepted_families().get(source)
    if family is None or not family.bound:
        raise PoolBlock("READY_WAVE_FAMILY_IMMUTABLE_BINDING_UNAVAILABLE")
    return family


# Career evidence, not historical vacancy requirements. These deliberately narrow
# keys do not certify arbitrary years/domain/tools named by a new JD.
CAPABILITIES: dict[str, tuple[str, ...]] = {
    "delivery_projects": ("MASTER-153-636c263e9a", "MASTER-990-7f34f5e7a8"),
    "api_sql_literacy": ("MASTER-1319-21c61ae761",),
    "stakeholder_coordination": ("MASTER-1710-60e9f6ed03",),
    "project_tools_kanban": ("MASTER-1258-ea622e0e41",),
    "crm_loyalty_implementation": ("MASTER-1710-60e9f6ed03", "MASTER-1991-a7dd68cadb"),
    "restaurant_qr_payments": ("MASTER-2635-af17d7aea6", "MASTER-2945-b29aae3d1f"),
}


class _JDTextParser(HTMLParser):
    """HTML -> visible text with real bullets and paragraphs, no tags/scripts."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "template"}:
            self._skip += 1
        elif not self._skip:
            if tag in {"p", "div", "h1", "h2", "h3", "h4", "ul", "ol"}:
                self._parts.append("\n")
            elif tag == "li":
                self._parts.append("\n• ")
            elif tag == "br":
                self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "template"}:
            self._skip = max(0, self._skip - 1)
        elif not self._skip and tag in {"p", "li", "h1", "h2", "h3", "h4", "ul", "ol"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(data)

    def render(self) -> str:
        raw = "".join(self._parts).replace("\xa0", " ")
        lines = [re.sub(r"[ \t\f\v]+", " ", line).strip()
                 for line in raw.splitlines()]
        cleaned = []
        for line in lines:
            if line:
                cleaned.append(line)
            elif cleaned and cleaned[-1]:
                cleaned.append("")
        return "\n".join(cleaned).strip()


def readable_jd(raw: str) -> str:
    if not isinstance(raw, str):
        raise ValueError("JD_TEXT_NOT_STRING")
    parser = _JDTextParser()
    parser.feed(raw)
    parser.close()
    text = parser.render()
    if not text:
        raise ValueError("JD_TEXT_EMPTY")
    return text



def jd_clauses(description: str) -> list[str]:
    """Complete visible lines, including qualifiers; no selective substring quotes."""
    return [" ".join(line.split()) for line in readable_jd(description).splitlines() if line.strip()]


def validate_requirements(entry: Mapping, jd: Mapping) -> dict[str, list[str]]:
    """Validate explicit human JD decomposition; never infer completeness/fit.

    Every full visible JD line must be classified in order, with no omitted
    qualifiers. Mandatory/central lines need a catalog-backed key and a human
    rationale. Human review remains responsible for semantic entailment and
    requirement classification: SQL literacy cannot prove senior DBA tenure.
    The review is bound to OPP, vacancy, selected source and exact current JD bytes.
    """
    source = entry.get("source_family")
    if not isinstance(source, str):
        raise PoolBlock("READY_WAVE_FAMILY_IMMUTABLE_BINDING_UNAVAILABLE")
    require_binding(source)
    review = entry.get("requirement_review")
    digest = "sha256:" + hashlib.sha256(jd["description"].encode("utf8")).hexdigest()
    if (not isinstance(review, dict)
            or review.get("opportunity_id") != entry["opp"]
            or review.get("vacancy_id") != entry["vacancy_id"]
            or review.get("source_family") != source
            or review.get("jd_sha256") != digest
            or review.get("complete_must_have_review") is not True
            or not isinstance(review.get("family_rationale"), str)
            or len(review["family_rationale"].strip()) < 25):
        raise PoolBlock("READY_WAVE_CURRENT_JD_REQUIREMENT_REVIEW_MISSING")
    requirements = review.get("requirements")
    if not isinstance(requirements, list) or not requirements:
        raise PoolBlock("READY_WAVE_MUST_HAVE_MAPPING_EMPTY")
    master = load_issue130_master_projection().snapshot.facts
    clauses = jd_clauses(jd["description"])
    # Order and multiplicity are preserved. No sentence, qualifier or unsupported
    # line may disappear behind a global completeness checkbox.
    if [r.get("jd_quote") if isinstance(r, dict) else None for r in requirements] != clauses:
        raise PoolBlock("READY_WAVE_JD_REQUIREMENT_COVERAGE_DRIFT")
    evidence: dict[str, list[str]] = {}
    for index, requirement in enumerate(requirements):
        if not isinstance(requirement, dict):
            raise PoolBlock("READY_WAVE_MUST_HAVE_MAPPING_INVALID")
        quote, key = requirement.get("jd_quote"), requirement.get("capability")
        if not isinstance(quote, str) or not quote.strip():
            raise PoolBlock("READY_WAVE_JD_REQUIREMENT_QUOTE_MISSING")
        rationale = requirement.get("rationale")
        if not isinstance(rationale, str) or len(rationale.strip()) < 25:
            raise PoolBlock("READY_WAVE_REQUIREMENT_SEMANTIC_REVIEW_MISSING")
        if key in {"CONTEXT", "DESIRABLE"}:
            if requirement.get("fact_refs") != []:
                raise PoolBlock("READY_WAVE_REQUIREMENT_CLASSIFICATION_DRIFT")
            continue  # Human must explain why this complete line is not must-have.
        if not isinstance(key, str) or key not in CAPABILITIES:
            raise PoolBlock("READY_WAVE_UNPROVEN_MUST_HAVE")
        expected = CAPABILITIES[key]
        if (requirement.get("fact_refs") != list(expected)
                or not set(expected) <= master.keys()):
            raise PoolBlock("READY_WAVE_MUST_HAVE_FACTREF_DRIFT")
        evidence[f"current_jd_{index + 1}"] = list(expected)
    if not evidence:
        raise PoolBlock("READY_WAVE_MUST_HAVE_MAPPING_EMPTY")
    return evidence
