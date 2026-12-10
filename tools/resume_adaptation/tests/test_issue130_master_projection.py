from resume_adaptation.hh_strict_resume import full_visible_resume_hash
from resume_adaptation.issue130_master_projection import (
    MASTER_REVISION_ID,
    MASTER_V2_HASH,
    load_issue130_master_projection,
)


def test_issue130_fixture_reconstructs_exact_accepted_v2_master() -> None:
    projection = load_issue130_master_projection()
    assert "sha256:" + projection.snapshot.master_content_hash == MASTER_V2_HASH
    assert projection.snapshot.master_revision_id == MASTER_REVISION_ID
    assert len(projection.snapshot.facts) == 75


def test_issue130_full_visible_projection_contains_complete_master_material() -> None:
    projection = load_issue130_master_projection()
    resume = projection.resume

    assert resume.target_title == "Delivery Manager"
    assert len(resume.profile) == 2
    assert resume.portfolio == ("github.com/RomanShe19",)
    assert len(resume.skills) == 28
    assert len(resume.experience) == 5
    assert len(resume.courses) == 4
    assert len(resume.languages) == 2

    assert resume.experience[0].company == "OSMI Cards"
    assert resume.experience[0].historical_title == "Менеджер проектов / Delivery Manager"
    assert any("20+" in block for block in resume.experience[0].blocks)

    assert resume.experience[1].company == "Tapper"
    assert resume.experience[1].historical_title == "Проектный менеджер"
    assert any("35%" in block and "18 раз" in block for block in resume.experience[1].blocks)
    assert any("3 раза" in block for block in resume.experience[1].blocks)

    assert resume.experience[2].historical_title == "Менеджер по запуску франчайзинговых точек"
    assert resume.experience[3].historical_title == "Менеджер активных продаж"
    assert resume.experience[4].historical_title.startswith("Эксперт управления андеррайтинга")


def test_every_projection_field_has_master_factrefs() -> None:
    projection = load_issue130_master_projection()
    assert projection.fact_refs_by_field
    assert all(projection.fact_refs_by_field.values())
    assert all(
        ref in projection.snapshot.facts
        for refs in projection.fact_refs_by_field.values()
        for ref in refs
    )
    assert full_visible_resume_hash(projection.resume).startswith("sha256:")
