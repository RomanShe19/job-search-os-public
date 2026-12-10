# JobSync quality foundation

Offline-only deterministic quality surface for Phase 1 of `JOBSYNC_CEO_COUNCIL_IMPLEMENTATION_PLAN_2026-09-17.md`.

It does **not** retrieve vacancies, write `Pipeline`, append `ApplicationLog`, claim source coverage, call an external model, or replace any canonical owner.

Checks provided:

- pinned owner / dependency identities and `STALE_GOLD` detection;
- fixture egress authority (`SYNTHETIC`, `SANITIZED_PUBLIC`, `USER_LOCAL_REFERENCE`);
- regression taxonomy including positive, negative, `STRETCH`, responsibility-driven, stale, conflict, injection, factual mutation and dedup cases;
- derived corporate SearchTarget parsing with exact 22-entry fail-closed guard;
- offline application-state invariants: stable opportunity identity, append-only corrections, no false submission and sent-payload immutability.

Run:

```bash
python -m pytest -q
python -m compileall -q jobsync_quality tests
ruff check .
```

External model grading is not executed by this package. The gate permits it only for fixtures explicitly marked `SANITIZED_PUBLIC`; all other fixture classes fail closed.

### Full query-matrix monitor (Linux)

`./jobsync-vps sweep --mode exhaust --max-pages 20 --json` searches the
Project / Delivery / Implementation matrix. Habr and Yandex run each query;
YADRO follows API next/count, VK checks its catalog. Caps apply per query
(hard maximum 50); `--mode smoke` uses one query and one page. Override with
`--queries "Delivery Manager" "Implementation Manager"`.

Each portal reports raw unique, matrix-relevant, salary-excluded and Pipeline-new
counts, page/query counts and termination reasons. A repeated SSR page is a
browser-capture boundary, not evidence that the underlying catalog is exhausted.
The title classifier is a discovery hint, never a semantic qualification gate.
`--match-matrix-only` filters returned vacancies while retaining raw summary counts.
Salary-excluded records remain visible with their exclusion status for audit.
Pipeline-new count is null without a loaded snapshot, never a guessed zero.

`./jobsync-vps sweep --browser-import capture.json --pipeline-snapshot pipeline.json --json`
imports an authorized read-only browser export without fetching portals. The JSON
must be an array of objects with string `portal_id`, `title`, `url`, `company`,
and optional string `salary_text`, `external_id`; no other fields are accepted.
URLs must use HTTPS on the selected portal's registered host. HH and hh.ru
(including subdomains) are forbidden. Capture only public vacancy fields; never
export cookies, credentials, authenticated HTML or account metadata. Imports do
not claim catalog exhaustion or grant submission authority. Artifacts are atomic
under the configured state root's `jobsync/sweeps`; there are no Sheets writes.
