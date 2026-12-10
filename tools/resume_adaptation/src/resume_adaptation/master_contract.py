from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from .errors import SourceSnapshotError

_MAX_REGISTRY_BYTES = 2 * 1024 * 1024
_PROVENANCE_RE = re.compile(
    r"Google Doc `[^`]+`, document id `([^`]+)`, revision `([^`]+)`, "
    r"content hash `(sha256:[0-9a-f]{64})`(?:,|$)"
)


@dataclass(frozen=True)
class MasterSourceContract:
    document_id: str
    revision_id: str
    content_hash: str
    registry_digest: str
    registry_path: str


def load_master_source_contract(repo_root: str | Path | None = None) -> MasterSourceContract:
    """Read the current master identity from the canonical evidence registry.

    The registry is an index, not a fact source. This loader uses only its
    provenance pointer to bind a sanitized master snapshot to the accepted
    external Google Doc, revision and normalized paragraph-content digest; it
    never imports supplemental facts.
    """
    root = Path(repo_root) if repo_root is not None else _default_repo_root()
    try:
        root = root.resolve(strict=True)
    except OSError as exc:
        raise SourceSnapshotError("candidate evidence repo root is unavailable") from exc
    registry = root / "research" / "CANDIDATE_EVIDENCE_REGISTRY.md"
    if registry.is_symlink() or not registry.is_file():
        raise SourceSnapshotError("candidate evidence registry is missing or unsafe")
    try:
        resolved = registry.resolve(strict=True)
    except OSError as exc:
        raise SourceSnapshotError("candidate evidence registry path is invalid") from exc
    if root not in resolved.parents:
        raise SourceSnapshotError("candidate evidence registry escapes repository root")
    raw = resolved.read_bytes()
    if not raw or len(raw) > _MAX_REGISTRY_BYTES:
        raise SourceSnapshotError("candidate evidence registry size is invalid")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceSnapshotError("candidate evidence registry is not UTF-8") from exc

    header: list[str] | None = None
    master_pointers: set[tuple[str, str, str]] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or not stripped.endswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if header is None and "canonical_owner" in cells and "provenance" in cells:
            header = cells
            continue
        if header is None or len(cells) != len(header):
            continue
        row = dict(zip(header, cells, strict=True))
        if row.get("canonical_owner", "").strip().casefold() != "master resume":
            continue
        provenance = row.get("provenance", "")
        match = _PROVENANCE_RE.search(provenance)
        if match is None:
            raise SourceSnapshotError("master resume provenance pointer is malformed")
        document_id, revision_id, content_hash = (value.strip() for value in match.groups())
        if not document_id or not revision_id or not content_hash:
            raise SourceSnapshotError("master resume provenance pointer is empty")
        master_pointers.add((document_id, revision_id, content_hash))

    if not master_pointers:
        raise SourceSnapshotError("master resume provenance pointer is absent")
    if len(master_pointers) != 1:
        raise SourceSnapshotError("master resume provenance pointers conflict")
    document_id, revision_id, content_hash = next(iter(master_pointers))
    return MasterSourceContract(
        document_id=document_id,
        revision_id=revision_id,
        content_hash=content_hash,
        registry_digest="sha256:" + hashlib.sha256(raw).hexdigest(),
        registry_path=resolved.relative_to(root).as_posix(),
    )


def _default_repo_root() -> Path:
    # repo/tools/resume_adaptation/src/resume_adaptation/master_contract.py
    return Path(__file__).resolve().parents[4]


__all__ = ["MasterSourceContract", "load_master_source_contract"]
