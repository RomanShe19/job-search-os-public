# Browser-native HH extension — local contract

Scope: `tools/hh_retrieval/browser_extension/phase15_native/**`.

Read repository-root `AGENTS.md` and `tools/hh_retrieval/AGENTS.md` first.

## Existing Phase15 behavior

The `/command` + content-script navigation/capture protocol remains the accepted existing browser-native flow for HH search/exact vacancy evidence. M23 must not consume, rewrite or broaden those commands.

## M23 applicant-resume observation mode

The user explicitly authorized read-only observation of their own HH resume pages through this existing extension architecture. Governing decision:

`research/process/RESUME_ADAPTATION_RUNTIME_M23_BROWSER_NATIVE_READ_ONLY_AUTHORIZATION_2026-09-15.md`.

The M23 path is deliberately separate:

- the dedicated Chrome profile must already contain exactly one usable unpacked `Job Search OS Phase15 Native Capture` extension;
- launcher discovery accepts Chrome 153 unpacked entries where `state` is absent, rejects explicit disabled evidence, and verifies exact-head digests of the critical extension files with LF/CRLF normalization for Windows worktree equivalence;
- Chrome opens an extension-owned reload page that invokes `chrome.runtime.reload()`, then opens `chrome-extension://<id>/m23_wake.html`; neither page is an HH applicant page;
- that extension page reports an exact local ready handshake to `127.0.0.1:9233` and sends `m23-wake` to its own service worker;
- the service worker accepts `m23-wake` only from its own exact wake page and exact runtime version;
- the exact service worker reports an id/version/contract ready handshake before the first HH GET is armed;
- `/get-only-command` is a bounded long-poll so the wake can safely arrive before the first Python capture request becomes active and the same service-worker session can consume the short follow-up sequence;
- accepted command is `fetch_get` only;
- HH target is restricted to exact current `https://hh.ru/applicant/profile/me` or `https://hh.ru/resume/<id>` with no query/fragment, credentials-in-URL or non-standard port;
- HH request method is explicit `GET`;
- authenticated response buffering is bounded before forwarding;
- result delivery may POST only to `http://127.0.0.1:<loopback>/capture`;
- M23 performs zero HH applicant-page navigation, zero form interaction and zero mutation logic;
- raw authenticated HTML is returned to the local in-memory controller and must not be committed/pasted/logged as a safe artifact.

HH POST/PUT/PATCH/DELETE remains forbidden. Resume save/edit/create/clone/touch/publish/hide/delete remains forbidden.

The `/get-only-command` path must not consume the ordinary `/command` queue. Normal Phase15 behavior must remain backward compatible when no GET-only controller is running.

Do not depend on service-worker timers, localhost content-script injection or a loopback `webRequest` event as the M23 wake primitive. Repeated exact-head acceptance showed those lifecycle assumptions were not reliable enough. The accepted current design uses an extension-owned page plus `runtime.sendMessage`, with an explicit page-ready handshake before the first HH capture is armed.

The M23 launcher owns a bounded extension reload before each live exact-head run. Missing/disabled/stale/ambiguous extension installation, missing page-ready or worker-ready handshake, runtime-version/contract mismatch or service-worker polling failure must each fail closed with a stable diagnostic. Do not widen scope with stealth, CDP, alternate-browser or anti-detection workarounds.

Challenge/login/session failure, 401/403/429, unexpected host/path, body-size overflow, encoding uncertainty or transport uncertainty fails closed. No CAPTCHA solving, WebDriver/CDP, proxy/stealth or anti-detection changes.
