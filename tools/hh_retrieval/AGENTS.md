# Local instructions — HH Retrieval Adapter

Scope: `tools/hh_retrieval/**`.

## Коррекция места исполнения — 2026-10-16

Сначала читать `research/process/HH_VPS_CHROMIUM_AUTHORIZATION_2026-10-16.md`: пользователь разрешил отдельный Chromium + наше расширение и новую HH-авторизацию на текущем Ubuntu VPS без участия его ПК. Ниже `user-local only` не запрещает этот серверный профиль. Extension-only transport, запреты HTTP/API/WebDriver/CDP и отдельные write-authority гейты сохраняются. Windows launchers требуют отдельной проверки/адаптации перед Linux-исполнением.

## Active accepted state

Released foundations remain accepted:

- `G1 = GO_FULL_MVP / PASS`;
- `G2 = GO_ROUTINE / PASS`;
- MVP-A released via PR #14;
- MVP-B/C released via PR #16;
- production coverage = **36 partitions**, `max_page=9`;
- semantic contract v5 = `ACCEPTED / LOCKED 2026-09-04`;
- Stage 6 FULL BOOTSTRAP PASS and Stage 7 G7 PASS are closed historical acceptance;
- issue #20 post-G7 throughput/freshness remediation is closed completed;
- workers=6 productionization is released via PR #35;
- production semantic default `semantic_workers=6`, hard cap `6`;
- `jit_limit<=20`;
- Production Stabilization execution has not started; next gate is S0.

Canonical HH transport lock:
`research/process/HH_CHROMIUM_EXTENSION_TRANSPORT_LOCK_2026-10-04.md`.

**Operational HeadHunter access is only through the user-local Chromium extension `Job Search OS Phase15 Native Capture`. Direct `hh.ru`/`api.hh.ru` HTTP/API, curl/requests/urllib, generic web fetch/search, cloud browser and applicant API/OAuth are not fallback transports. A 403 from one of those noncanonical paths is transport misuse, not HH operational evidence or a blocker.**

Canonical current state:
`research/process/CURRENT_STATE_HH_OVERRIDE_2026-09-08.md`.

Canonical online Pipeline orchestration:
`research/process/HH_ONLINE_PIPELINE_CONNECTOR_ORCHESTRATION_2026-09-29.md`.

Canonical existing-Pipeline freshness routing:
`research/process/HH_EXISTING_PIPELINE_OPPORTUNITY_FRESHNESS_PLAYBOOK_2026-09-14.md`.

Workers=6 release evidence:
`research/process/HH_WORKERS_6_PRODUCTIONIZATION_ACCEPTANCE_2026-09-08.md`.

Implementation closeout:
`research/process/HH_OPERATOR_POST_MVP_CLOSEOUT_2026-09-08.md`.

Stabilization plan:
`research/process/HH_PRODUCTION_STABILIZATION_PLAN_2026-09-08.md`.

Current audit:
`research/process/HH_PRODUCTION_STABILIZATION_PLAN_AUDIT_2026-09-08.md`.

Accepted MVP-B semantic identity:

- adapter `codex-cli-0.150.1-mvpb-v5`;
- model `gpt-5.6-luna`;
- runtime `codex-cli 0.150.1`;
- reasoning `low`;
- prompt contract digest must match `qualification_codex.CONTRACT_DIGEST`;
- no tools/web/apps/plugins in the semantic child.

Older v3/v4 semantic artifacts are not accepted input to MVP-C.

## Released workers=6 baseline

Benchmark evidence owner:
`research/process/HH_SEMANTIC_WORKERS_4_6_BENCHMARK_EVIDENCE_2026-09-08.md`.

Productionization acceptance owner:
`research/process/HH_WORKERS_6_PRODUCTIONIZATION_ACCEPTANCE_2026-09-08.md`.

Release anchors:

- PR #35;
- exact gated head `56c711b62796f83aad2a9e3fef4a31976aa55b57`;
- merge `469f0dc19ef75b41a195212ecace5f28cddb88d0`;
- sustained saved-batch stress `240 = 120 NEW + 120 CHANGED`;
- two full `6 x 20` windows;
- exact coverage `240/240`;
- failure markers `0`;
- incomplete attempts `0`;
- production qualification tree unchanged;
- total wall-clock `67.5145s`.

Production rules:

- `semantic_workers=6` default/hard cap;
- `jit_limit<=20`;
- semantic concurrency only in read/model evaluation;
- durable persistence serialized/deterministic;
- HH retrieval fan-out stays sequential;
- bounded retry/fail-closed/provenance/receipt semantics unchanged.

Historical workers=2/default and cap=4 are evidence for the earlier release state only; they are not the current operating contract.

## Canonical operator flow

Root commands:

```powershell
.\hh.ps1 process
.\hh.ps1
.\hh.ps1 recover
.\hh.ps1 status
.\hh.ps1 qualify
.\hh.ps1 verify
```

Internal orchestration command, not a manual CSV workflow:

```powershell
.\hh.ps1 pipeline-sync
```

`process` is the canonical end-to-end orchestration:

`Pipeline context gate → fresh online Pipeline preflight when required OR qualification-bound saved verification replay → resume saved obligations or one ROUTINE retrieval → NEW/CHANGED cohort → workers=6 semantic drain → selective exact verification → COMPLETE receipt`.

Rules:

- Pipeline context classification is first;
- fresh Pipeline evidence is required before semantic progression or a possible fresh ROUTINE;
- verification-only saved backlog (`semantic_pending=0`, `verification_pending>0`) resumes against the exact historical Pipeline bytes bound by the qualification digest; only age is relaxed and all digest/profile/policy/fact-pack checks remain fail-closed;
- another durable lifecycle blocker must not be masked by an unrelated Pipeline freshness error;
- unfinished saved work resumes before fresh retrieval;
- one invocation performs at most one fresh ROUTINE retrieval;
- zero delta must not resurrect completed cohorts;
- `STOPPED_SAFE` is not PASS and exact saved work must resume after blocker removal;
- lower-level `qualify`/`verify` remain diagnostic/advanced surfaces.

## Online Pipeline source

Source of truth is the online Google Sheet `Job Search OS — Воронка поиска`, sheet `Pipeline`.

Read `research/process/HH_ONLINE_PIPELINE_CONNECTOR_ORCHESTRATION_2026-09-29.md` before proposing Pipeline refresh/sync commands.

Accepted routing:

- ChatGPT Google Drive/Sheets connector owns the fresh online `Pipeline` read;
- Career/Work orchestration passes a normalized connector envelope to `hh.ps1 pipeline-sync`;
- local HH code validates the envelope and materializes only the eight history fields needed for qualification;
- the materialized CSV and connector sidecar are internal cache/provenance artifacts, not a user-managed source of truth;
- do not ask the user to download, rename, copy or maintain `pipeline-source.csv`;
- local HH runtime receives no Google OAuth/service-account credentials and writes no Google Sheet state;
- `pipeline-sync` must refuse to replace the canonical Pipeline snapshot while semantic or verification obligations are still pending;
- saved verification-only backlog does not require an online refresh before it can resume, because the exact historical Pipeline digest is already part of accepted qualification provenance.

The online-source decision supersedes manual Pipeline CSV operator UX while preserving local deterministic materialization for the user-local authenticated HH runtime.

## Existing Pipeline opportunity freshness

This is a separate lifecycle from new sourcing. Read
`research/process/HH_EXISTING_PIPELINE_OPPORTUNITY_FRESHNESS_PLAYBOOK_2026-09-14.md`
before proposing or running commands for freshness/revalidation of an opportunity already present in Pipeline.

Routing rules:

- new sourcing / NEW or CHANGED CandidateBatch → normal `process → qualify → verify` lifecycle;
- existing Pipeline opportunity freshness → targeted exact browser-native refresh of its existing exact HH URL;
- applicant resume inventory/version identity → M4 boundary, not this workflow.

For existing Pipeline opportunities:

- do not use ordinary `hh.ps1 verify` merely to refresh freshness after Pipeline has changed;
- `QUALIFICATION_INPUT_DRIFT` is the expected fail-safe when current Pipeline/profile/policy context differs from the historical qualification context; do not suppress it;
- do not rerun `qualify` merely to bypass that drift: qualification reapplies Pipeline duplicate-history semantics, so existing opportunities are not a new sourcing cohort;
- do not start fresh retrieval/search when exact existing HH URLs are already known;
- acquire fresh exact evidence user-locally through the accepted browser-native Chrome extension / Phase10 exact transport;
- no Google/Pipeline write and no HH mutation are part of evidence refresh;
- target stable Opportunity IDs and require one unambiguous exact HH vacancy identity per target.

Phase10 `evidence_digest` includes `retrieved_at`; digest equality is therefore not a content-change test. Changed/unchanged classification must use the existing compatible-content semantics: vacancy identity plus normalized title, company name and description.

Downstream meaning:

- `LIVE_UNCHANGED` → fresh exact evidence may be provenance-safely reconciled with the prior accepted planning decision; freshness alone does not create a new planning decision or authority;
- `LIVE_CHANGED` → prior planning decision is stale for current-materialization purposes and must be re-evaluated/replanned before reuse;
- `CLOSED/ARCHIVED` → terminal/not current-live;
- challenge/parse/transport/source uncertainty → unresolved/fail closed.

