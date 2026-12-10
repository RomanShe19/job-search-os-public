# HH Retrieval Adapter

User-local HH Job Search Operator for bounded retrieval, qualification and exact verification.

## Current accepted state

- MVP-A PR #14 and MVP-B/C PR #16 are released.
- Production retrieval owns 36 partitions with `max_page=9`.
- Routine incremental emits Phase18 `NEW/CHANGED` only into a normalized CandidateBatch.
- MVP-B semantic contract remains accepted/locked as `codex-cli-0.150.1-mvpb-v5`.
- Stage 6 FULL BOOTSTRAP PASS and Stage 7 G7 PASS are closed historical acceptance.
- Original post-MVP implementation plan is closed through G7.
- Issue #20 throughput/freshness remediation is closed completed.
- PR #35 released workers=6 after exact-head Windows gate and sustained saved-batch stress.
- Production semantic default/hard cap = `semantic_workers=6`.
- `jit_limit<=20`.
- PR #41 released compact keyed semantic identity transport and its reviewed verification provenance compatibility.
- PR #42 released the semantic-first canonical scheduler, read-only READY surface, and ownership-gated accepted-tab cleanup.
- No auto-apply.

Throughput release evidence:

- PR #42 tested head `8db9f4021dbd0fe71f3f7e1bd0b7e72bd38880a1`;
- tested tree `10e22696cd37c8806e4ee7e32c3ca6d3781c160d`;
- compile / focused tests / full HH pytest / Ruff / pytest-runtime isolation: PASS;
- production read-only READY extraction: PASS (`ready_count=0` at gate time);
- PR #41 merge `c8cbc43eadb36116a7053661ac0a8b87bb73883b`;
- PR #42 merge `21804d89e41f56ec11f6dd02af84169c1b3b811a`.

`ready_count=0` is an evidence result, not a failure and not permission to fabricate an application-ready vacancy. Installed-extension tab cleanup remains a bounded post-release observation; its unproven failure mode is fail-safe (the work tab remains open), while ownership/mass-close safety is covered by the accepted software gate.

Canonical current state:
`research/process/CURRENT_STATE_HH_OVERRIDE_2026-09-08.md`.

Workers=6 release evidence:
`research/process/HH_WORKERS_6_PRODUCTIONIZATION_ACCEPTANCE_2026-09-08.md`.

Implementation closeout:
`research/process/HH_OPERATOR_POST_MVP_CLOSEOUT_2026-09-08.md`.

Canonical stabilization plan and audit:

- `research/process/HH_PRODUCTION_STABILIZATION_PLAN_2026-09-08.md`;
- `research/process/HH_PRODUCTION_STABILIZATION_PLAN_AUDIT_2026-09-08.md`.

Throughput investigation and implementation plan:

- `research/process/HH_PROCESS_THROUGHPUT_DEEP_RESEARCH_2026-09-09.md`;
- `research/process/HH_PROCESS_THROUGHPUT_OPTIMIZATION_ULTRAREVIEW_2026-09-09.md`;
- `research/process/HH_THROUGHPUT_IMPLEMENTATION_PLAN_2026-09-09.md`.

## Released workers=6 evidence

Benchmark exact head `de0f927e77bd244cab52f6017fdfbf093450b2b3` on saved 120-card sample (`60 NEW + 60 CHANGED`):

- sequential `196.1596s`;
- workers=4 `73.5633s`;
- workers=5 `83.5232s`;
- workers=6 `38.7729s`, `5.0592x` vs sequential;
- zero failure/incomplete markers;
- exact coverage;
- `integrity_pass=true`.

Productionization PR #35:

- exact gated head `56c711b62796f83aad2a9e3fef4a31976aa55b57`;
- expected-head protected merge `469f0dc19ef75b41a195212ecace5f28cddb88d0`;
- production default/hard cap `6`;
- two full six-worker saved-batch windows, `240 = 120 NEW + 120 CHANGED`;
- exact coverage `240/240`;
- failure markers `0`;
- incomplete attempts `0`;
- production qualification tree unchanged;
- total wall-clock `67.5145s`.

Concurrency remains semantic read/model only; durable persistence is serialized/deterministic and HH retrieval fan-out stays sequential.

## User commands

Run from repository root:

```powershell
.\hh.ps1 process
.\hh.ps1 ready
.\hh.ps1
.\hh.ps1 recover
.\hh.ps1 status
.\hh.ps1 qualify
.\hh.ps1 verify
```

### `process`

Canonical orchestration:

`Pipeline freshness preflight → resume saved obligations or one ROUTINE retrieval → NEW/CHANGED cohort → workers=6 semantic drain to zero → selective exact verification → completion receipt`.

Properties:

- Pipeline preflight first;
- unfinished saved work resumes before fresh retrieval;
- when semantic work exists, exact verification does not run before or between semantic chunks;
- a verification-only backlog still resumes verification directly;
- one invocation performs at most one fresh ROUTINE retrieval;
- zero delta does not resurrect completed CandidateBatch work;
- semantic/verification progress survives restart;
- `STOPPED_SAFE` is not PASS;
- human mode exposes heartbeat; `--json` remains machine-clean.

