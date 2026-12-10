# HH Retrieval — Phase 2 local fixture procedure

Phase 2 parses HH search-page structured SSR and persists only sanitized vacancy-card fixtures.

## Safety boundary

- Raw authenticated HH HTML stays on the user's machine.
- Never commit raw HTML, cookies, cURL, headers, account SSR, applicant/resume data or experiments/targeting state.
- `hh-page-sanitize` writes only the normalized allowlisted fixture contract.
- On successful sanitize, file-input mode deletes the raw HTML source.
- On `PARSE_DRIFT`/challenge/login/error, no fixture is written. Raw local evidence may remain only for local diagnosis and must not be committed.
- Missing/changed structured schema is never interpreted as an empty vacancy page.

## Local workflow

Use a real HH search page in the browser after authenticated Phase 1 PASS. Save/capture the page response locally, then run from `tools/hh_retrieval`:

```powershell
hh-page-sanitize `
  --input-html .\capture.hhraw.html `
  --output-json .\sanitized\project-p0.json `
  --source-url "https://hh.ru/search/vacancy?text=project&page=0" `
  --query-id "project-manager" `
  --partition-id "moscow" `
  --page-index 0
```

Expected safe success output is `PAGE_OK` with a card count. The generated JSON may be inspected or used as a sanitized real fixture only after secret/personal-data scan passes.

For Phase 2 acceptance, capture a few independent real search pages, including at least two non-empty pages when available and one different query/partition. Confirm stable vacancy IDs and that optional fields remain optional.

Do not start Phase 3 from this procedure. Phase 3 is a separate Transport A live-smoke gate after Phase 2 acceptance.
