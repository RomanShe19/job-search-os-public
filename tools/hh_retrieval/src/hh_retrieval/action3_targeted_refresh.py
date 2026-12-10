"""Bounded extension-only refresh; receipts contain no authenticated JD text."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .action3_jd_invalidation import (
    Action3OutcomeKind as Kind,
    compute_normalized_jd_sha256,
    record_observation,
)
from .browser_exact_transport import BrowserNativeExactFetcher
from .phase10 import ExactVacancyRequest, ExactVacancyStatus, Phase10GroundTruthStore


@dataclass(frozen=True)
class Action3Target:
    opportunity_id: str
    vacancy_id: str
    exact_url: str
    accepted_exact_jd_sha256: str


def run_targeted_action3_refresh(targets: list[Action3Target], *,
        store_path: Path, ground_truth_store: Phase10GroundTruthStore,
        receipt_path: Path, fetcher: BrowserNativeExactFetcher | None = None,
        max_targets: int = 100, create_if_missing: bool = False) -> dict:
    if not targets or not 1 <= len(targets) <= max_targets <= 100:
        raise ValueError('EXPLICIT_BOUNDED_TARGETS_REQUIRED')
    if len({t.opportunity_id for t in targets}) != len(targets) or len({t.vacancy_id for t in targets}) != len(targets):
        raise ValueError('TARGET_COLLISION')
    for t in targets:
        if (re.fullmatch(r'OPP-[0-9]{4,}', t.opportunity_id) is None
                or re.fullmatch(r'sha256:[a-f0-9]{64}', t.accepted_exact_jd_sha256) is None):
            raise ValueError('TARGET_ID_OR_BASELINE_INVALID')
        ExactVacancyRequest(t.vacancy_id, t.exact_url)
    transport = fetcher or BrowserNativeExactFetcher()
    items = []
    for t in targets:
        kind, observed = Kind.UNKNOWN, None
        try:
            request = ExactVacancyRequest(t.vacancy_id, t.exact_url)
            result = transport.fetch(request)
            evidence = result.evidence
            terminal = getattr(result, 'terminal_observation', None)
            if result.failure is None and terminal is not None and terminal.vacancy_id == t.vacancy_id and terminal.exact_url == t.exact_url:
                kind = Kind.CLOSED_ARCHIVED
            elif result.failure is None and evidence is not None and evidence.vacancy_id == t.vacancy_id and evidence.exact_url == t.exact_url:
                ground_truth_store.store_evidence(evidence)
                if evidence.vacancy_status in (ExactVacancyStatus.CLOSED, ExactVacancyStatus.ARCHIVED):
                    kind = Kind.CLOSED_ARCHIVED
                elif evidence.is_live:
                    observed = compute_normalized_jd_sha256(vacancy_id=evidence.vacancy_id,
                        title=evidence.title, company_name=evidence.company_name, description=evidence.description)
                    kind = Kind.LIVE_UNCHANGED if observed == t.accepted_exact_jd_sha256 else Kind.LIVE_CHANGED
        except Exception:
            # Exception details may include authenticated page text. Never serialize them.
            kind = Kind.UNKNOWN
        item = dict(opportunity_id=t.opportunity_id, vacancy_id=t.vacancy_id,
                    accepted_exact_jd_sha256=t.accepted_exact_jd_sha256,
                    observed_exact_jd_sha256=observed, state=kind.value,
                    observed_at=datetime.now(UTC).isoformat(), reason_code=kind.value)
        record_observation(store_path, create_if_missing=create_if_missing, **item)
        items.append(item)
    receipt = {'schema_version': 1, 'items': items, 'sheets_writes': 0, 'hh_submits': 0}
    receipt_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    receipt_path.write_text(json.dumps(receipt, sort_keys=True), encoding='utf-8')
    receipt_path.with_suffix('.txt').write_text('\n'.join(
        f"{r['opportunity_id']}: {r['state']}" for r in items) + '\nSheets writes: 0; HH submits: 0\n', encoding='utf-8')
    return receipt