### `ready`

Read-only view of already durable application-ready HH handoffs. It does not wait for the entire technical backlog to reach `COMPLETE` and performs no retrieval, verification, Google write or auto-apply.

A row is emitted only from validated immutable verification artifacts when it remains exact-live and within the accepted 24-hour evidence TTL. Newer COMPLETE verification evidence supersedes older READY evidence for the same vacancy identity.

### `run` / default

Lower-level bounded ROUTINE retrieval against the trusted active epoch.

Result:
`HH retrieval → Phase18 NEW/CHANGED → Phase14 normalization → CandidateBatch`.

Normal run never silently starts FULL_RECOVERY.

### `recover`

Explicit FULL_RECOVERY only. It uses staging and activates only after verified baseline read-back; a recovery baseline is never emitted as a normal all-NEW candidate wave.

### `status`

Read-only Operator state.

### `qualify`

Lower-level MVP-B semantic qualification. Canonical production progression should normally be driven by `process`.

Possible semantic states:

- `ACTIONABLE` — worth exact/full-JD verification, not application-ready;
- `HOLD_VERIFY` — card evidence insufficient; exact JD required;
- `SKIP_SCOPE` — card evidence establishes out-of-scope primary function.

Accepted semantic runtime: local Codex CLI `0.150.1`, model `gpt-5.6-luna`, low reasoning, no tools/web/apps/plugins.

Post-G7 behavior:

- narrow deterministic literal fast-path only for accepted hard exclusions;
- one bounded retry only for reviewed `RUNTIME_TIMEOUT` / `RUNTIME_FAILED`;
- production `semantic_workers=6`, hard cap `6`;
- parallel read/model evaluation with serialized deterministic persistence;
- `jit_limit<=20`.

### `verify`

MVP-C:

`accepted v5 ACTIONABLE + HOLD_VERIFY → exact live/full JD → eligibility/fit → preparation classification → independent final verifier → local Pipeline handoff`.

Key behavior:

- target cohort remains bounded;
- exact evidence reuses Phase10 fetch/parser/store contracts;
- exact evidence reuse requires same exact identity and <=24h TTL;
- CLOSED/ARCHIVED are terminal before semantic work;
- accepted employer-restricted exact notice may map to `ARCHIVED → SKIP_CLOSED`; real rendered challenge wins and fails closed;
- generic browser 403 remains `SESSION_CHALLENGED`; 429 remains rate-limited;
- full JD stays user-local and is not copied into Pipeline handoff;
- foreign remote requires explicit work-from-Russia evidence;
- material experience gaps are fit evidence, not automatic binary blockers;
- APPLY/STRETCH requires objective eligibility PASS;
- `LIGHT|SUBSTANTIVE` CV adaptation remains `PREPARATION_REQUIRED` and never mutates master CV automatically;
- only final-verifier PASS can produce READY local handoff;
- `pipeline_write_count=0` inside HH verifier;
- actual Google Pipeline mutation is a separate Career orchestration write and requires write → read-back;
- no auto-apply.

## Local state

```text
%LOCALAPPDATA%\JobSearchOS\hh_operator\
%LOCALAPPDATA%\JobSearchOS\hh_qualification\
%LOCALAPPDATA%\JobSearchOS\hh_verification\
```

Local runtime roots must not be committed.

## Browser lifecycle

Production closes a browser work tab only after its capture is accepted by the loopback controller **and** that exact tab was previously marked controller-owned when the controller issued its navigation. A pre-existing/manual HH tab is not marked owned merely because it happens to be on the requested URL, so it is not auto-closed. Retry/failure leaves the owned work tab available for retry. No broad tab/window enumeration or mass-close is used.

## Security boundary

Live HH execution is user-local only.

Never persist or send to repository/CI:

- cookies / Copy-as-cURL;
- Authorization headers;
- DPAPI vault contents;
- authenticated raw HH HTML;
- account-specific session material;
- bulk full-JD runtime data.

Challenge/CAPTCHA, session expiry/invalidity, 401/429, generic 403, parser drift and source-integrity uncertainty fail closed, except the accepted employer-restricted terminal notice. No CAPTCHA solving, proxy rotation, stealth escalation, WebDriver/CDP or fingerprint spoofing is implemented.

## Development verification

```bash
cd tools/hh_retrieval
python -m pip install -e '.[dev]'
python -m compileall -q src tests scripts
python -m pytest -q
ruff check .
```

While issue #21 constraint remains, production/release verification uses the accepted user-local Windows exact-head substitute for unavailable hosted Actions. Unavailable hosted checks must not be claimed as PASS.

Production acceptance of changed authenticated behavior still requires user-local evidence. Synthetic/no-retrieval evidence proves only the surface it exercises.
