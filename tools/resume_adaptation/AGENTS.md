# Resume Adaptation Runtime — local agent contract

Read repository-root `AGENTS.md` first. This file narrows behavior for `tools/resume_adaptation/`.

For any Windows operator command, also read `research/process/POWERSHELL_OPERATOR_COMMAND_CONTRACT_2026-09-15.md` before issuing the command. Multi-step acceptance/worktree/artifact orchestration belongs in a repository `.ps1` wrapper; chat should expose the shortest verified invocation.

## Current precedence

`research/process/RESUME_ADAPTATION_RUNTIME_CHANNEL_MATERIALIZATION_CORRECTION_2026-09-10.md` is authoritative over conflicting Google-Docs-centric wording in earlier architecture/implementation-plan documents.

`research/process/RESUME_ADAPTATION_RUNTIME_M4_CURL_SESSION_CORRECTION_2026-09-11.md` remains authoritative historical evidence for the M4 Copy-as-cURL/cookie-session attempt and its 403 outcome. Applicant-side HH API/OAuth must not be reopened unless the user explicitly changes that decision.

`research/process/RESUME_ADAPTATION_RUNTIME_M23_BROWSER_NATIVE_READ_ONLY_AUTHORIZATION_2026-09-15.md` is the later explicit user decision for read-only observation of the user's own HH resume pages. It supersedes the M4 transport restriction only for that bounded observation scope. HH POST/PUT/PATCH/DELETE and all resume mutations remain forbidden.

`research/process/RESUME_ADAPTATION_RUNTIME_M23_EXTENSION_PAGE_WAKE_CORRECTION_2026-09-15.md` is the latest authoritative M23 lifecycle correction over earlier timer, localhost-content-script and localhost-webRequest wake attempts.

`research/process/RESUME_ADAPTATION_RUNTIME_POST_M23_IMPLEMENTATION_ORDER_2026-09-15.md` is the locked order after M23: field/presentation mapping → serialization/native content identity → inventory/version identity → write surface → post-write read-back. Do not reorder these stages silently.

## Accepted/runtime checkpoints

1. `M1–M3` — **ACCEPTED**, read-only planning / zero-write intent / sanitized inventory foundations;
2. `M4` — **STOPPED_SAFE / EXTERNAL BLOCKER**, HH HTTP 403 on first authenticated GET `/applicant/resumes`; historical cURL-session path remains blocked;
3. `M5–M12` — **ACCEPTED**, render/identity, field ownership, coverage review/replan, presentation semantics, readiness and reuse foundations;
4. `M13–M16` — **ACCEPTED** on `2f8f043176ff48378a47a3b3fe34f206229e71da`; historical current-freshness/native/write/read-back zero-write foundations;
5. `M17` — **ACCEPTED** on `1ce38770a1b2d9a9178be44cb3dca6c3222e6ac1`; 34 unchanged reused, 4 changed replanned, OPP-0037 current-not-plannable;
6. `M18` — **ACCEPTED** on `3ea879c2d4be9a825c2bb09125036c4564acec17`; 38 current plans ready, 3 current coverage reviews pending, 35 current source projections ready;
7. `M19` — **ACCEPTED** on `c7464484d0db5966a9b3ee35b878778a419e9491`; exact review packet for OPP-0039/0050/0071, safe SHA `ea500a5d5a4340138b378ad6e99940d85227a3e3525c41c5f892b64665290944`, private SHA `98a9e507c4ce63dce7d6ed252bc9a4b7af088ecbf2bb6d5ad12ea945b64dee74`;
8. `M20` — **ACCEPTED**, explicit exact-plan `APPROVE_COVERAGE` for OPP-0039/0050/0071; any spec/hash/signature drift invalidates approval;
9. `M21` — **ACCEPTED** on `f79383fcf07226a9c21ee7ff0961a55dbf82bc88`; report SHA `7cf37ca9a04486b1d8ca9c632356b633b4f7f3f1f7773c3cab08a5f787566127`; 39 candidates, 38 current plans ready, 1 current-not-plannable, 0 coverage reviews pending, 38 current source projections ready, zero writes;
10. `M22` — **ACCEPTED** on exact implementation head `dca33ae599d017cf5a13b05a13664ed0e9f3442b`; report SHA `938bdfbae748b824eb23667f3c2e7eb896c9135fc3608eeb433c921b1ac83cd7`; 38 current native-evidence binding keys ready, native content identity ready 0, expected-content-hash ready 0, zero writes and no materialization/mutation authority;
11. `M23` — **ACCEPTED** on exact implementation head `544b334f172fa56201ef81e4af6270d6e2ab0743`; safe report SHA `3a81621ea1f69ce0a2919703945232dc8fe2452ba2c297f980786149bafad163`; browser-native authenticated GET-only observation found 5 resumes and 3 stable samples in 8 HH GETs, with zero HH navigation/writes and no native-content/materialization/mutation authority;
12. `M24` — **ACCEPTED / MAPPING INCOMPLETE** on exact implementation head `d32f22721429cc4fb66832398cd5e0ee2afe3a48`; report SHA `e8026677866c4dac9047926a9ffdd839ce8cc1b5617554cbab6ad99369fbc7e4`; exact structural field mapping `3/7`, presentation mapping `0/7`, all seven logical sections unresolved, zero writes and no authority;
13. `M25` — **IMPLEMENTED / EXACT-HEAD LOCAL ASSESSMENT PENDING**; bounded browser-native GET-only structural enrichment remains inside field/presentation mapping and must not advance to serialization unless complete mapping is actually evidenced.