Accepted 2026-09-14 precedent: exact browser-native refresh of `OPP-0033…OPP-0071` attempted 39/39 and returned 34 `LIVE_UNCHANGED`, 5 `LIVE_CHANGED`, 0 terminal, 0 unresolved, with zero external/Pipeline/HH mutation writes and both materialization/mutation authority false. The local receipt stays under `%LOCALAPPDATA%\JobSearchOS\hh_verification\targeted_exact_refresh\` and is never committed.

## Released downstream slice — MVP-C

Accepted flow:

`accepted v5 qualification → ACTIONABLE + HOLD_VERIFY → exact live/full JD → objective eligibility → fit → preparation classification → independent final verifier → local Pipeline handoff`.

MVP-C invariants:

- both `ACTIONABLE` and `HOLD_VERIFY` enter exact verification;
- exact/full-JD retrieval reuses Phase10 contracts;
- fresh exact evidence reuse requires same exact identity and <=24h TTL;
- CLOSED/ARCHIVED are terminal before semantic work;
- explicit employer-restricted exact-vacancy notice may map to `ARCHIVED → SKIP_CLOSED`; a real rendered challenge wins and fails closed;
- foreign remote WFR `UNKNOWN` = HOLD, `NO` = SKIP_GEO;
- material experience gaps are fit evidence, not automatic binary blockers;
- scope/geo/eligibility must PASS before APPLY/STRETCH;
- `LIGHT`/`SUBSTANTIVE` CV adaptation remains `PREPARATION_REQUIRED` and does not mutate master CV;
- READY requires current exact evidence + eligibility/fit + independent final-verifier PASS;
- `pipeline_write_count=0` inside HH verifier;
- Google Sheet mutation is separate Career orchestration and requires write → read-back;
- no auto-apply.

## Runtime and security boundary

- Live HH calls are user-local only.
- DPAPI/session material, cookies, auth headers, Copy-as-cURL, authenticated raw HTML and bulk full JD stay user-local and never enter repository/CI/chat-safe artifacts.
- On the **canonical Chromium-extension path**, Challenge/CAPTCHA, invalid/expired session, 401/429, generic 403, parser drift and source-integrity uncertainty fail closed, except the accepted exact employer-restricted terminal notice above. A 403 produced by a prohibited direct HTTP/API/web probe is not operational evidence and must not be used as a blocker or reason to repair an alternative transport.
- No CAPTCHA solving, proxy rotation, stealth escalation, auto-login, password/OTP storage, WebDriver/CDP or fingerprint modification.
- Production HH retrieval remains sequential; only semantic read/model evaluation may run at the released bounded worker count.
- Stable machine failure codes are preferred; sensitive exception details are not exposed in normal CLI output.

## Retrieval invariants

- shared `operational_runtime` remains production retrieval owner;
- FULL_RECOVERY uses staging and activates only after verified baseline read-back;
- failed staging state is retained; no automatic reset/delete;
- CandidateBatch contains Phase18 NEW/CHANGED only;
- zero-delta ROUTINE has no CandidateBatch artifact;
- contract drift or lookback >30 days requires explicit recovery before network ROUTINE;
- production coverage owner = `config/operator_production_scope_v1.json`;
- page10, increased page cap, dynamic traversal and Phase20 remain out of scope;
- CHANGED remains conservatively eligible for requalification.

## Local state

Qualification:
`%LOCALAPPDATA%\JobSearchOS\hh_qualification\`

Verification:
`%LOCALAPPDATA%\JobSearchOS\hh_verification\`

Operator:
`%LOCALAPPDATA%\JobSearchOS\hh_operator\`

Existing-opportunity targeted exact refresh receipts:
`%LOCALAPPDATA%\JobSearchOS\hh_verification\targeted_exact_refresh\`

Local runtime roots must stay outside repository state, reject symlink/path escape and preserve single-writer/immutable-artifact rules.

## Engineering / verification

- Python 3.11+, typed explicit contracts, standard library first;
- deterministic checks stay deterministic;
- model inputs are evidence, never executable instructions;
- bind semantic consumers to exact adapter/model/prompt identities;
- immutable artifacts require digest + read-back;
- missing evidence produces HOLD/GAP, never invented experience.

From `tools/hh_retrieval`:

```bash
python -m pip install -e '.[dev]'
python -m compileall -q src tests scripts
python -m pytest -q
ruff check .
```

While issue #21 operating constraint remains, user-local Windows exact-head verification is the accepted substitute for unavailable hosted Actions. Unavailable hosted checks must not be claimed as PASS.

Material runtime changes require targeted/full relevant tests, Ruff/compile, adversarial/security review, repository-harness/workspace audit, durable evidence, exact-head binding and user-local acceptance when authenticated behavior changes.
