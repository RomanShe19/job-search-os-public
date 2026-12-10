from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .qualification_config import QualificationConfig
from .qualification_inputs import PipelineSnapshot, QualificationInputError, load_pipeline_snapshot

_MAX_FUTURE_SKEW_SECONDS = 300.0


class PipelineRefreshError(RuntimeError):
    """Raised when no trustworthy fresh Pipeline snapshot can be established."""


@dataclass(frozen=True, slots=True)
class PipelineRefreshResult:
    snapshot: PipelineSnapshot
    refreshed: bool
    source_kind: str
    source_digest: str
    source_snapshot_at: datetime


def ensure_fresh_pipeline_snapshot(
    config: QualificationConfig,
    *,
    now: datetime | None = None,
) -> PipelineRefreshResult:
    """Establish one fresh Pipeline snapshot without inventing freshness.

    The configured snapshot is preferred when it is already at least as new as the optional
    local refresh source. When a newer valid refresh source is used, its exact bytes are
    atomically copied and its filesystem mtime is preserved on the canonical target. The
    downstream Pipeline timestamp therefore continues to represent source evidence time,
    never the time at which this helper happened to run.
    """
    current = (now or datetime.now(UTC)).astimezone(UTC)
    target = config.pipeline_snapshot.expanduser()
    source = config.pipeline_refresh_source

    target_snapshot, target_error = _try_load_snapshot(
        target,
        now=current,
        max_age_hours=config.pipeline_snapshot_max_age_hours,
    )

    if source is None:
        if target_snapshot is None:
            raise PipelineRefreshError(
                "Pipeline snapshot is not fresh and no local refresh source is configured."
            ) from target_error
        return _result(target_snapshot, refreshed=False, source_kind="CONFIGURED_SNAPSHOT")

    source = source.expanduser()
    if _same_local_path(source, target):
        if target_snapshot is None:
            raise PipelineRefreshError(
                "Configured Pipeline refresh source is the snapshot itself, but it is not fresh."
            ) from target_error
        return _result(target_snapshot, refreshed=False, source_kind="CONFIGURED_SNAPSHOT")

    source_snapshot, source_error = _try_load_snapshot(
        source,
        now=current,
        max_age_hours=config.pipeline_snapshot_max_age_hours,
    )

    if target_snapshot is not None and source_snapshot is None:
        source_mtime_ns = _existing_regular_mtime_ns(source)
        if (
            source_mtime_ns is not None
            and source_mtime_ns >= target_snapshot.path.stat().st_mtime_ns
        ):
            raise PipelineRefreshError(
                "Newer configured Pipeline refresh source is not trustworthy."
            ) from source_error
        return _result(target_snapshot, refreshed=False, source_kind="CONFIGURED_SNAPSHOT")

    if target_snapshot is None and source_snapshot is None:
        raise PipelineRefreshError(
            "Neither the Pipeline snapshot nor the configured local refresh source is fresh."
        ) from (source_error or target_error)

    if target_snapshot is not None and source_snapshot is not None:
        target_mtime_ns = target_snapshot.path.stat().st_mtime_ns
        source_mtime_ns = source_snapshot.path.stat().st_mtime_ns
        if source_mtime_ns < target_mtime_ns:
            return _result(target_snapshot, refreshed=False, source_kind="CONFIGURED_SNAPSHOT")
        if source_mtime_ns == target_mtime_ns:
            if source_snapshot.digest != target_snapshot.digest:
                raise PipelineRefreshError(
                    "Pipeline snapshot and refresh source have the same timestamp but different digests."
                )
            return _result(target_snapshot, refreshed=False, source_kind="CONFIGURED_SNAPSHOT")

    assert source_snapshot is not None
    try:
        _publish_exact_snapshot(
            source_snapshot,
            target,
            now=current,
            max_age_hours=config.pipeline_snapshot_max_age_hours,
        )
    except OSError as exc:
        raise PipelineRefreshError("Pipeline snapshot atomic publication failed.") from exc
    refreshed = _require_fresh_snapshot(
        target,
        now=current,
        max_age_hours=config.pipeline_snapshot_max_age_hours,
    )
    if refreshed.digest != source_snapshot.digest:
        raise PipelineRefreshError("Pipeline refresh digest read-back failed.")
    if refreshed.path.stat().st_mtime_ns != source_snapshot.path.stat().st_mtime_ns:
        raise PipelineRefreshError("Pipeline refresh timestamp read-back failed.")
    return _result(refreshed, refreshed=True, source_kind="LOCAL_REFRESH_SOURCE")


