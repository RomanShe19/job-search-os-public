"""Production reviewed requirements must resolve to the accepted master."""
from resume_adaptation.issue130_master_projection import load_issue130_master_projection
from resume_adaptation.semantic_p7_two_live_entry import REQUIREMENTS


def test_all_two_opportunity_requirements_use_complete_canonical_factrefs():
    master = load_issue130_master_projection().snapshot
    for evidence in REQUIREMENTS.values():
        for refs in evidence.values():
            assert refs
            for ref in refs:
                fact = master.facts[ref]
                assert fact.fact_id == ref
                assert fact.source_revision == master.master_revision_id
                assert fact.text.strip()


def test_review_covers_all_explicit_central_requirements():
    assert set(REQUIREMENTS["OPP-0244"]) == {
        "delivery_pm_3y", "api_integrations", "stakeholder_projects",
        "business_metrics", "proactive_ownership",
    }
    assert set(REQUIREMENTS["OPP-0245"]) == {
        "pm_3y", "project_methodologies", "project_tools",
        "cross_team_communication", "project_coordination",
        "cross_project_product_interaction",
    }
