from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from .qualification_inputs import TextContext

FACT_PACK_SCHEMA_VERSION = 1
MAX_FACT_PACK_BYTES = 64 * 1024
MAX_FACTS = 128
MAX_RENDERED_PROFILE_BYTES = 2048
_MAX_VALUE_BYTES = 512
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")


class FactPackError(ValueError):
    """Raised when a local Master Fact Pack is malformed or unsafe."""


@dataclass(frozen=True, slots=True)
class CandidateFact:
    fact_id: str
    value: str
    value_digest: str
    source_id: str
    source_document_digest: str
    source_document_version: str
    source_locator: str
    verification_state: str

    def provenance_dict(self) -> dict[str, str]:
        return {
            "fact_id": self.fact_id,
            "value_digest": self.value_digest,
            "source_id": self.source_id,
            "source_document_digest": self.source_document_digest,
            "source_document_version": self.source_document_version,
            "source_locator": self.source_locator,
            "verification_state": self.verification_state,
        }


@dataclass(frozen=True, slots=True)
class MasterFactPack:
    pack_id: str
    pack_digest: str
    provenance_digest: str
    facts: tuple[CandidateFact, ...]
    context: TextContext


def load_master_fact_pack(path: str | Path) -> MasterFactPack:
    source = Path(path).expanduser()
    if not source.exists() or not source.is_file() or source.is_symlink():
        raise FactPackError("Master Fact Pack must be an existing regular local file.")
    raw = source.resolve(strict=True).read_bytes()
    if not raw or len(raw) > MAX_FACT_PACK_BYTES:
        raise FactPackError("Master Fact Pack is empty or exceeds the safe size limit.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FactPackError("Master Fact Pack must be UTF-8 JSON.") from exc
    if not isinstance(payload, Mapping):
        raise FactPackError("Master Fact Pack root must be an object.")
    if set(payload) != {"schema_version", "pack_id", "facts"}:
        raise FactPackError("Master Fact Pack contains unsupported or missing fields.")
    if payload.get("schema_version") != FACT_PACK_SCHEMA_VERSION:
        raise FactPackError("Unsupported Master Fact Pack schema version.")
    pack_id = _safe_id(payload.get("pack_id"), "pack_id")
    facts_raw = payload.get("facts")
    if not isinstance(facts_raw, Sequence) or isinstance(facts_raw, (str, bytes)):
        raise FactPackError("Master Fact Pack facts must be an array.")
    if not facts_raw or len(facts_raw) > MAX_FACTS:
        raise FactPackError(f"Master Fact Pack must contain 1 to {MAX_FACTS} facts.")

    facts = tuple(_parse_fact(item) for item in facts_raw)
    if len({fact.fact_id for fact in facts}) != len(facts):
        raise FactPackError("Master Fact Pack fact_id values must be unique.")
    ordered = tuple(sorted(facts, key=lambda fact: fact.fact_id))
    provenance = json.dumps(
        [fact.provenance_dict() for fact in ordered],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    provenance_digest = sha256_ref(provenance)
    rendered = _render_profile(ordered, provenance_digest=provenance_digest)
    encoded = rendered.encode("utf-8")
    if len(encoded) > MAX_RENDERED_PROFILE_BYTES:
        raise FactPackError("Rendered candidate facts exceed the accepted 2048-byte budget.")
    return MasterFactPack(
        pack_id=pack_id,
        pack_digest=sha256_ref(raw),
        provenance_digest=provenance_digest,
        facts=ordered,
        context=TextContext(digest=sha256_ref(encoded), text=rendered),
    )


def materialize_profile_context(pack: MasterFactPack, qualification_root: Path) -> Path:
    cache = qualification_root / "fact_pack_context"
    if cache.exists() and (cache.is_symlink() or not cache.is_dir()):
        raise FactPackError("Fact Pack context cache path is unsafe.")
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cache.is_symlink():
        raise FactPackError("Fact Pack context cache path is unsafe.")
    if os.name != "nt":
        os.chmod(cache, 0o700)
    suffix = pack.pack_digest.removeprefix("sha256:")
    target = cache / f"profile-{suffix}.txt"
    if target.exists():
        if target.is_symlink() or not target.is_file():
            raise FactPackError("Fact Pack context cache target is unsafe.")
        if target.read_text(encoding="utf-8") != pack.context.text:
            raise FactPackError("Fact Pack context cache read-back mismatch.")
        if os.name != "nt":
            os.chmod(target, 0o600)
        return target
    encoded = pack.context.text.encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(target, flags, 0o600)
    except FileExistsError:
        if target.is_symlink() or target.read_bytes() != encoded:
            raise FactPackError("Fact Pack context cache concurrent write mismatch.")
        return target
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise
    if target.read_bytes() != encoded:
        target.unlink(missing_ok=True)
        raise FactPackError("Fact Pack context cache read-back failed.")
    return target


def _parse_fact(value: object) -> CandidateFact:
    if not isinstance(value, Mapping):
        raise FactPackError("Each Master Fact Pack fact must be an object.")
    expected = {
        "fact_id",
        "value",
        "value_digest",
        "source_id",
        "source_document_digest",
        "source_document_version",
        "source_locator",
        "verification_state",
    }
    if set(value) != expected:
        raise FactPackError("Master Fact Pack fact contains unsupported or missing fields.")
    fact_id = _safe_id(value.get("fact_id"), "fact_id")
    fact_value = _safe_text(value.get("value"), "value", max_bytes=_MAX_VALUE_BYTES)
    value_digest = _sha256(value.get("value_digest"), "value_digest")
    if value_digest != sha256_ref(fact_value.encode("utf-8")):
        raise FactPackError("Master Fact Pack value_digest does not match fact value.")
    verification_state = _safe_text(
        value.get("verification_state"), "verification_state", max_bytes=32
    )
    if verification_state != "VERIFIED":
        raise FactPackError("Only VERIFIED facts may enter candidate context.")
    return CandidateFact(
        fact_id=fact_id,
        value=fact_value,
        value_digest=value_digest,
        source_id=_safe_id(value.get("source_id"), "source_id"),
        source_document_digest=_sha256(
            value.get("source_document_digest"), "source_document_digest"
        ),
        source_document_version=_safe_text(
            value.get("source_document_version"), "source_document_version", max_bytes=128
        ),
        source_locator=_safe_text(value.get("source_locator"), "source_locator", max_bytes=256),
        verification_state=verification_state,
    )


def _render_profile(facts: Sequence[CandidateFact], *, provenance_digest: str) -> str:
    lines = [
        "VERIFIED CANDIDATE FACTS",
        "Missing fact = UNKNOWN.",
        f"provenance_digest: {provenance_digest}",
    ]
    lines.extend(f"{fact.fact_id}: {fact.value}" for fact in facts)
    return "\n".join(lines)


def _safe_id(value: object, label: str) -> str:
    if not isinstance(value, str) or _SAFE_ID.fullmatch(value) is None:
        raise FactPackError(f"Master Fact Pack {label} is invalid.")
    return value


def _safe_text(value: object, label: str, *, max_bytes: int) -> str:
    if not isinstance(value, str):
        raise FactPackError(f"Master Fact Pack {label} must be text.")
    text = value.strip()
    if not text or "\x00" in text or len(text.encode("utf-8")) > max_bytes:
        raise FactPackError(f"Master Fact Pack {label} is empty or exceeds its safe limit.")
    if any(ord(char) < 32 and char not in "\t\n\r" for char in text):
        raise FactPackError(f"Master Fact Pack {label} contains control characters.")
    return text


def _sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise FactPackError(f"Master Fact Pack {label} must be a sha256 reference.")
    return value


def sha256_ref(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()
