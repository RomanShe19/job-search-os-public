import pytest

from resume_adaptation.channel import resolve_materialization
from resume_adaptation.errors import ChannelRoutingError
from resume_adaptation.models import (
    AdaptationDecision,
    ApplicationChannel,
    DirectDeliveryMechanics,
    DirectDeliveryMode,
    MaterializationArtifact,
)


def test_hh_always_routes_to_native_resume_fork() -> None:
    plan = resolve_materialization(
        ApplicationChannel.HEADHUNTER,
        AdaptationDecision.LIGHT_ADAPTATION,
    )
    assert plan.artifacts == (MaterializationArtifact.HH_NATIVE_RESUME_FORK,)
    assert plan.requires_channel_native_fork is True
    assert plan.requires_external_document is False
    assert plan.requires_freshness_check is True


def test_direct_file_only_uses_explicit_accepted_format() -> None:
    plan = resolve_materialization(
        ApplicationChannel.DIRECT_EMPLOYER,
        AdaptationDecision.LIGHT_ADAPTATION,
        DirectDeliveryMechanics(
            mode=DirectDeliveryMode.FILE_ONLY,
            accepted_file_formats=("DOCX",),
        ),
    )
    assert plan.artifacts == (MaterializationArtifact.DOCX,)
    assert plan.requires_freshness_check is True


def test_direct_file_or_link_never_guesses_preference() -> None:
    with pytest.raises(ChannelRoutingError, match="requires preferred_delivery"):
        resolve_materialization(
            ApplicationChannel.DIRECT_EMPLOYER,
            AdaptationDecision.MASTER_SUFFICIENT,
            DirectDeliveryMechanics(
                mode=DirectDeliveryMode.FILE_OR_LINK,
                accepted_file_formats=("PDF", "DOCX"),
            ),
        )


def test_direct_link_only_uses_generic_resume_link_not_google_doc_assumption() -> None:
    plan = resolve_materialization(
        ApplicationChannel.DIRECT_EMPLOYER,
        AdaptationDecision.MASTER_SUFFICIENT,
        DirectDeliveryMechanics(mode=DirectDeliveryMode.LINK_ONLY),
    )
    assert plan.artifacts == (MaterializationArtifact.RESUME_LINK,)
    assert "mutable link is not historical evidence" in plan.note


def test_other_portal_fails_closed_until_mechanics_are_accepted() -> None:
    with pytest.raises(ChannelRoutingError, match="no accepted materialization contract"):
        resolve_materialization(
            ApplicationChannel.OTHER_PORTAL,
            AdaptationDecision.LIGHT_ADAPTATION,
        )
