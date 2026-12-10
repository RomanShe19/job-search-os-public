from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

from .errors import ChannelRoutingError
from .models import (
    AdaptationDecision,
    ApplicationChannel,
    DirectDeliveryMechanics,
    DirectDeliveryMode,
    MaterializationArtifact,
    MaterializationPlan,
)
from .pipeline_adapter import infer_application_channel

_FORMAT_TO_ARTIFACT = {
    "PDF": MaterializationArtifact.PDF,
    "DOCX": MaterializationArtifact.DOCX,
}


@dataclass(frozen=True)
class CurrentSourceOfTruth:
    source: str
    source_class: str
    exact_url: str


def _preferred_file(mechanics: DirectDeliveryMechanics) -> MaterializationArtifact:
    formats = tuple(item.strip().upper() for item in mechanics.accepted_file_formats)
    if not formats:
        raise ChannelRoutingError("direct-employer file delivery requires accepted_file_formats")
    for candidate in ("PDF", "DOCX"):
        if candidate in formats:
            return _FORMAT_TO_ARTIFACT[candidate]
    raise ChannelRoutingError(
        f"unsupported direct-employer file formats: {mechanics.accepted_file_formats!r}"
    )


def _validated_exact_url(value: str) -> str:
    exact_url = value.strip()
    parsed = urlparse(exact_url)
    if not exact_url or parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
        raise ChannelRoutingError("CURRENT_SOURCE_EXACT_URL_INVALID")
    return exact_url


def resolve_current_application_channel(current_source: CurrentSourceOfTruth) -> ApplicationChannel:
    exact_url = _validated_exact_url(current_source.exact_url)
    signals = {
        channel
        for channel in (
            infer_application_channel(
                source=current_source.source,
                source_class="",
                vacancy_url="",
            ),
            infer_application_channel(
                source="",
                source_class=current_source.source_class,
                vacancy_url="",
            ),
            infer_application_channel(source="", source_class="", vacancy_url=exact_url),
        )
        if channel is not ApplicationChannel.OTHER_PORTAL
    }
    if len(signals) > 1:
        raise ChannelRoutingError("CURRENT_SOURCE_CHANNEL_CONFLICT")

    channel = infer_application_channel(
        source=current_source.source,
        source_class=current_source.source_class,
        vacancy_url=exact_url,
    )
    if channel is ApplicationChannel.OTHER_PORTAL:
        raise ChannelRoutingError("CURRENT_SOURCE_CHANNEL_UNRESOLVED")
    return channel


def assert_current_application_route(
    current_source: CurrentSourceOfTruth,
    *,
    expected_channel: ApplicationChannel,
    existing_application_channels: tuple[ApplicationChannel, ...] = (),
    cross_post_reconciled: bool = False,
) -> ApplicationChannel:
    current_channel = resolve_current_application_channel(current_source)
    prior_other_channels = sorted(
        {
            channel
            for channel in existing_application_channels
            if channel is not current_channel
        },
        key=lambda channel: channel.value,
    )
    if prior_other_channels and not cross_post_reconciled:
        values = ",".join(channel.value for channel in prior_other_channels)
        raise ChannelRoutingError(f"CROSS_POST_RECONCILIATION_REQUIRED:{values}")
    if current_channel is not expected_channel:
        raise ChannelRoutingError(
            "CURRENT_SOURCE_CHANNEL_MISMATCH:"
            f"expected={expected_channel.value}:actual={current_channel.value}"
        )
    return current_channel


def resolve_current_materialization(
    current_source: CurrentSourceOfTruth,
    decision: AdaptationDecision,
    direct_delivery: DirectDeliveryMechanics | None = None,
    *,
    existing_application_channels: tuple[ApplicationChannel, ...] = (),
    cross_post_reconciled: bool = False,
) -> MaterializationPlan:
    current_channel = resolve_current_application_channel(current_source)
    assert_current_application_route(
        current_source,
        expected_channel=current_channel,
        existing_application_channels=existing_application_channels,
        cross_post_reconciled=cross_post_reconciled,
    )
    return resolve_materialization(current_channel, decision, direct_delivery)


def resolve_materialization(
    channel: ApplicationChannel,
    decision: AdaptationDecision,
    direct_delivery: DirectDeliveryMechanics | None = None,
) -> MaterializationPlan:
    if channel is ApplicationChannel.HEADHUNTER:
        return MaterializationPlan(
            application_channel=channel,
            artifacts=(MaterializationArtifact.HH_NATIVE_RESUME_FORK,),
            requires_channel_native_fork=True,
            requires_external_document=False,
            requires_freshness_check=True,
            note=(
                "HeadHunter applications require a verified HH-native resume fork/version. "
                "External resume files or links are not the application artifact."
            ),
        )

    if channel is ApplicationChannel.OTHER_PORTAL:
        raise ChannelRoutingError(
            "OTHER_PORTAL has no accepted materialization contract; resolve portal mechanics first"
        )
    if channel is not ApplicationChannel.DIRECT_EMPLOYER:
        raise ChannelRoutingError(f"unsupported application channel: {channel!r}")
    if direct_delivery is None:
        raise ChannelRoutingError("direct-employer delivery mechanics are required")

    mode = direct_delivery.mode
    if mode is DirectDeliveryMode.LINK_ONLY:
        artifacts = (MaterializationArtifact.RESUME_LINK,)
    elif mode is DirectDeliveryMode.FILE_ONLY:
        artifacts = (_preferred_file(direct_delivery),)
    elif mode is DirectDeliveryMode.FILE_AND_LINK:
        artifacts = (_preferred_file(direct_delivery), MaterializationArtifact.RESUME_LINK)
    elif mode is DirectDeliveryMode.FILE_OR_LINK:
        preference = (direct_delivery.preferred_delivery or "").strip().upper()
        if preference == "LINK":
            artifacts = (MaterializationArtifact.RESUME_LINK,)
        elif preference == "FILE":
            artifacts = (_preferred_file(direct_delivery),)
        else:
            raise ChannelRoutingError(
                "FILE_OR_LINK requires preferred_delivery=FILE or LINK; do not guess mechanics"
            )
    else:
        raise ChannelRoutingError(f"unsupported direct delivery mode: {mode!r}")

    if decision is AdaptationDecision.MASTER_SUFFICIENT and artifacts == (
        MaterializationArtifact.RESUME_LINK,
    ):
        note = (
            "Use a resolvable resume link allowed by the employer mechanics; preserve an exact "
            "submission reference separately because a mutable link is not historical evidence."
        )
    else:
        note = "Materialize the verified resume content in the employer-required file/link form."

    return MaterializationPlan(
        application_channel=channel,
        artifacts=artifacts,
        requires_channel_native_fork=False,
        requires_external_document=True,
        requires_freshness_check=True,
        note=note,
    )