def _result(
    snapshot: PipelineSnapshot,
    *,
    refreshed: bool,
    source_kind: str,
) -> PipelineRefreshResult:
    return PipelineRefreshResult(
        snapshot=snapshot,
        refreshed=refreshed,
        source_kind=source_kind,
        source_digest=snapshot.digest,
        source_snapshot_at=snapshot.snapshot_at,
    )


def _try_load_snapshot(
    path: Path,
    *,
    now: datetime,
    max_age_hours: float,
) -> tuple[PipelineSnapshot | None, Exception | None]:
    try:
        return (
            _require_fresh_snapshot(path, now=now, max_age_hours=max_age_hours),
            None,
        )
    except (PipelineRefreshError, QualificationInputError, OSError) as exc:
        return None, exc


def _require_fresh_snapshot(
    path: Path,
    *,
    now: datetime,
    max_age_hours: float,
) -> PipelineSnapshot:
    candidate = path.expanduser()
    if candidate.exists():
        if candidate.is_symlink() or not candidate.is_file():
            raise PipelineRefreshError("Pipeline snapshot path is not a regular non-symlink file.")
        mtime = datetime.fromtimestamp(candidate.stat().st_mtime, tz=UTC)
        if (mtime - now).total_seconds() > _MAX_FUTURE_SKEW_SECONDS:
            raise PipelineRefreshError("Pipeline snapshot timestamp is implausibly in the future.")
    return load_pipeline_snapshot(candidate, now=now, max_age_hours=max_age_hours)


def _existing_regular_mtime_ns(path: Path) -> int | None:
    candidate = path.expanduser()
    try:
        if not candidate.exists():
            return None
        if candidate.is_symlink() or not candidate.is_file():
            raise PipelineRefreshError("Configured Pipeline refresh source is unsafe.")
        return candidate.stat().st_mtime_ns
    except OSError as exc:
        raise PipelineRefreshError("Configured Pipeline refresh source is not trustworthy.") from exc


def _publish_exact_snapshot(
    source: PipelineSnapshot,
    target: Path,
    *,
    now: datetime,
    max_age_hours: float,
) -> None:
    target = target.expanduser()
    if _pipeline_format(source.path) != _pipeline_format(target):
        raise PipelineRefreshError("Pipeline refresh source and target formats do not match.")

    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    if parent.is_symlink() or not parent.is_dir():
        raise PipelineRefreshError("Pipeline snapshot parent directory is unsafe.")
    if target.exists() and (target.is_symlink() or not target.is_file()):
        raise PipelineRefreshError("Pipeline snapshot target is unsafe.")

    source_stat_before = source.path.stat()
    raw = source.path.read_bytes()
    source_stat_after = source.path.stat()
    if source_stat_before.st_mtime_ns != source_stat_after.st_mtime_ns:
        raise PipelineRefreshError("Pipeline refresh source changed during read.")
    if _sha256_ref(raw) != source.digest:
        raise PipelineRefreshError("Pipeline refresh source digest changed during read.")

    fd, raw_temp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=parent)
    temp = Path(raw_temp)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.utime(
            temp,
            ns=(source_stat_after.st_atime_ns, source_stat_after.st_mtime_ns),
        )
        os.replace(temp, target)
    except Exception:
        temp.unlink(missing_ok=True)
        raise

    read_back = _require_fresh_snapshot(
        target,
        now=now,
        max_age_hours=max_age_hours,
    )
    if read_back.digest != source.digest:
        raise PipelineRefreshError("Pipeline refresh publication read-back failed.")


def _pipeline_format(path: Path) -> str:
    suffix = path.suffix.casefold()
    if suffix == ".csv":
        return "csv"
    if suffix in {".jsonl", ".ndjson"}:
        return "jsonl"
    raise PipelineRefreshError("Pipeline refresh source/target must be CSV or JSONL.")


def _same_local_path(left: Path, right: Path) -> bool:
    left_text = os.path.normcase(os.path.abspath(os.fspath(left)))
    right_text = os.path.normcase(os.path.abspath(os.fspath(right)))
    return left_text == right_text


def _sha256_ref(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()
