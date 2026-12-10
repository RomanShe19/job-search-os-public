# Resume Adaptation Runtime

Fact-safe, channel-aware resume adaptation runtime for Job Search OS. The accepted path through M16 is entirely zero-write. M13–M16 passed the user-local exact-head gate on implementation head `2f8f043176ff48378a47a3b3fe34f206229e71da`. Production rollout, HH mutation, Google/Pipeline/ApplicationLog writes and application submission remain unapproved.

## Current precedence

- Channel/materialization owner: `research/process/RESUME_ADAPTATION_RUNTIME_CHANNEL_MATERIALIZATION_CORRECTION_2026-09-10.md`.
- HH applicant transport owner: `research/process/RESUME_ADAPTATION_RUNTIME_M4_CURL_SESSION_CORRECTION_2026-09-11.md`.
- Applicant-side HH API/OAuth must not be reopened unless the user explicitly changes that decision.

## Checkpoints

- **M1 ACCEPTED** — 39/39 read-only semantic plans over the pinned master snapshot; 139 operations, zero writes.
- **M2 ACCEPTED** — zero-write materialization intent/state foundation.
- **M3 ACCEPTED** — synthetic/sanitized HH inventory foundation.
- **M4 NOT ACCEPTED / EXTERNAL BLOCKER** — bounded user-local Copy-as-cURL/cookie-session + DPAPI GET-only probe stopped safely when HH returned HTTP 403 on the first `/applicant/resumes` GET.
- **M5 ACCEPTED** — render-input/content-identity boundary; HH-native `expected_content_hash` remains unresolved.
- **M6 ACCEPTED** — conceptual HH field ownership/isolation; exact machine keys/write surfaces remain unresolved.
- **M7 ACCEPTED** — five local-private coverage-review cases packetized safely.
- **M8 ACCEPTED** — five explicit decisions: four `APPROVE_COVERAGE`, one `REQUEST_REPLAN` for `OPP-0047`.
- **M9 ACCEPTED** — OPP-0047 deterministic coverage-safe replan: two `SELECT → EMPHASIZE`, new immutable spec/plan identity, no reused approval.
- **M10 ACCEPTED** on `e054fee3134e5abea40c11dd09df7afc2d7f1e8b` — deterministic source-presentation semantics for the effective 39-plan cohort; 39/39 source projections resolved, HH-native content identity still unresolved.
- **M11 ACCEPTED** on `f0f70fc556bad6a0b1260965abf940641bcae025` — 39/39 semantic/coverage/source-projection gates integrated; 0/39 materialization-ready; safe report SHA `d992e6db2b5636b70fbf1368d81c52014def01765f3f61b71d5951f7a6abb548`.
- **M12 ACCEPTED** on `90260b20ec63d0285460d830d726596e9ae07d4b` — exact effective-plan grouping; 34 groups, 3 repeated groups/8 members, 0 human-review candidates and 0 reusable-variant approvals; safe report SHA `78642323f5f6f192e9ab22e599b87da754ea5ba6a1d129bc2ece27c17bd861ed`.
- **M13 ACCEPTED** on `2f8f043176ff48378a47a3b3fe34f206229e71da` — 1007 current-contract evidence items loaded; 0/39 current-freshness ready and 39/39 blocked by expired current evidence; no network request.
- **M14 ACCEPTED** on `2f8f043176ff48378a47a3b3fe34f206229e71da` — HH-native serialization evidence-binding foundation; `expected_content_hash` remains unresolved.
- **M15 ACCEPTED** on `2f8f043176ff48378a47a3b3fe34f206229e71da` — exact write/read-back evidence boundary; mutation method/target/version/read-back target remain unset.
- **M16 ACCEPTED** on `2f8f043176ff48378a47a3b3fe34f206229e71da` — 39/39 zero-write first-write authorization packages blocked; external writes 0 and materialization/mutation authority false.

Current durable records:

- `research/process/RESUME_ADAPTATION_RUNTIME_M11_EXACT_HEAD_ACCEPTANCE_2026-09-14.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M12_EXACT_HEAD_ACCEPTANCE_2026-09-14.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M13_M16_ZERO_WRITE_FOUNDATIONS_DECISION_2026-09-14.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M13_M16_ZERO_WRITE_FOUNDATIONS_HIGH_ASSURANCE_AUDIT_2026-09-14.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M13_M16_EXACT_HEAD_ACCEPTANCE_2026-09-14.md`.

## Channel contract

Transformation semantics and materialization are separate.

- `HEADHUNTER` → verified HH-native resume fork/version inside HeadHunter.
- `DIRECT_EMPLOYER` → exact employer mechanics: PDF, DOCX, resume link, or required combination.
- `OTHER_PORTAL` → fail closed until a portal-specific materialization contract is accepted.

A generic resume link does not substitute for an HH-native artifact. `CREATE_REQUIRED` or any other zero-write intent is never permission to perform a write.

## Accepted source semantics and readiness

The effective cohort after M9 uses M10 `fact-presentation-semantics-v1`:

- `SELECT` — non-destructive relevance selection; baseline facts remain present;
- `EMPHASIZE` — annotation only; no fact text/order mutation;
- `REORDER` — deterministic section-local ordering only;
- `OMIT` / `PARAPHRASE_WITHIN_FACT` — fail closed for the effective cohort.

M10 source projection hashes are not HH-native content hashes and must never be copied into M2 `expected_content_hash`.

Accepted M11 contract `effective-materialization-readiness-v1` proves semantic/spec identity, coverage and source projection for all 39 effective plans. M12 shows that current reusable-variant grouping produces no proposal eligible for human approval, so VariantSpec approval is not on the current critical path.

## Current zero-write foundations

M13 contract `current-materialization-freshness-v1` can resolve only `CURRENT_FRESHNESS_UNPROVEN`. It binds accepted M1/M11 cohort, exact spec/master/vacancy identity and current HH verification evidence. Missing, expired, mismatched or non-live evidence remains blocked. It performs no live request.

M14 contract `hh-native-serialization-evidence-foundation-v1` creates only an immutable future-evidence binding key. It does not prove HH field mapping, presentation mapping, serialization or native content identity, and `expected_content_hash` remains `null`.

M15 contract `hh-write-readback-evidence-foundation-v1` scopes future write/read-back proof while deliberately leaving mutation method, target, version precondition and read-back target unset. M4 inventory/version identity remains externally blocked.

M16 contract `first-write-authorization-package-v1` integrates those states into a zero-write package. Its current items remain blocked on native content identity, inventory/version identity, write surface and post-write read-back. Even a future technically clear package may only become `READY_FOR_EXPLICIT_AUTHORIZATION`; it never grants mutation authority.

## Accepted exact-head gate

Accepted runner:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify_m16_first_write_foundations.ps1
```

On exact implementation head `2f8f043176ff48378a47a3b3fe34f206229e71da`, it recursively verified M13 → M12 → M11 → M10 → M9 → M7 → M6 → M5 → M3 → M2 → M1 on the same clean head, without M4/live HH or M8 interactive re-review. It then ran:

```bash
python -m compileall -q src tests
python -m pytest -q
python -m ruff check .
```

It validated all M14/M15/M16 safe reports, proved zero external writes and zero materialization/mutation authority, and finished with an unchanged clean exact-head read-back.

While hosted CI issue #21 remains, this user-local Windows receipt is the acceptance evidence. Any later code/contract change supersedes it; a documentation-only follow-up does not change the accepted implementation head.

## Persistent boundaries

Still unresolved/not authorized:

- M4 live inventory/version identity;
- any M13 opportunity without current accepted freshness evidence;
- exact HH machine field/read-back keys;
- exact HH-native presentation/serialization and `expected_content_hash`;
- exact write-capable resume/profile surfaces and payloads;
- authenticated create/reuse and post-write reconciliation;
- Pipeline/ApplicationLog writes;
- application submission;
- first real HH mutation without separate explicit user authorization.