Durable latest records:
- `research/process/RESUME_ADAPTATION_RUNTIME_M17_EXACT_HEAD_ACCEPTANCE_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M18_EXACT_HEAD_ACCEPTANCE_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M19_EXACT_HEAD_ACCEPTANCE_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M20_EXPLICIT_CURRENT_COVERAGE_DECISIONS_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M20_CURRENT_COVERAGE_DECISIONS_2026-09-15.json`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M21_EXACT_HEAD_ACCEPTANCE_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M22_CURRENT_NATIVE_SERIALIZATION_IMPLEMENTATION_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M22_EXACT_HEAD_ACCEPTANCE_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M23_BROWSER_NATIVE_READ_ONLY_AUTHORIZATION_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M23_BROWSER_NATIVE_OBSERVATION_IMPLEMENTATION_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M23_EXTENSION_PAGE_WAKE_CORRECTION_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M23_EXACT_HEAD_ACCEPTANCE_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M24_CURRENT_NATIVE_MAPPING_IMPLEMENTATION_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M24_EXACT_HEAD_ACCEPTANCE_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_M25_NATIVE_MAPPING_ENRICHMENT_IMPLEMENTATION_2026-09-15.md`;
- `research/process/RESUME_ADAPTATION_RUNTIME_POST_M23_IMPLEMENTATION_ORDER_2026-09-15.md`.

Historical M8–M16 acceptance/decision records remain valid evidence for their exact historical contracts and are not rewritten by current-state layers.

Production rollout and all external application-state writes remain unapproved.

## Release boundary

Allowed:
- parse canonical master snapshots and accepted sanitized/local evidence;
- build/verify immutable `AdaptationSpec` values and zero-write readiness/evidence-binding reports;
- accepted M17 existing-Pipeline current-HH reconciliation without replaying new sourcing/qualification;
- accepted M18/M21 downstream current readiness without rewriting historical receipts;
- accepted M19/M20 exact current coverage packet/decisions;
- accepted M22 deterministic current native-evidence binding keys scoped to exact M21 plan/evidence/projection/master identities;
- accepted M23 user-local authenticated GET-only browser-extension observation of own HH resume inventory/detail resources under the exact authorization record;
- accepted M24 offline assessment of accepted M23 structural evidence;
- M25 bounded browser-native GET-only structural enrichment over the same authorized applicant inventory/detail resource class;
- ignored local runtime artifacts and repository-safe hash/identity summaries.

Still forbidden:
- Google Drive/Docs/Sheets, Pipeline, ApplicationLog, HeadHunter or employer-portal writes;
- master resume mutation;
- HH POST/PUT/PATCH/DELETE or resume create/clone/edit/touch/publish/hide/delete;
- application submission/auto-apply;
- applicant-side HH API/OAuth reopening;
- CAPTCHA solving, proxy rotation, stealth escalation, WebDriver/CDP or fingerprint spoofing;
- raw cURL/cookies/session/authenticated HTML/DPAPI material or raw resume IDs in GitHub/chat-safe outputs;
- inventing HH native field keys, version tokens, serializer/presentation behavior, endpoints, write payloads or content hashes;
- copying source-projection hashes, M14/M22 binding keys or other internal identities into `expected_content_hash`;
- treating any zero-write milestone, including M21/M22/M23/M24/M25, as materialization/mutation authority;
- treating `READY_FOR_EXPLICIT_AUTHORIZATION` as actual authorization.

M23/M25 localhost traffic is IPC to `127.0.0.1`, not an HH request. The browser-native lifecycle uses one extension-owned wake-page navigation, zero localhost wake-page navigations, one exact page-ready handshake, bounded local control `GET` long-poll, and local result `POST`; HH request methods remain `GET` only and HH page navigation remains zero. Exact-head acceptance must preserve those method/count separations in its receipt.

A binding key is evidence scope only. A zero-write intent such as `CREATE_REQUIRED` is not permission to perform a write.

## CLI ownership

Current-path CLIs:
- `resume-adaptation-hh-current-reconciliation` — M17 current-HH reconciliation over already acquired exact evidence;
- `resume-adaptation-hh-post-m17-readiness` — M18 current-readiness integration;
- `resume-adaptation-hh-current-coverage-review-packet` — M19 exact current replacement coverage-review packet;
- `resume-adaptation-hh-post-m20-readiness` — M21 exact M20-decision-bound readiness integration;
- `resume-adaptation-hh-current-native-serialization` — M22 current native-evidence binding foundation;
- `resume-adaptation-hh-browser-native-observe` — M23 bounded user-local GET-only applicant-resume structural observation;
- `resume-adaptation-hh-current-native-mapping` — M24 accepted offline field/presentation evidence assessment;
- `resume-adaptation-hh-current-native-mapping-enrich` — M25 bounded GET-only richer structural evidence acquisition and mapping assessment.

Historical/foundation CLIs remain owned by their corresponding M1–M16 contracts, including `resume-adaptation-hh-first-write-foundations` for historical M14/M15/M16 reports.

## Fact and coverage safety

No candidate fact may be invented to satisfy a vacancy. Allowed operation vocabulary remains `SELECT`, `OMIT`, `REORDER`, `EMPHASIZE`, `PARAPHRASE_WITHIN_FACT` under the accepted section-specific constraints.

Coverage approval authority is exact-plan scoped. M8 or M20 approval cannot follow spec/hash/plan-signature drift. M21 may consume M20 only after exact identity agreement and recomputes approved projections rather than copying historical hashes.

M22 does not prove native serialization. It only creates deterministic binding keys for future native evidence. `expected_content_hash` must remain `null`; native field mapping, presentation mapping, serialization and content identity remain unresolved.

M23 acquires structural platform evidence only. M24 proves that the accepted M23 packet is insufficient for complete field/presentation mapping: `3/7` exact structural field mappings and `0/7` presentation mappings. M25 may enrich evidence through the already authorized GET-only browser path, but even a M25 PASS must keep serialization/native-content/inventory/write/read-back readiness at zero unless a later stage proves them independently.

## Materialization invariants

Before any persistent HH-native action can become eligible:
- current master revision/hash must equal the spec base;
- exact vacancy must remain LIVE and within materialization TTL;
- all applicable human gates must be satisfied by exact accepted authority;
- exact HH-native expected content identity must exist;
- exact active inventory/version identity must be proven without conflicts;
- exact write-capable method/target/payload/version precondition must be proven;
- any write must be followed by authenticated exact read-back/reconciliation;
- submitted-version provenance must be captured;
- separate explicit user authorization must exist before the first real HH mutation.

M4's cURL-session path remains externally blocked. M23's later explicit authorization opens only the bounded browser-native GET-only observation path; M25 reuses that same read-only authority and does not reopen API/OAuth or authorize a write. Inventory/version identity, write surface and read-back remain independent blockers.

## Verification

For Python changes use the same interpreter for:

```bash
python -m compileall -q src tests
python -m pytest -q
python -m ruff check .
```

When a change also touches `tools/hh_retrieval`, run its full compileall/pytest/Ruff gate too. M25 does not change `hh_retrieval`, but its exact-head acceptance intentionally reruns the full `hh_retrieval` gate because it depends on the browser-extension GET-only transport.

While hosted CI issue #21 / monthly quota remains, subsystem acceptance requires the user-local Windows exact-head gate. A code/contract change after a receipt supersedes that receipt for current-head acceptance.

PowerShell acceptance orchestration must follow `research/process/POWERSHELL_OPERATOR_COMMAND_CONTRACT_2026-09-15.md`. Do not paste multi-step bootstrap logic into chat when a repo wrapper can own it.

Accepted/current gates:
- M17: `tools/resume_adaptation/scripts/verify_m17_current_hh_reconciliation_acceptance.ps1`;
- M18: `tools/resume_adaptation/scripts/run_m18_acceptance.ps1`;
- M19: `tools/resume_adaptation/scripts/run_m19_coverage_review.ps1`;
- M21: `tools/resume_adaptation/scripts/run_m21_readiness.ps1`;
- M22: `tools/resume_adaptation/scripts/run_m22_native_foundation.ps1`;
- M23: `tools/resume_adaptation/scripts/run_m23_browser_native_observation.ps1`;
- M24: `tools/resume_adaptation/scripts/run_m24_native_mapping.ps1`;
- M25: `tools/resume_adaptation/scripts/run_m25_native_mapping_enrichment.ps1`.

Before any future write-capable materializer, fresh-read repository-root `AGENTS.md`, `research/SOURCING_GATES.md`, `research/process/APPLICATION_PRE_SEND_GATE.md`, and require separate explicit user authorization for the first real HH mutation.
