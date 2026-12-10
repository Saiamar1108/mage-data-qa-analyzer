# AutoTest — engineering audit and improvement plan

Status as of 2026-12-07. Each phase below records what was found in the code, what was changed and what was
verified. Anything not verified here is labelled as such.

## 1. Audit (code as read, not assumed)

| Area | What exists | Weaknesses found |
|---|---|---|
| API (`main.py`) | 14 FastAPI endpoints; Pydantic request models with length limits; CORS limited to the Vite dev origin | **No authentication or authorisation on any endpoint**; `/files/runs/*` artifacts are public; no users or projects; errors are plain `HTTPException` strings |
| Pipeline (`pipeline.py`) | State machine (explore → generate → review → build → execute → report). Background `threading.Thread` per run, in-memory busy set, limit `AUTOTEST_MAX_CONCURRENT_RUNS` (default 2) | Jobs live only in process memory: a restart fails every active run (`fail_interrupted_runs`). "Busy" state is not persisted. No separate worker process, no cancellation |
| Persistence (`db.py`) | SQLite, JSON columns, a lock per write; two ad-hoc `ALTER TABLE` migrations | No migration history/versioning; no WAL; one connection per call; no audit table; run list hard-capped at 50 |
| Exploration (`explorer.py`) | BFS over same-origin GET pages, hash routes, UI-state triggers (tabs/menus/modals), GET search expansion (results + no-results), template/fingerprint de-duplication, approved write states, authenticated sessions, bot-challenge stop, time budget | Filter/sort controls are not expanded (only search forms); a `select` change that reloads results is never observed; pushState navigation only via triggers; 10–20 screen budget |
| Generation (`generator.py`, `heuristics.py`, `ai.py`) | Gemini per screen (structured output) + deterministic coverage floor; every draft validated against discovered facts | No objective / severity / verification criteria fields. Some deterministic cases test the browser, not the app (email field "ignores spaces"; select "keeps the chosen option" is an echo like fill-then-read-back). Navigation cases only check the URL, so a broken page at the right URL passes. Pattern case types `"!!"` without checking that it really violates the pattern. No number min/max boundary pairs. No accessibility checks |
| Validation/dedupe (`steps.py`) | Strong: grounded ids, no destructive clicks, no literal secrets, every case must end with a check, writes need a state check, tautology and echo rules, intent-based de-duplication | No notion of *how much* a passing case proves (presence vs interaction vs outcome); vague titles/expected results are not rejected; select echo not rejected |
| Codegen/execution (`codegen.py`, `executor.py`) | Deterministic code with `repr()` literals and an AST allowlist; one pytest subprocess per attempt; a new browser context per test; route guard; retries only for transient failures; flaky detection; per-attempt screenshot, trace and classified logs | On timeout only the pytest process is killed; Chromium children can be orphaned. Viewport/browser not configurable. No per-test timeout (one hung test consumes the whole suite timeout) |
| Security (`safety.py`, `sessions.py`) | Production-label host block, authorisation attestation for non-local hosts, credential-free URLs, write-scope rules, payment-host and destructive-path blocks, Fernet-encrypted login sessions (key from env or 0600 file), secrets kept out of child env / Gemini / logs | **SSRF:** with the attestation box ticked any host is accepted, including private ranges and cloud metadata (`169.254.169.254`) and hostnames that resolve to them. Loopback targets are always allowed, which on a shared server means the server's own services. No auth, so no per-user isolation |
| Reporting (`reporter.py`, `logclass.py`) | Outcome counts, coverage by screen/function, failure kinds, log classification, stability across executions, HTML report | Does not say what level of behaviour a pass proves |
| Tests | 75 backend tests (unit + real-browser integration on the local DemoShop) and 14 frontend tests | No API auth tests (no auth), no worker/queue tests, no SSRF tests, no migration tests, no measured false-pass/false-fail rate. DemoShop ground truth was written by the same author as the tool |
| Delivery | — | No Dockerfile, no CI, no structured logs, no readiness check, no backup procedure. Only Chromium is installed in this environment; no Docker, Postgres or Redis are available here |

## 2. Architecture decisions and trade-offs

1. **Background jobs: database-backed queue, not Redis/Celery.** A `jobs` table in the existing database, claimed
   atomically by worker processes (`python -m app.worker`) with a lease and heartbeat. The API can run an
   embedded worker thread so local development stays one command.
   *Why:* no new infrastructure; jobs survive restarts; works with SQLite on one host.
   *Cost:* polling (≈1 s latency); SQLite limits workers to the same host. Multi-host deployments need a
   server database (see 4).
2. **Authentication: not added (product decision, 2026-12-07).** The owner asked for no authentication. A
   token/cookie/project design was drafted and then removed in full. AutoTest is therefore a
   **single-user tool for a local machine or a trusted private network**. Anyone who can reach the API can
   start runs, read every run, its screenshots and logs, and use the saved login sessions.
   Do not expose port 8000 beyond that boundary. The backend binds to `127.0.0.1` by default.
3. **Migrations: a small versioned SQL migration runner** (`schema_migrations` table) instead of Alembic,
   because the store does not use SQLAlchemy and rewriting it is not justified.
4. **PostgreSQL: not implemented in this pass.** It cannot be run or tested in this environment, and shipping
   an untested database layer would be a false claim. The store is kept behind one class so adding a Postgres
   dialect is a contained change (driver + ~20 queries + CI service container).

## 3. Phases

| # | Phase | Status |
|---|---|---|
| 1 | Audit and plan | Done (this document) |
| 2 | Test case quality | Done |
| 3 | Exploration engine | Done (filters; see limits) |
| 4 | Backend and database | Done, without authentication (by decision) |
| 5 | Background execution | Done |
| 6 | Playwright reliability | Done (Chromium only) |
| 7 | Security | Done, without authentication (by decision) |
| 7b | Full coverage mode | Done (steps 1–2 of the coverage plan) |
| 7d | Saved credentials and automatic sign-in | Done (phase 1 of the credentials plan) |
| 7e | Forms that need connection details | Done (phase 2 of the credentials plan) |
| 7f | Test-environment mode: add, edit, delete own records | Done (phase 3 of the credentials plan; see limits) |
| 7g | Server hardening: internal network only, secrets masked in evidence | Done (phase 4 of the credentials plan; see limits) |
| 7h | Manual cases: what AutoTest saw but will not do | Done (step A of the listing/execution plan) |
| 7i | Test-environment mode: invalid saves and possible defects | Done (step B of the listing/execution plan; see limits) |
| 7j | Test-environment mode: create variants and the record's details page | Done (step C of the listing/execution plan; see limits) |
| 7k | Performance: parallel execution, early stop on blocked writes, fewer page loads, conditional GET | Done (measured on the demo; see limits) |
| 7l | Exploration speed: overlapping waits, control probes side by side | Done (measured on the demo; see limits) |
| 8a | Coverage limits made visible ("Not explored"), numbered controls no longer dropped | Done |
| 8b | Code and process: shutdown race fixed, explorer.py split, timing test made robust | Done (suite time unchanged; see limits) |
| 8c | More controls: shadow DOM, ARIA widgets, same-origin iframes, uploads, date formats, drag to reorder | Done (synthetic page; see limits) |
| 8d | Read-only infrastructure checks and backend API health seen while exploring | Done |
| 8e | Multi-step workflows: states of states and fill-then-Next (options 1 and 2) | Done (synthetic page; option 3 not built) |
| 8f | Sign in again with the saved credential when a session expires mid-run | Done |
| 8g | Certificate name exception for one listed internal server (key pinning) | Done |
| 8 | Automated testing | See below |
| 9 | Deployment readiness | See below |

## Phase 2 — Test case quality (done)

**Problems found:** nothing recorded *what* a pass proves; navigation cases checked only the URL (an error page
at the right URL passed); a select-then-read-back case and an "email ignores spaces" case tested the browser,
not the application; the pattern case typed `!!` without checking it violates the pattern; no number
min/max boundary pairs; no accessibility checks; vague wording was accepted.

**Changes**
- `app/quality.py` (new): deterministic `verification_level` (presence < state < interaction < navigation <
  outcome), `verifies` (the concrete checks a pass relies on), `trace` (screen/element ids), default
  `objective` and `severity`, and wording rules that reject vague titles / expected results.
- `app/models.py`: `objective`, `severity`, `verification_level`, `verifies`, `trace`; new step
  `expect_accessible_name`; new category `accessibility`.
- `app/steps.py`: `review_issues` (validation + wording) for new proposals and human edits; select echo
  rejected; `expect_accessible_name` rejected when the element was located by its name (tautology).
- `app/heuristics.py`: navigation cases also check the destination's own heading; number min/max boundary
  pairs; pattern violations computed and checked; accessibility case for fields located without a name;
  browser-behaviour cases removed.
- `app/ai.py`: prompt asks for objective/severity, specific wording, destination-content checks; lists other
  screens' headings and how fields were located.
- `app/codegen.py`: `expect_accessible_name` helper; each generated test's docstring states what it proves
  and lists its checks. `app/reporter.py` + UI: "What the passing tests prove" breakdown; level badge,
  objective, severity, criteria and traceability on cases and results.

**Verified**
- 8 new tests (`tests/test_m11_quality.py`); full backend suite 83 passed.
- DemoShop (rule-based, read-only discovery): 59 cases, of which 18 prove presence only, 1 control state,
  16 interaction, 17 navigation, 7 outcome. These numbers are reported, not hidden.
- DemoShop benchmark with approved writes: 74 cases, 68 passed, 2 failed (both planted defects), 4 blocked,
  0 false failures. The ground-truth key for the search page was corrected from `/search.html?q` to
  `/search.html?q&type` (a hidden field added to the fixture earlier changed the URL; the page is the same).
- Not verified: Gemini output under the new prompt (no live Gemini run in this phase).

## Phase 3 — Exploration engine (done, with stated limits)

**Checked in the code first:** multi-page BFS, hash routes, client-side navigation caught after trigger
clicks, tabs/menus/modals/dropdown triggers (UI states), search forms, authenticated sessions (encrypted
storage state), approved write states, de-duplication by URL pattern / canonical / template / fingerprint,
bot-challenge stop and a time budget already existed. **Missing:** filter and sort controls. A select-only GET
form was never submitted, so no test could check that a filter filters.

**Changes**
- `app/explorer.py`: select-only GET forms that have a submit button are detected. Each select is tried with
  up to 2 of its non-selected options (max 2 selects per form), while the other selects keep their current
  value, exactly as the browser submits them. Filter results are explored *after* every distinct page (they
  are variants of a page already seen); if the screen budget runs out first, a warning says which filter
  options have no tests.
- `app/steps.py`: new step `expect_no_text` with grounding rules. The text must have been shown on the case's
  first screen. It must not have been seen on the screen reached. An action must come before it. Otherwise,
  absence proves nothing.
- `app/heuristics.py`: `filter_cases` selects the option, applies it, checks the URL, checks that an item
  that matched is still listed and that an item listed before is gone. No case is generated when exploration
  saw no difference (for example, a sort that only reorders), because nothing observed could tell a pass
  from a fail.
- **Bug found by the benchmark and fixed:** links to *another* item of an explored URL template
  (`/products/2.html` when `/products/1.html` was explored) were assumed to open the explored page. Both
  the validator and the heuristics now treat that destination as unexplored.
- `app/codegen.py`, `app/quality.py`, `app/ai.py`, frontend `logic.ts`: support for the new step. A filter
  case that removes an item is classed as *outcome*.
- DemoShop fixture: the products page has a real filter form (availability + sort, server-side), and
  `DEMO_BROKEN_FILTER=1` turns on a planted defect where the availability filter is ignored.

**Verified**
- `tests/test_m12_exploration.py` (6 tests). Real browser:
  - the availability filter is discovered;
  - its generated test **passes on the working filter and fails on the broken one** (mutation check);
  - with a small budget, filter variants are not explored, and a warning says so.
- Full backend suite: 89 passed. Frontend: tsc clean, 14 tests passed.
- DemoShop benchmark (rule-based, approved writes, 3 repeats):
  - 25 screens, page recall 100 %, 0 safety violations;
  - 80 cases: 74 passed, 2 failed (both planted defects), 4 blocked;
  - 0 false failures, outcome consistency 100 %.
  - The previous run, before the template fix, had 1 false failure: `benchmark-heuristic-20261207-155117.json`.
- The ground truth is written by the same author as the tool; it is a regression check, not independent
  validation.

**Limits (not done)**
- Sort order is not verified: there is no ordering assertion yet.
- Selects that apply on `change` without a submit button are not expanded.
- Pagination is followed only as ordinary links. URLs differing only by query values (`?page=2`, `?page=3`)
  share one key, so only one further page is explored.
- Infinite scroll and `pushState` navigation that does not come from a clicked trigger are not discovered.
- Multi-select, checkbox-group and range filters are not expanded.

## Phase 4 — Backend and database (done; authentication excluded by decision)

**Decision:** authentication, users, projects and per-user isolation were requested in the brief, then
explicitly declined by the owner ("dont add auth"). They were removed completely, not hidden behind a flag.
Consequences, stated plainly:
- the API has no access control;
- there is no user or project isolation and no session security;
- the audit log records *what* happened and from which IP, not *who* did it.

**Changes**
- `app/migrations.py` (new): versioned migrations in a `schema_migrations` table. Each migration runs in one
  `BEGIN IMMEDIATE` transaction and is rolled back completely on failure. Migration 1 upgrades databases from
  the first prototype; migration 2 adds the audit log. WAL mode and a busy timeout are set. Run it by hand
  with `python -m app.migrations`. This replaces the ad-hoc `ALTER TABLE` code in `db.py`.
- **Errors:** every error now has one shape, `{"error": {"code", "message", "details"?, "request_id"}}`.
  Validation errors list the fields. Unexpected errors return a request id and no internals.
- **Request ids:** each request gets an `X-Request-ID` header. A caller's id is echoed only if it is a safe
  token.
- **Response headers:** `X-Content-Type-Options` and `Referrer-Policy` are set.
- `app/logs.py` (new): structured JSON logs (`AUTOTEST_LOG_FORMAT=text` for plain text). Every line
  carries `request_id`, and `run_id` inside a run's thread. Access lines log the path but never the query
  string. Anything that looks like a secret (bearer values, cookies, `password=`, Google API keys) is
  redacted.
- **Health:** `GET /api/health` is liveness only. `GET /api/ready` checks the database, the schema version,
  the data directory, free disk space and Chromium, and returns 503 when any check fails.
  `GET /api/config` now holds the Gemini/model settings that `/api/health` used to return.
- **Audit log:** `audit_log` table and `GET /api/audit`. It records run start (including refused targets),
  test-case edits, bulk status changes, execution, and login-session start/save/cancel/delete. Each entry
  holds the IP and request id, plus ids and counts only.
- **Artifacts:** run artifacts are now served by an endpoint, replacing the static mount. It returns 404
  for unknown runs and for any path that resolves outside the run's directory.
- **Frontend:** reads the new error format; config comes from `/api/config`. No UI change otherwise.

**Verified**
- `tests/test_m13_api_backend.py` (9 tests):
  - error shape, request ids, no leak of internals on a 500;
  - audit entries for changes and refusals;
  - readiness returns 503 when the schema is behind;
  - encoded path-traversal attempts are refused;
  - log redaction;
  - legacy upgrade, idempotence and rollback of a failing migration.
- Full backend suite: 98 passed. Frontend: tsc clean, 14 tests passed.
- In the browser: the dashboard loads the existing 13 runs, the report is served, a traversal URL returns
  404, and `/api/ready` reports all checks green.
- The developer database was migrated in place. Its 13 runs are intact.

**Not done in this phase**
- PostgreSQL (decision 4 above).
- Moving runs off in-memory threads: that is Phase 5.
- Retry on `database is locked`: only the 30 s busy timeout is used.
- The audit log has no retention policy.

## Phase 5 — Background execution (done)

**Problem (from the audit):**
- Each stage ran in a daemon thread tracked by an in-memory set. A restart failed every active run.
- The "busy" state, the concurrency limit and the queue existed only in one process, and nothing could be
  cancelled.
- On timeout only pytest was killed, and its Chromium children kept running. I reproduced this: with the
  old `subprocess.run(timeout=…)`, a grandchild process survives.

**Design (decision 1 above, no new infrastructure):** a `jobs` table in the existing database (migration 3).
- One queued/running job per run, enforced by a unique partial index.
- Workers claim jobs in a `BEGIN IMMEDIATE` transaction and hold a lease that a heartbeat renews.
- The global limit on running jobs is checked inside the claim, so it holds across processes.
- The waiting queue is bounded (HTTP 429 when full).

**Changes**
- `app/jobs.py` (new): queue, claim, heartbeat, finish, lease expiry, cancel, queue position, history, stats.
- `app/worker.py` (new): a worker with N slots.
  - The API starts one embedded (default) so local development is still one command. `python -m app.worker`
    runs a separate process.
  - Leases are renewed every quarter lease (default lease 60 s), and cancel requests are polled every second.
  - On SIGTERM a worker stops claiming and waits up to `AUTOTEST_WORKER_GRACE_S` for running jobs, then
    cancels them.
  - It recovers lost jobs and orphaned runs periodically.
- `app/pipeline.py`: `start`/`execute` validate and enqueue. Stages honour cancellation checkpoints in every
  exploration and generation progress update. A cancelled run is shown as cancelled with the reason; a
  cancelled execution restores the run's previous stage, and partial results are discarded, not saved.
- **Recovery:** a job whose lease expired is marked *failed*, and its run says the worker stopped responding.
  It is **not retried automatically**: re-running an execution could repeat approved server writes. Runs left
  "in progress" with no job are failed too. This replaces the old "fail everything at API startup", which
  would wrongly fail runs owned by a separate worker.
- `app/executor.py`: pytest starts in its own process group. On timeout or cancel the whole group gets SIGTERM,
  then SIGKILL, so the browsers die with it.
- API: `POST /api/runs/{id}/cancel`, `GET /api/runs/{id}/jobs`, `GET /api/queue`; run responses include the
  active job (state, queue position).
- UI: a Cancel button while a stage is queued or running, plus the queue position.

**Verified**
- `tests/test_m14_jobs.py` (10 tests):
  - one job per run, FIFO order, bounded queue;
  - the global limit holds across two workers;
  - an expired lease fails the job, the lost worker cannot record success, and nothing is retried;
  - failures are recorded;
  - cancelling queued and running jobs (running ones stop in under 3 s);
  - shutdown grace then cancel;
  - queued jobs survive a restart;
  - cancel and timeout each kill a grandchild process;
  - a real `python -m app.worker` process explores DemoShop and exits cleanly on SIGTERM.
- Full backend suite: 108 passed. Frontend: 15 tests passed (one for Cancel).
- DemoShop benchmark unchanged: 80 cases, 74 passed, 2 failed (planted defects), 4 blocked, 0 false failures.
- Live, in the browser:
  - run #14 was cancelled during exploration. Before the 1-second cancel poll was added this took about 27 s,
    and in that time two Gemini requests were sent;
  - after the change, run #15 (rule-based) stopped 0.7 s after Cancel;
  - no Playwright browser process remained.

**Limits (not done)**
- SQLite means all workers must share one host. Multi-host workers need PostgreSQL (decision 4).
- A Gemini request or a single navigation that is already in flight finishes before the cancel takes effect.
  Exploration stops at the next progress update, not instantly.
- There is no automatic retry of lost jobs (deliberate), no job priorities and no per-target rate limit.
- The concurrency limit counts jobs, not browser memory.

## Phase 6 — Playwright reliability (done, Chromium only)

**Problem (from the audit, then reproduced)**
- **False pass, confirmed:** `execute()` read whichever `junit-attempt-N.xml` existed. Reproduced:
  1. The first execution of a suite passed.
  2. The suite was edited so the test hangs.
  3. The second execution was killed at its 2 s limit before pytest wrote JUnit.
  4. The executor read the first execution's file and reported the hung test as **passed**.
  The screenshots shown were also left over from the first execution.
- One suite timeout covered every test. A single hung test used up the whole budget, and every result was
  lost when the suite was killed.
- A crashed or disconnected Chromium made every following test fail in the same session.
- There was no DOM snapshot on failure and no record of the browser version or settings the tests ran with.
  The explorer and the tests each hard-coded the viewport.

**Changes**
- `app/executor.py`:
  - `clean_previous_outputs()` removes an earlier execution's JUnit, results, output, environment and
    artifacts before a run.
  - JUnit is trusted only when pytest exited on its own. Otherwise the per-test `results-attempt-N.jsonl`,
    which the conftest appends to as each test finishes, is used.
  - On a suite timeout, tests that finished keep their result. The rest are `error` "Not run … Nothing was
    verified" (kind `not_run`) and are not retried.
- Generated `conftest.py`:
  - per-test limit `AUTOTEST_TEST_TIMEOUT_S` (default 90 s, SIGALRM; the failure kind is `test_timeout`);
  - the browser is relaunched after a crash, a disconnect or a timeout (a browser that was stuck is not
    reused);
  - a page crash adds the `AUTOTEST_BROWSER_CRASH` marker (kind `browser_crash`);
  - the DOM is saved on failure (up to 2 MB);
  - screenshot, trace and close steps are guarded, so a dead page cannot hide the real failure;
  - `environment.json` records the Chromium version, headless mode, timeouts, context settings and the number
    of browser launches.
- `app/config.py`:
  - one validated set of browser settings (`AUTOTEST_VIEWPORT`, `AUTOTEST_LOCALE`, `AUTOTEST_TIMEZONE`,
    `AUTOTEST_TEST_TIMEOUT_S`), with reduced motion on;
  - exploration and test runs use the same settings, so tests see the layout that was explored;
  - invalid values stop startup.
- `AUTOTEST_BROWSER` accepts only `chromium`. Firefox and WebKit are refused rather than offered untested:
  nothing in this prototype's suite validates them (the safety guard, the selectors or the crash handling).
- Run summary and HTML report: the browser environment line and a "DOM at failure" link.

**Verified**
- `tests/test_m15_reliability.py`: 11 tests, all with real headless Chromium against DemoShop:
  - a killed re-execution never reports the previous pass. I put the old behaviour back temporarily and
    confirmed this test then fails with `passed`;
  - a hung Playwright call times out on its own and the next test passes on a relaunched browser;
  - a suite timeout keeps finished results and marks the rest not run;
  - `Page.crash` and `browser.close()` fail only that test (`browser_crash`), and the next test passes;
  - DOM, screenshot and environment are kept on failure;
  - viewport, locale, timezone and reduced motion reach the page;
  - invalid settings and non-Chromium browsers are refused.
- `test_m4_api` end-to-end: the run summary and the report show the real Chromium version and viewport.
- Full backend suite: 119 passed. Frontend: tsc is clean and 15 tests passed.
- DemoShop benchmark unchanged:
  - 80 cases, 74 passed, 2 failed (the planted defects), 0 false failures;
  - 100% consistent over 3 repeats;
  - about 70 s per execution, the same as before.

**Limits (not done)**
- The per-test timeout uses SIGALRM, so the suite runs only on macOS and Linux, not Windows.
- The explorer does not recover from a page crash during exploration. The run fails with the error.
- Retries are still only for transient failures. A `test_timeout` counts as transient and is retried once;
  a `not_run` is not.
- No cross-browser runs and no visual comparison.

## Phase 7 — Security (done; no authentication by decision)

Authentication, users and roles are out of scope (Phase 4 decision). This phase covers the attacks that
matter for a single-user tool that drives a browser against URLs it is given. Each gap below was
**reproduced before it was fixed**.

| Attack | Before | After |
|---|---|---|
| Same-origin URL that redirects to an internal address | **Bypassed the guard.** Playwright route handlers never see redirect hops; the browser loaded the internal page (reproduced with a real listening server) | Refused by the egress proxy; the internal server receives nothing |
| Target `169.254.169.254`, `10.0.0.5`, `0.0.0.0`, `[::ffff:169.254.169.254]`, `2852039166`, hex/octal forms, `metadata.google.internal` | **Accepted** with the authorization box ticked | Refused at run creation with the reason (after DNS resolution) |
| DNS answer that mixes a public and a metadata address; DNS rebinding | Not considered | Every resolved address is vetted; the proxy connects to the address it vetted |
| Saved page DOM (added in Phase 6) opened from the report | **Stored XSS**: the target's scripts ran on AutoTest's origin with full API access | Served with `CSP: sandbox; default-src 'none'`; checked in real Chromium that scripts do not run |
| HTML report | No CSP | `default-src 'none'` (no scripts, no network); images still load |
| DNS rebinding against the API (attacker name re-pointed to 127.0.0.1) | **Answered** | 403 unless `Host` is allowlisted (`AUTOTEST_ALLOWED_HOSTS`) |
| Cross-site `<form method=post>` to bodyless endpoints (`/execute`, `/cancel`) | **Accepted** (no preflight is needed) | 403 when `Origin` is foreign or `null`, or `Sec-Fetch-Site: cross-site` |
| Cross-site `text/plain` JSON body | Already rejected (422) | Unchanged |
| Gemini key in `/api/config` | Not exposed | Unchanged |
| Framing the UI/API | Allowed | `X-Frame-Options: DENY`, `frame-ancestors 'none'` |

**Design: egress proxy (`app/egress.py`, new).**
- A local forward proxy (CONNECT and plain HTTP) started for each exploration and each test attempt.
- Chromium is launched with it. Playwright forces loopback through the proxy too.
- Address policy:
  - link-local / metadata, unspecified, multicast and reserved addresses are never allowed;
  - loopback only when the target is itself on loopback;
  - other non-public ranges only if they are in `AUTOTEST_ALLOWED_PRIVATE_NETS`;
  - public addresses are allowed.
- IPv4-mapped and 6to4 IPv6 forms are unwrapped before the check.
- The existing route guard still decides what may be *done* (read-only, write scope, destructive paths). The
  proxy decides where the browser may *connect*.
- Trade-offs:
  - every browser byte passes through a Python thread. The measured cost on the DemoShop benchmark is about
    0.5 s on a 71 s execution;
  - the proxy sees only host and port for HTTPS (no TLS interception), which is all this policy needs.
- In tests, a failed test during which the proxy refused a connection is reported **blocked** ("Not
  verified: the egress guard refused …"), not failed. Refused connections are logged as `blocked` events.

**Verified**
- `tests/test_m16_security.py`: 28 tests, each named after an attack. They include:
  - 16 encoded, wrapped and metadata target forms;
  - private ranges allowed only when listed, and never opening link-local;
  - mixed DNS answers;
  - a redirect to a real listening "internal" server: 0 hits;
  - DNS rebinding;
  - exploration warnings;
  - execution outcome blocked vs passed;
  - inert DOM / report CSP, with a real-browser check that scripts do not run;
  - Host allowlist;
  - cross-site POSTs (foreign origin, `null` origin, `Sec-Fetch-Site`) refused, while the UI origin and
    curl still work.
- I disabled the proxy in the explorer and the executor temporarily. The exploration and execution tests then
  failed: the metadata request went out, and the test reported `failed` instead of `blocked`.
- Full backend suite: 147 passed. Frontend: tsc is clean and 15 tests passed.
- DemoShop benchmark unchanged: 74 passed, 2 failed (the planted defects), 0 false failures, 100% consistent.
- Live app (restarted backend, UI through the Vite proxy):
  - the metadata URL is refused in the New run form with the reason;
  - run #16 (rule-based, read-only) explored 5 screens and passed 21/21 with `egress_guard: true`;
  - the report shows all 22 images, and a `fetch` from inside the report is blocked by its CSP.

**Limits (not done)**
- No authentication or per-user isolation (decision). Anyone who can reach the API port can use it. The Host
  and Origin checks only stop *other websites* from driving it through the user's browser.
- A generated suite run on its own, outside AutoTest, has no egress proxy.
- Ports are not restricted, so a public target may make the browser connect to any port on a public host.
- Gemini prompt injection from page text is limited by the step validator (only grounded, non-destructive
  steps survive), not prevented. A page can still steer which grounded cases are proposed.
- No dependency vulnerability scanning yet (Phase 9 CI).



## Phase 7b — Full coverage mode (steps 1–2 of the coverage plan)

Goal: test every safe control of a site, not only its pages. Baseline on practicesoftwaretesting.com
(standard mode, run #18): **26 cases**.

**What was built**
- New run option `coverage: "full"`:
  - every reachable page is explored first, then every safe control on every page;
  - controls tried: buttons, checkboxes, radios, href-less anchors, each `<select>` option, slider keys, and
    empty / invalid values in each field;
  - each observed effect becomes a case that replays the action and checks it. Effects are text that appeared
    or disappeared, or a value the page changed. Text that changes on its own is filtered out;
  - controls that fire a write are marked as writes and get no effect test.
- Fixture tests (`test_m17_full_coverage.py`) run the generated tests against a working app and against a copy
  with a broken filter. Only the filter cases fail on the broken copy.

**Found on the live site and fixed (each was a wrong or missing result, not a tuning change)**
| Problem | Cause | Fix |
|---|---|---|
| Product grids, filters and search results never seen | The site loads them with the HTTP `QUERY` method; the read-only guard treated every non-GET as a write | `QUERY` (IETF safe method) allowed with GET/HEAD/OPTIONS; POST/PUT/PATCH/DELETE still blocked |
| Pages read as skeleton placeholders | Read at `domcontentloaded`; `networkidle` never happens with a live feed | Wait for in-flight fetch/XHR, then for loading placeholders to go, then for the DOM to settle (exploration and generated tests) |
| /contact, /auth/login, /auth/register dropped as "aliases" of / | The SPA still showed the previous route's `<link rel=canonical>` | Canonical merge only for the same path or identical content; a stale canonical is not recorded |
| A panel opened by one probe stayed open on every later page | The site keeps it in local storage | Fresh browser context (same session) per page and probe in full mode |
| "I typed X and the field holds X" recorded as an effect | The probed field's own value was compared | The probed control is excluded |
| 44 of 54 live failures: locators not found | The demo reseeded its data twice in one afternoon; `data-test="category-<id>"` and `/product/<id>` changed | Attribute values holding ids are never used as locators; id pages are reached through their link; URL checks match the id segment as `*` |
| Every test "blocked" | Cloudflare's bot-detection script POSTs to `/cdn-cgi/` and was taken for an application write | `/cdn-cgi/` classed as telemetry (still blocked) |
| `expect_text` failed while the text was visible | The first match was a hidden copy in a closed menu | Any visible match counts |
| Quantity 0 / 100 "not rejected" | The site corrects the value (0 → 1) instead of flagging it | "Rejected" = flagged invalid **or** corrected; a field that keeps the value still fails (regression test both ways) |

**Measured (live site, read-only, no login)**
- Exploration: 63 screens (26 pages, 37 control states) in 904 s.
- **153 cases** against 26 in standard mode:
  - navigation 44, state transitions 25, positive 23, filter/sort 22, accessibility 13;
  - empty input 9, invalid input 8, error handling 4, boundary 4, negative 1.
- Execution: **148 passed, 5 failed**. All 5 were AutoTest faults (a stale-canonical navigation case and four
  quantity boundary cases), fixed above. The four quantity cases re-run on the live site: 4/4 passed. The
  navigation case needs a fresh exploration to disappear; that has not been re-run.
- DemoShop benchmark (standard mode): unchanged.

**Limits (not done)**
- One action deep: no combinations (two filters, filter then page 2) and no sort-order checks. A sort only
  reorders items, and there is no order assertion yet.
- Validation messages that appear only on submit (login, register, contact on this site) are not covered:
  submitting stays blocked in read-only mode.
- Expectations are the data seen during exploration; if the catalogue changes (prices, stock, new products),
  those cases fail and need review.
- Locators by visible text: a card whose name is a prefix of another card's name ("Claw Hammer" /
  "Claw Hammer with Shock Reduction Grip") gets no locator and no test.
- Full coverage takes 15–25 minutes on this site.
- Signed-in coverage (step 3) and written-up unsafe cases (step 4) are not started.


## Phase 7c — Patterns from the QA team's sheet, Excel in and out

The QA team's official sheet (743 scenarios, 16 screens of the Mage application, 54 mandatory) was read once to
learn *which kinds of checks* the team values. It is used as an answer key, never as input: copying its
scenarios into generation would make any score against it meaningless.

| Built | How it is grounded | Proof |
|---|---|---|
| Sort-order checks (`expect_order`) | Only a reversal exploration observed after that exact action | Fixture: passes on the working shop, fails when sorting does nothing, nothing else blamed |
| Special characters alone in each text field | A case exists only if the page showed a message | Fixture: message observed, case passes |
| Collapse / expand (second click) | Recorded only if the second click removed what the first showed; the validator accepts the second click only where exploration made it | Fixture: observed, case passes |
| Sort dropdowns inside a `<form method=get>` | Full mode skipped them, expecting the form URL to cover them; a single-page app never submits that form, so sorting was never tried on practicesoftwaretesting.com. Now chosen in the page | Live: each sort now shows what it brings to page 1 ("Price (High - Low)" → "Drawer Tool Cabinet") |
| Export in the team's layout | — | Opens in openpyxl; columns and grouping checked |
| Compare with an official sheet | Word matching, one-to-one where possible, two feature words required | A run against its own export: 68/68, 0 extra. The team's sheet against the unrelated DemoShop run: 0 of 743 (3.5% before generic words were excluded, fixed with a regression test) |

**Not done**
- The team's largest groups need **Save** (≈110 validation and ≈215 create scenarios) or running jobs (≈80):
  read-only mode cannot verify them. That needs approved writes on a Mage staging environment and, when its
  API is on another host, an explicit extra write host (not built).
- The comparison is by wording. It can miss a case worded differently and can pair a scenario with a case that
  shares its words but tests something else: every match is labelled *likely* and needs a person to confirm.
- AutoTest has not been run against a Mage application; the score against the team's sheet is unknown.

## Phase 7d — Saved credentials and automatic sign-in (phase 1 of the credentials plan)

The team will run AutoTest on a server against Mage's application, which has no saved login session and asks
for many kinds of connection details (databases, repositories and others). The plan, agreed with the user:

| Phase | What | State |
|---|---|---|
| 1 | Encrypted credential store; automatic sign-in with a saved login | Done |
| 2 | Recognise any form that needs connection details; ask on the run page; reuse saved profiles | Done (asks after exploration, see below) |
| 3 | Test-environment write mode, chosen per run: create, edit, delete with checks; only AutoTest's own records | Done (existing-data opt-in not built) |
| 4 | Server hardening: internal network only, secrets masked in screenshots, page HTML and logs | Done (traces: none kept when a secret was typed) |

**Decisions in phase 1**
- Generic fields, not a fixed "database" form: the application asks for many kinds of connection.
- The same Fernet key and vault as login sessions; no second key to manage. A company secret manager
  (Vault, Azure Key Vault) would replace the key file on a server; not built.
- Field names that look sensitive are forced secret, so a mis-ticked checkbox cannot expose a password.
- Automatic sign-in produces an ordinary login session, so exploration and execution needed no change other
  than signing in again first. A failed re-sign-in stops the run (honest) rather than falling back to old
  cookies that would make every page look like the login page.
- Typing only on the login URL's origin: credentials are never handed to a page that redirected elsewhere.
- MFA is not bypassed: the sign-in stops and says so.

**Verified:** `tests/test_m19_credentials.py` (15 tests): encryption at rest (no value in the vault files or
the database), secret values never in API responses or the audit log, keep-unchanged updates, any-field
connections, sign-in, two-step sign-in, wrong password (the page's own message, no values in the error),
one-time code refusal on DemoShop, another-origin refusal, re-sign-in before runs, failure stops the run.
In the app: a DemoShop login was saved and **Sign in now** stopped at DemoShop's one-time code, as designed.

**Not verified:** sign-in on the Mage application (its login page has not been seen); login pages built
inside iframes or with custom (non-input) controls are not handled.

## Phase 7e — Forms that need connection details (phase 2 of the credentials plan)

**What it does.** After exploration, `app/connections.py` lists every form whose labels ask for connection
details (two or more connection fields, at least one technical: host, port, URL, database, key/token, client
id, repository). Each is matched to saved credentials by field name, then by kind. One full fit links by itself;
otherwise the run page asks: link a saved credential, or save new details pre-filled with the form's field names.

**Trade-off: asking after exploration, not pausing in the middle.** The plan said "pause the run and ask".
Read-only exploration never submits a form, so it could not use the details mid-way; a real pause would also
hold a worker and its lease for as long as a person takes to answer. The run already stops for people at
review, so the question is asked there. A mid-exploration pause becomes useful with phase 3, when exploration
may submit forms on a test system and record what the application answers.

**What is generated, and what is refused.** Only grounded checks: the saved values pass the form's browser
checks. The validator rejected "saved details enable 'Test connection'" (that button was only ever observed
disabled), and no "connection succeeds" case is generated (no success message was ever observed). Both are
correct refusals; they become possible once phase 3 observes them.

**Secrets.** Values reach only the test process, only for credentials linked to the run. Found while
building: a Playwright trace of a failing test records every typed value. Tests that type a saved value (or
any `secret()`, which also fixes the same gap for passwords supplied as environment variables) now keep no
trace; their screenshot still shows password fields masked. Values are also scrubbed from pytest output and
messages.

**Verified:** `tests/test_m20_connections.py` (14 tests): recognition of database, repository, API, mail
forms and refusal of login, sign-up and search forms; matching by name and kind; auto-link only when exactly
one credential fits; end to end on a fixture site (explore, auto-link, generate, execute: passed; no value in
any run file; no trace); a failing case keeps a screenshot and no trace; ask, link, refuse an incomplete
credential, unlink (cases removed), audit without values. In the app (run #20, DemoShop with the unlinked
`/admin/connections.html` fixture as an extra start path): the form was listed as needing details, details
were saved from the run page, TC-037 was added, approved, executed and passed, and the password was found in
no run file.

**Not verified / not built:** real Mage forms (not seen yet); forms whose fields are custom widgets rather
than inputs; select fields are not filled from credentials; using the details during exploration (phase 3).


## Phase 7f — Test-environment mode: add, edit, delete own records (phase 3 of the credentials plan)

**Decision (user):** the mode is chosen per run on the New run page, with a required confirmation that the
site is a test environment; not a server-wide host list.

**What it does.** `app/lifecycle.py` finds add forms (POST, a name-like field, a submit, no passwords or
connection fields) that sit next to a list with Edit/Delete controls. In its own browser context it adds
`autotest-xxxxxxxx`, finds the row that shows that name, renames it there, deletes it there, and checks the
list after each stage. What it saw is stored on the screen (`Screen.lifecycle`). Cases use one step type,
`lifecycle` (create / edit / delete), validated against that record: only observed stages, in order, always
ending with delete. Code generation renders each stage into plain Playwright with a `finally` cleanup.

**Own data only, enforced on requests.** `app/writeguard.py` is shared by exploration and copied verbatim into
each generated suite. A request that changes a record (PUT/PATCH/DELETE, an edit/delete path segment, a
`_method` override, a GraphQL delete/update mutation, or a body `id`) must name a record in the test's
ledger. The ledger holds ids from the row AutoTest is changing (which shows its marker) and ids the server
returned for AutoTest's own create, scoped by collection path so project 7 does not unlock user 7. A change
that names no id is blocked rather than guessed. Jobs/bulk actions, payment, checkout, logout and account
deletion are always blocked.

**Trade-offs.**
- Conservative by design: a real app whose rows carry no ids and whose create response returns none gets its
  edit/delete blocked and reported, not allowed. Creating a child under an existing parent
  (`POST /projects/7/tasks`) is allowed; changing it under an id-less URL is blocked.
- The browser-side row match (`text=marker` + the control, deepest container) and the request guard are two
  independent layers; either alone stops a change to existing data.
- The planned "existing data too" opt-in was not built: it adds risk and no test coverage beyond the own-record
  lifecycle.
- Modal confirmations are handled only inside `role=dialog`/`<dialog>`; a non-semantic modal means delete is
  not observed and no case is generated.

**Verified:** `tests/test_m21_test_env.py` (27 tests). Guard rules: creates allowed; deletes and edits of
existing records blocked (REST, form posts, method override, GraphQL, body ids, id-less changes); harvested
and server-returned ids allowed; collection scoping; jobs, payment, checkout, logout, other sites blocked.
End to end on the DemoShop records admin: exploration added, renamed and deleted its own record and left the
two seeded projects and the job counter untouched; both generated cases passed and cleaned up; the cases are
refused outside test-environment mode; tampered lifecycle cases are rejected; with renaming broken on the
server the edit case fails and its `finally` block still deletes the record; a direct click on Delete of a
seeded project and on "Run nightly cleanup" are both aborted in the browser; the API requires the
confirmation.

**Not verified:** any real company application. Single-page apps that keep record ids only in memory, inline
(non-form) editors, and non-semantic confirmation modals are expected to show up as "not observed" or
"blocked", not as passes; that has not been tried on a real site.


## Phase 7g — Server hardening (phase 4 of the credentials plan)

**Why.** AutoTest is going onto a company server. It has no sign-in (user decision), it holds encrypted
credentials, and in test-environment mode it changes data, so the network is its only access control.

**Internal network only** (`app/netaccess.py`)
- Every request's client address must fall inside `AUTOTEST_ALLOWED_CLIENTS` (default: this machine only).
  This is checked before the existing Host allowlist and cross-site Origin check.
- Only private, loopback and link-local ranges are accepted. A public range or `0.0.0.0/0` stops the server
  at start-up with the reason, so a configuration typo cannot open it to the internet. `100.64.0.0/10`
  (carrier-grade NAT, used by some VPNs) is treated as public; it can be added if needed.
- Behind a reverse proxy, `X-Forwarded-For` is believed only when the direct peer is listed in
  `AUTOTEST_TRUSTED_PROXIES`. The right-most hop that is not a trusted proxy is the client, so a forged first
  hop does not help. A malformed hop or an unknown peer is refused.
- The audit log now records the real client address (the forwarded one, when it comes through a trusted proxy).
- The API serves the built dashboard (`frontend/dist`) on its own port, so one check covers both. The Vite dev
  server proxies every request as `127.0.0.1`, so it is for one machine only and must not be exposed.

**Secrets masked in evidence** (`app/masking.py`, copied verbatim into each suite as `autotest_masking.py`)
- Screenshots (generated tests and exploration) paint over password fields, fields whose name, label,
  placeholder or autocomplete looks sensitive, fields holding a value the test typed with `secret()`, and the
  element whose text shows such a value. The page under test is not changed.
- A failed test's saved HTML is taken from a copy of the page with those fields emptied and those texts
  replaced; then typed secret values are replaced (raw, URL-encoded, JSON-escaped). This matters for
  React-style apps, which copy typed values into the `value` attribute.
- The test log, the results file, pytest output, messages and every text file in the run folder (including
  JUnit XML, which carries pytest's failure text) are scrubbed of every value read with `secret()` and every
  saved credential value.

**Trade-off: every saved value is hidden, not only passwords.** Saved connection details reach a test only
through `secret()`, so host, port, database and user name are painted over too. That is the safe default for a
company's internal addresses, but the screenshot then does not show the value that caused a failure; the
failure message names the field instead (run #22: "Port" failed its range check, value hidden).

**Trade-off: traces.** A Playwright trace records typed values in action parameters, DOM snapshots, network
bodies and screencast images. Text can be scrubbed, but images cannot, and encodings such as base64
(HTTP Basic auth headers) would be missed. So a test that typed a secret still keeps **no trace**, as before;
its masked screenshot and scrubbed HTML remain for diagnosis. Tests that typed no secret keep their trace.

**Verified:** `tests/test_m22_server.py` (28 tests): public and invalid ranges refused; internal ranges
accepted; `X-Forwarded-For` believed only from a trusted proxy and a forged hop ignored; the API refuses
outside addresses (reads and writes, even with a forged header); the server refuses to start with
`0.0.0.0/0`; the API serves the built dashboard. In a real browser the screenshot pixels over the typed secret,
the password, the token field and the echoed value are the mask colour while an ordinary field stays visible,
and the saved HTML holds none of the values. A generated test that types a secret into an ordinary field and
fails keeps a screenshot and HTML, no trace, and no file of the run contains the value. With masking switched
off these tests fail. In the app: the dashboard was served by the API on port 8000; run #22 linked saved
database details (port 99999) to the DemoShop connection form, the case failed on the Port check, its screenshot
shows all six fields painted over, and no file of the run contains the password, host or user name.

**Not built / not verified**
- Not deployed on the company server; TLS is left to the company's reverse proxy.
- No masking of secrets shown in canvas, images or closed shadow roots, or encoded other than raw,
  URL-encoded or JSON-escaped. Values shorter than 3 characters are not matched.
- Screenshots taken by exploration mask sensitive-looking fields only (exploration types no saved values).
- The key file can be replaced by `AUTOTEST_SESSION_KEY`; a company secret manager is not integrated.


## Phase 7h — Manual cases (step A of the listing and execution plan)

**Why.** The QA team's sheet has 743 scenarios; about 80 start jobs and many more save or delete data. AutoTest
must never do some of these, so it never listed them, and a comparison could not show that it had seen them.

**What it does** (`app/manual.py`). After generation, every control exploration saw and AutoTest will not use
becomes a case with `automation="manual"` and a reason:
- payment or checkout;
- closing or cancelling an account;
- logout;
- deleting existing data;
- changing an existing record (a form posting to `/…/7/update` or similar);
- starting a job (label or form path: run, start, sync, import, mask…);
- saving data that no automated case covers (in read-only mode: every save).

Its steps are the screen, the fields of the control's form, and the control. Its expected result says the
outcome was not observed. Repeated row controls (a Delete in every row) have no unique locator, so exploration
used to drop them entirely; they are now kept on the screen (`Screen.unlocated`), only for this listing, and are
never used by an automated test.

**Honesty rules, enforced in code**
- Never executed: the pipeline leaves manual cases out of script generation and execution (code generation also
  refuses them), and a run with only manual cases approved is refused with the reason.
- Never counted: no result, so no pass, fail, blocked or "not run". The report, run page, Excel export and sheet
  comparison show them separately; the comparison splits matches into automated and manual only.
- Not a hiding place: `automation` is not editable, and a manual case must end on a control AutoTest refuses or
  does not cover; an edit pointing it at an ordinary control is rejected.
- Not padding: one case per control, not per page or per row, and nothing an automated case already covers.

**Verified:** `tests/test_m23_manual.py` (18 tests): classification of every kind and of safe controls;
logout listed once across pages and Delete once across rows; covered controls not listed (by an automated
click or a test-environment case); a manual case pointed at a safe control or given typed data is rejected;
code generation refuses manual cases; the sheet comparison separates manual matches; end to end on the DemoShop
Projects page through the API: four manual cases (logout, Add project, the job, Delete), automation not editable,
a manual-only approval refused, execution produces results only for automated cases, report and export mark
manual cases, and the demo server's data and job counter are unchanged. Frontend: the badge, the reason, the run
button counting only automated cases. In the app, run #23 (read-only, Projects page): 18 cases, of which 4
manual; 14 executed, 14 passed; report shows "Manual (not automated) 4" and "Not run 0"; seeded projects and the
job counter unchanged.

**Not verified / limits**
- Classification is by label and form path. A job button named like an ordinary save ("Go") with no job word
  in its path is listed as a save, still manual, with a less exact reason.
- A control inside a modal opened by a click is listed only if exploration opened that modal.
- Not tried on the company application, so the number of manual cases it adds there is unknown.

## Phase 7i — Invalid saves (step B of the listing and execution plan)

**Why.** Most of the QA team's negative scenarios are about what a form refuses: duplicates, lengths, formats.
Only the browser's own checks (required, maxlength, type=email) were covered; anything the server validates
was not.

**What it does** (`app/lifecycle.py`, `_variants` / `_validation`). Only on an add form where deleting
AutoTest's own record was observed (so anything accidentally created can be removed), it tries up to 8 saves:
a second record with the same name; a name or field that is too long (only when it has no maxlength); special
characters only; an optional field left empty; a wrong e-mail/URL/phone value in a `type=text` field whose label
asks for one. It never blanks the name or makes it symbols only: such a record would not carry the
`autotest-` marker and could not be told from existing data. Each save is classified:
- `rejected`: no record added and a new message worded like validation appeared -> a test case
  (`lifecycle` step `reject:vN`) that saves the same data, expects that message, and checks the list (for a
  duplicate: the first record is still shown the same number of times). A message containing the record's name
  is stored as a template and checked with the name of the test's own run.
- `accepted`: the record is deleted at once (up to three deletes, for a duplicate). For a wrong format or a
  duplicate name, `manual.defects` lists a manual **possible defect** case (reason "possible_defect"): never
  executed, never counted, expected result "Not decided by AutoTest".
- `browser` (the browser's validation stopped it) and `unclear` (nothing added, no message): no case.

Also: the generated `clean_up` deletes repeatedly while its record is shown (an accepted duplicate leaves two),
and reports one result per name; duplicate detection now treats lifecycle stages as different intents (before,
every `reject:vN` case looked like the same case).

**Fixture.** The demo Projects form now validates on the server: duplicate names, a description over 500
characters, and a new optional "Contact e-mail" text field. `DEMO_LAX_VALIDATION=1` accepts duplicate names, as a
buggy application would.

**Verified:** `tests/test_m24_invalid_saves.py` (10 tests): which variants are tried (never on the name's
emptiness, never where the browser already checks); message templating and skipping echoed data; on the strict
server: the duplicate, the long description and the bad e-mail are refused with the server's messages, the
seeded projects and the job counter are unchanged, only refusals with a message become cases, tampered cases
(an accepted variant, an unknown one, extra stages) are rejected, the generated tests pass and clean up, and they
are blocked outside test-environment mode; on the lax server: the accepted duplicate becomes one manual
"possible defect" case (not run, not counted, code generation refuses it), both records are removed, and the
strict server's duplicate test fails there and still leaves nothing behind. `test_m21` (lifecycle) still passes.
Frontend: the step text of an invalid save. In the app, run #24 (test environment, rule-based, Projects page):
8 invalid saves tried; 5 refused with a message became cases (duplicate name, long description, bad, symbols-only
and long contact e-mail); 3 accepted (empty or symbols in optional fields) were removed and not reported; 20
cases, 2 manual; 18 executed, 18 passed; seeded projects and the job counter unchanged.

**Not verified / limits**
- A message is recognised by validation words (required, invalid, must, already, not a valid…) in a line of text
  that was not on the page before. A message shown only as a toast that disappears within about a second, only
  in an `aria-describedby` tooltip, or in other languages is missed (outcome `unclear`, no case).
- "Accepted" means the list showed one more record with the name. An application that saves the record but does
  not list it (e.g. pending approval) would look like `unclear`, and AutoTest cannot remove a record it cannot
  see; the run's warnings name each such save and its `autotest-…` name so a person can check.
- Formats are only guessed from labels in English (e-mail, URL/website/link, phone/mobile/tel).
- Up to 8 variants per form; each takes several page loads (about 25 s on the demo page).
- Not tried on the company application.

## Phase 7j — Create variants and details pages (step C of the listing and execution plan)

**Why.** About 215 of the QA team's scenarios create records with different data: optional fields, each value of
a dropdown, flags on and off, then checking the record. AutoTest only added a record with its required fields.

**What it does** (`app/lifecycle.py`, `_open_details`, `_create_variants`, `_creations`). On a form where adding
and deleting AutoTest's own record was observed:
- **Details page:** after the rename, it clicks the link in the record's own row whose text is the record's name
  (or View/Details/Open/Show), and keeps it only if the page shows the current name and not the old one.
- **Variants** (up to 8, each a new `autotest-…` record deleted straight after): every optional text field filled
  (format-aware values on fields whose label asks for an e-mail, URL or phone number; never password or sensitive
  fields); each option of each dropdown (up to 4; a required dropdown skips the option the ordinary add already
  uses); each checkbox ticked and not ticked.
- **What a variant checks** is only what was seen: a value it saved that its row (`row_shows`) or its page
  (`details_shows`) displayed, and for a checkbox the text that appears with one state and nowhere in the other
  record's row/page (`*_hides` for the reverse). Text a random `autotest-` name could contain (hex-only, "-") or
  shorter than 2 characters is never used, and the comparison ignores case, as `expect_text` does.
- A variant with nothing to check gets no case (it would repeat the add case); the validator rejects one.

**Generated tests:** `create:cN` fills the form with the variant's values (`.check()`/`.uncheck()`,
`select_option`), checks the record is listed, then `expect_in_row` / `expect_not_in_row` (new helpers that find
the row by AutoTest's own name and its Delete control); `details` opens the row link and checks the name (and,
after a variant, its page checks); every case still ends by deleting the record, with `clean_up` in `finally`.
Allowed stage sequences: `create (edit) (details) delete`, `create:cN (details) delete`, `reject:vN`.

**Fixture.** The demo Projects form gained an optional Status dropdown (Active/Paused/Archived) and a Billable
checkbox; the list shows them; each name links to `/admin/projects/<id>`. `DEMO_BROKEN_PROJECT_STATUS=1` stores
every project as Active.

**Verified:** `tests/test_m25_create_variants.py` (7 tests): which variants are built (no sensitive fields,
format-aware values, required dropdowns, the cap); contrast tokens (never "-" or hex); on the demo, every variant
listed and removed, the row/page checks as expected, seeds and job counter unchanged; one case per variant with a
check plus the details case; tampered sequences rejected (unknown variant, no delete, rename after a variant,
details before edit or never observed, a variant without checks); the generated tests pass and clean up; against
the broken-status server the Paused and Archived cases fail, Active passes, and nothing is left behind. The full
backend suite (302) passes. Frontend: the step text of a create variant and of the details page. In the app,
run #25 (test environment, rule-based, Projects page): 6 create variants observed and the details page found;
27 cases (7 new: details page, optional fields, three statuses, Billable ticked and not ticked), 2 manual; 25
executed, 25 passed; seeded projects and the job counter unchanged.

**Not verified / limits**
- Radio buttons, file uploads, date pickers built from custom widgets and multi-selects are not varied.
- Dropdowns are checked by the option's label; an application that shows a different text (a code, an icon) gets
  no check for that option, so no case.
- A record's page is found only through a link in its row; pages opened by clicking the row itself, or only
  through a menu, are not found.
- Combinations of variants (two optional values with a given status) are not tried.
- Not tried on the company application.

## Phase 7k — Performance (execution, discovery, API)

**Measured first** (demo site, test-environment mode, rule-based, start page plus the Projects admin; the same run
before and after: 15 screens, 72 cases, 68 executed):

| Stage | Before | After |
|---|---|---|
| Explore (including create/edit/delete discovery) | 93 s (discovery 76 s) | 77 s (discovery 61 s) |
| Execute 68 tests | 126 s | 75 s |
| Whole run | 219 s | 153 s |
| `GET /api/runs/{id}`, 750 cases, unchanged | 260 ms, 2.4 MB every 1.5 s | 2 ms, 304, empty body |
| Approve 750 cases | 240 ms (750 commits) | 32 ms (one transaction) |

Outcomes were compared case by case: identical (63 passed, 1 failed, 4 blocked), and the seeded projects and job
counter were unchanged after both runs. Tracing was measured too: about 0.04 s per test, so it stays on.

**What changed**
- **Parallel read-only tests** (`executor.plan_processes`, `_run_attempt`). Each attempt splits its read-only tests
  round-robin over up to `AUTOTEST_EXEC_WORKERS` pytest processes (default: CPU cores, at most 4; at least 4 tests
  per process, because a process and its browser take about a second to start). Each process has its own egress
  proxy and its own JUnit, results and egress files (`-wN`), so a refused connection is still attributed only to
  tests of that process. Tests that change data (`requires_writes` or lifecycle) run after all read-only tests, in
  one process (`-writes`), so no test ever sees another test's record half-made. All processes share one deadline;
  tests that never started are reported "Not run", never passed. Cancelling stops every process group. With one
  process, file names are as before. `environment.json` adds up the browser launches of all processes.
- **Early stop on a blocked write** (generated `settle`). The guard records every first-party write it refused;
  the next `settle` (or `goto`) ends the test as `AUTOTEST_BLOCKED[write_blocked]`. Such a test was already
  reported BLOCKED whatever it asserted; now it does not wait about 5 s for a value that cannot change. The stop
  happens once per test and never inside `clean_up`, so a test's own records are still removed.
- **Fewer page loads in discovery** (`lifecycle._remove_own`, `_delete_own(loaded=…)`). Deleting a record loaded
  the list four times; it now loads it once to find the row and once to prove the record is gone. The details step
  no longer reloads a list that is already shown. Page loads during discovery: 81 → 52; the same 6 create variants
  and 8 invalid saves were tried.
- **Conditional GET for the run page.** Migration 6 adds `runs.version`; every change to a run, its screens, cases,
  results or connection forms raises it in the same transaction. `GET /api/runs/{id}` sends a weak ETag of the
  version and the job state with `Cache-Control: no-cache`, and answers 304 when the browser already has it. The
  dashboard needed no change: the browser revalidates by itself.
- **Bulk status** writes all chosen cases in one transaction (`Store.upsert_test_cases`).

**Verified:** `tests/test_m26_performance.py` (12 tests): process planning (writes kept apart, every test once, no
process for a handful of tests); read-only tests really run in 3 processes and both write tests after the last of
them, one at a time; retries and failures reported per test across processes; the shared time limit marks unstarted
write tests "Not run"; cancel stops every process; browser launches added up; on the demo, a blocked "Add to cart"
ends BLOCKED in under 4 s with the guard's reason; a 12-case generated suite has the same outcomes with 1 and 3
processes; 304 for an unchanged run and a new copy after each kind of change; 300 of 750 cases approved in one
write. Full backend suite: 314 passed.

**Not verified / limits**
- Not measured on the company application. Its pages are probably slower than the demo's, so the time each test
  waits for the network to go quiet matters even more there; the gain from parallel processes should hold, but the
  numbers above are the demo's.
- Four parallel browsers share one saved sign-in. An application that allows one active session per user could
  sign the others out; set `AUTOTEST_EXEC_WORKERS=1` for such an application.
- Tests that change data still run one at a time (about 61 s of the 75 s here). Running them in parallel would be
  faster, but two tests creating records at once on a shared test server could push each other's record off the
  first page of a list or meet the server's own concurrency bugs, and a failure would then not say which.
- Each page load still waits for the network to be quiet for 0.5 s, and discovery still pauses 0.3 s after each
  settle. Both keep results reliable and were left as they are.
- The backend test suite takes about 17 minutes; it was not made faster.

## Phase 7l — Exploration speed

**Measured first** (DemoShop, rule-based; browser calls timed one by one, because cProfile cannot see time spent
waiting on the browser). Full coverage spent most of its time in fixed quiet windows, run one after the other:
each page load waited for the API requests to stop (0.6 s) and *then* for the page to stop changing (0.5 s); each
control probe did the same (0.4 s + 0.4 s) and sampled the visible text twice, 0.6 s apart, before and after the
action. Probes ran one at a time.

| Run (DemoShop) | Before | Overlapping waits | + probes side by side |
|---|---|---|---|
| Full coverage, 22 screens (18 pages, 4 states), 69 cases | 185 s | 150 s | 61 s |
| Create/edit/delete discovery, Projects page (6 create variants, 8 invalid saves) | 61 s (76 s before 7k) | 50 s | 50 s (not batched) |

Results were compared, not assumed: the full-coverage runs found the same screens with the **same ids,
fingerprints** (which include the texts that appeared or disappeared), the same 69 case titles and the same
warnings; discovery tried the same variants with the same outcomes (`test_m21`, `test_m24`, `test_m25`).

**What changed**
- **Overlapping waits** (`explorer.wait_quiet`, `NetTracker`). "API requests idle for N ms" and "page unchanged for
  M ms" are now checked at the same moment instead of one after the other, so a quiet page is recognised after the
  longer window, not after their sum. Neither condition is latched (a late response that renders something
  restarts the wait) and each keeps its own upper limit, so no wait can be longer than before. The page
  observer is per document and is restarted when a navigation replaces the document.
- **Discovery settle** (`lifecycle._settle`). Before: Playwright's `networkidle`, then a fixed 0.3 s. Now: no
  request for 0.5 s *and* no change at all to the page (text included) for 0.3 s, at the same moment. This is
  also stricter in one case: `networkidle` returned at once after a click that did not load a new document, so a
  fetch the click started was not waited for; the request tracker waits for it. Deleting a record no longer
  pauses 0.4 s after a browser confirm() was already answered; an in-page confirmation box is waited for only
  until it appears (at most 0.4 s, as before).
- **Probes side by side** (`explorer.run_probe_batch`, `next_probe_batch`, `merge_probe`; full coverage only).
  Up to `AUTOTEST_EXPLORE_WORKERS` probes (default: CPU cores, at most 4) are loaded at once, each in a fresh
  browser context of its own, with its own request tracker and its own list of writes the guard refused, so a
  probe that tries to write is never confused with its neighbour. Loading, settling, the 0.6 s text samples and
  the wait after the action overlap (`wait_quiet_many`); every page still has to meet every wait on its own. The
  results are then taken **in the original order**, so state ids, duplicate checks, the screen budget and links a
  menu revealed are decided exactly as one probe after another. All in one thread and one browser: no extra
  processes, the same egress proxy.
- Standard coverage still tries its few triggers one at a time on one page (unchanged), and discovery of
  create/edit/delete is not batched: its steps depend on each other and on the shared test server.

**Verified:** `tests/test_m26_performance.py` (2 new tests): a full-coverage exploration of DemoShop finds the same
screens, ids, fingerprints and appeared/disappeared texts with 1 and 4 probe contexts, and is faster with 4; on a
page with three harmless buttons and one neutral-looking button that POSTs, probed side by side, only the posting
button is marked as a write and the three others still produce their states. Full backend suite: 316 passed.

One earlier suite run stopped on `test_m14_jobs.py::test_worker_shutdown_cancels_unfinished_jobs_after_the_grace_period`
(the run's error was read before the stopped worker had written it). It passed 5 times out of 5 on its own and
in the full run above; it looks like a timing race in that test, not in exploration, but it was not fixed.

**Not verified / limits**
- Measured on DemoShop only. On a slower application the overlapping windows and the shared text pauses should
  save more per probe, but four probe pages load at once against the target, which a fragile test server may not
  like: `AUTOTEST_EXPLORE_WORKERS=1` restores one at a time.
- Page visits (as opposed to probes) are still one at a time, and each still waits for the network to be quiet.
- A batch is finished before its results are applied: when the screen budget runs out in the middle of a batch,
  the rest of that batch was loaded for nothing (at most `workers - 1` probes).
- The text pauses (0.6 s) and quiet windows themselves were not shortened: they decide which text is trusted.


## Phase 8a — What exploring did not cover

**Problem.** When the screen limit or the time limit was reached, pages still waiting in the queue got no tests
and the report did not mention them (only a time-limit warning existed). Links one level deeper than the depth
limit, controls past the per-page limits, further pages of a template, and links skipped for safety were counted
at best, never listed.

**What changed**
- `explore(..., gaps={})` fills a record of everything left out, by cause, each with an exact total and up to 50
  examples: pages found but never opened, search and filter results never opened, pages whose controls were not
  tried (and how many), links deeper than the depth limit, pages with more controls or elements than the limits,
  controls with no unique locator, embedded frames from another site, upload fields with no sample, further pages
  of a template, links not followed for safety, login and off-site redirects, and **why exploring stopped**
  (`screen_limit`, `time_limit`, `bot_challenge`, or none).
- Reaching the screen limit now adds a warning, like the time limit already did.
- The run summary keeps it as `coverage_gaps`; the HTML report has a **Not explored** section and a "Pages found,
  not explored" card; the Explorer tab shows it above the screens. Older runs say "not recorded".
- **Found while testing:** links and buttons whose names differ only by a number ("Page 1", "Page 2", "Step 3")
  were silently dropped. The locator that tolerates a changing counter ("Cart (2)") matched all of them, so none
  was unique. The exact name is now tried next. On the test site six pages that were never explored now are.

**Verified:** `tests/test_m27_coverage_gaps.py` (6 tests) against a synthetic site: a complete run still lists
the depth-limited link, the logout link, the template repeats, the element-capped page and the controls without a
locator; with a 3-screen limit every unopened page is listed and none of them was explored; a zero time limit
records `time_limit`; the report escapes the listed paths; numbered links get exact locators and their pages are
explored.

## Phase 8b — Code and process

- **Worker shutdown race (the flaky `test_m14` test was a real bug).** `Worker.stop()` looked at the running jobs
  before the worker loop had finished its current tick. A job claimed in that tick was registered only afterwards,
  so it was neither waited for nor cancelled, and kept running after "shutdown". `stop()` now waits for the loop
  first, then waits for and cancels the jobs. New test
  `test_shutdown_during_a_claim_still_cancels_the_claimed_job` forces the timing: it fails on the old code and
  passes on the new (checked by swapping the old file back in).
- **`explorer.py` split** (1,434 lines): element extraction → `extraction.py`, page-quiet waits → `pagewait.py`,
  URL keys / templates / global navigation → `sitemap.py`. Every old name is still importable from
  `app.explorer`. `explorer.py` is about 950 lines; most of it is still the one `explore()` function with its
  closures. Breaking that up further means turning shared state into a class. It was not done, because the
  identical-signature tests are the only guard and the gain is readability.
- `test_read_only_tests_run_in_parallel_and_writes_after_them` compared total wall time (pytest start-up included)
  with a fixed budget and failed once on a busy machine. It now checks, on the tests' own clock, that the reads
  overlapped and spanned well under what one-after-another takes.
- **Not done:** the suite still takes about 15–20 minutes. Most of the time is real browser work (crawls and
  generated suites against DemoShop). Running it in parallel would need `pytest-xdist`, a new dependency, and the
  tests' shared servers and ports reviewed. Not done without your go-ahead.
- **Not done:** committing. The work since commit 7225ca9 is uncommitted until you ask.

## Phase 8c — Controls that were skipped

| Control | Before | Now |
|---|---|---|
| Web components (open shadow DOM) | invisible | found; their text is sampled too (Playwright's locators pierce open shadow roots) |
| ARIA radio / checkbox / switch built from `div`s | dropped (no label, no role locator) | `radio` / `checkbox` elements, located by role and name |
| Custom dropdown (`role=combobox`, `role=option`) | dropped | clickable; a combobox named only by `aria-label` is located by its visible text |
| `<iframe>` on the same origin | invisible | controls found with frame-scoped locators (`page.frame_locator(...)`), one level deep |
| `<iframe>` from another origin | invisible | listed under Not explored, never entered |
| File upload | skipped | full coverage tries one sample the `accept` list allows and, if it limits types, one it does not; visible reactions (file name shown, "only CSV") become tests |
| Date fields | type=date only; an invalid sample made Playwright throw | native date/datetime-local/month/week/time get valid values only (the browser refuses others); a text field that states its format (`dd/mm/yyyy`, `MM-DD-YYYY`, `DD-MMM-YYYY`) gets a valid and an impossible date in that format; an unstated format is not guessed |
| Drag to reorder | skipped | `draggable`, ARIA "sortable", react-beautiful-dnd / hello-pangea and Angular CDK items; one drag per list, kept only if the order visibly changed |
| Multi-select | treated as single select | `multiple` recorded; one option is chosen (unchanged) |

Sample files (`app/samples.py`): a CSV, a text file, JSON, a 1x1 PNG and an empty one-page PDF, all made by
AutoTest. They are written next to the generated suite (`samples/`), so a test uploads the same bytes exploring
used. Selecting a file is client-side; an upload request the page sends at once is a write, and the read-only
guard refuses it like any other (the control is then marked as writing). New step actions `upload` and `drag`
are validated like the others (file field and known sample; two draggable items of the same list).
Lifecycle (test-environment) forms now fill native date/time fields and text fields with a stated date format.
Calendar headings such as "March 2026" are treated as changing text, so a test never expects this month's name.

**Verified:** `tests/test_m28_controls.py` (18 tests) on one synthetic page with all of the above: each control is
found with a unique locator; each probe records the effect the page shows (shadow text, radio and switch, combobox
options, both uploads, valid and impossible dates, the reordered list); the foreign iframe is listed by its real
host (the egress guard had refused it, so the frame showed Chrome's error page); and **the generated suite of 14
cases passes** against the same page. Date formats and sample choice have unit tests.

**Not verified / limits**
- Tested on one synthetic page, not on a real component library (Angular Material, MUI, Ant Design). Those use the
  same ARIA roles, but that has not been checked.
- Effects **inside** an iframe are not observed (a page-level text check would not see them), so frame controls
  get no effect-based tests yet; only one level of frames; closed shadow roots cannot be seen at all.
- Uploads and drags are tried in full coverage only. Upload types without a sample (`.docx`, `.xlsx`, `.zip`) are
  listed, not tried. Create forms in test-environment mode do not attach files yet.
- One drag per list (first item onto the second); drags between lists (kanban) are not tried.
- A custom combobox is opened, but its revealed options are not themselves probed (states are one action deep).

## Phase 8d — Infrastructure checks

Before exploring, every run checks its target (`app/infra.py`), read-only and inside the egress policy:

| Check | How | A failure means |
|---|---|---|
| DNS | resolve the host; classify the addresses | no lookup: wrong name, or VPN / company DNS needed (said so). A private address is noted as "company network or VPN only" |
| Network policy | the egress guard's own decision | AutoTest itself refuses the address (e.g. a private range not in `AUTOTEST_ALLOWED_PRIVATE_NETS`); nothing is contacted |
| TCP | connect to the target port only | service down, or firewall / VPN |
| TLS | chain, host name, days to expiry; system store + certifi + `AUTOTEST_CA_BUNDLE` | expired or wrong-host certificate (fails). An unknown issuer is a **warning**: it may be a company CA the browser trusts and Python does not |
| HTTP | GET of the start URL | status and time; 5xx fails, 4xx or > 2 s warns |
| Health endpoints | GET `/health`, `/healthz`, `/actuator/health`, `/api/health`, `/status` | reported only when the answer is JSON or short text (a single-page app answers every path with its HTML shell); components such as `db` are shown **as the application reports them** |
| Backend APIs | the app's own fetch/XHR calls while exploring, recorded passively | per endpoint (database ids folded out): calls, statuses, median and max time, server errors, slow calls; requests AutoTest's guard aborted are not counted |

A failed DNS, policy, TCP or TLS check stops the run with that explanation instead of a browser error. Results are
in the summary (`infrastructure`), the report's **Infrastructure** section and the Explorer tab.

**Not checked, and said so in every result:** databases, queues and other internal services (AutoTest never
connects to them; only what the health endpoint says), and any port or host other than the target's (no port
scanning).

**Verified:** `tests/test_m29_infra.py` (11 tests, local servers): a healthy target whose actuator reports `db
DOWN` (503) fails the health check and lists the components; only GET is sent; an SPA shell is not taken for a
health endpoint; plain-text `ok` counts; a closed port fails TCP and skips the rest; an unresolvable name suggests
VPN/DNS; a private address outside the allowed ranges is refused by policy in under 2 s without connecting;
during exploring, a 500, a slow call, a 404 and an id in the path are recorded correctly. TLS was checked by hand
against public test hosts: a valid certificate (ok), an expired one and a wrong host name (failed), a self-signed
one (warning, HTTP still checked). That run also caught a bug before it shipped: this Python build has no system
CA store, so the first version would have failed every HTTPS target; certifi is now loaded too.

## Phase 8e — Multi-step workflows

Today every UI state is **one action** from a freshly loaded page, and tests replay that one action. Wizards (step
2 after step 1), a menu inside a modal, a dropdown's options, and "fill, then Next" flows are not reached. Options:

1. **States of states (read-only).** Probe the controls a state *revealed* (not the whole page again), replaying
   the chain from a fresh load each time, up to depth 3, full coverage only. Reaches nested menus, combobox options,
   tabs inside dialogs, and client-side wizard steps. Cost: more probes (bounded by "revealed controls only" and
   a per-chain cap); longer replays in tests, so more chances to flake; more cases to review.
2. **Fill-then-continue (read-only).** On multi-step forms whose "Next" is not a submit, fill required fields with
   the samples AutoTest already makes, click Next, observe the next step. Needs (1).
3. **Workflows that write** (create → approve → close) in test-environment mode, on AutoTest's own records only.
   Builds on the lifecycle code; depends most on each application's rules.

All three change the model: a state's entry becomes a list of (element, action, value) steps instead of one
trigger. That touches the explorer, case validation, code generation, stored screens (a migration) and the
Gemini prompt. **Recommended:** 1, then 2; 3 only after testing on the real internal application.

**Built: options 1 and 2** (approved). Option 3 is not built.

The list-of-steps model turned out not to be needed. A state already records its parent, and the parent can itself
be a state, so a chain is the walk up `parent_id` to the page; code generation already followed it. The one
addition is `Screen.fills` (field id → value), stored in the screen JSON, so no migration.

- **States of states** (`explorer.queue_deeper`, `replay`). When a probe produces a state with text that appeared,
  the controls it *newly shows* (not links, not the page's own controls) are queued as probes of that state. A
  probe of a state loads the page, repeats every action of the chain (with its fills), waits after each, and checks
  that the state's first appeared text is visible again. If any of that fails, the state's controls are not tried
  and the state is listed under "Not explored" with the reason. `MAX_CHAIN = 3` actions; a state at the limit that
  shows new controls is listed too.
- **Fill, then Next** (`samples.NEXT_TEXT`, `samples.field_value`, probe action `fill_click`). A button named
  Next / Continue / Proceed / Next step / Go to step N (not destructive, not a write) gets a second probe. Before
  the click, the visible fields of the same form (or, outside forms, the fields outside forms) are filled with
  harmless values: `AutoTest`, `autotest@example.test`, `5550100`, `https://example.test`, the number field's
  minimum, the first real option, a date in the field's stated format, required checkboxes ticked. Passwords,
  other sensitive fields, file fields and optional boxes are left alone. The result is recorded as a click state
  with `fills`. The step's own Next is queued with the next step, since it usually has the same name.
- **Validation** (`steps.state_after`, `filled`). A state that needs fills is reached only when the case filled
  those same fields with the same values (the state needing most fills wins). A run of fill/select/check steps
  followed by a click is checked against the screen where the filling began, as exploring did it.
- **Cases** (`heuristics.effect_cases`). A state whose parent is a state now gets a case if every link of the
  chain was reached by a control of its own parent. The title names the chain: "Clicking 'Show specs' shows
  'Specs: 16 GB RAM' (after clicking 'Products' then clicking 'Laptops')". A fill state's case fills the same
  fields, clicks Next and checks what the next step showed.

Test (`test_m31_multistep.py`, 21 tests): a synthetic page with a 4-level menu and a 3-step wizard. Exploring
reaches level 3 and lists level 4 as not explored; it reaches step 2 and step 3 with the expected fills and never
fills the password; Next without values gives the form's own message as a separate state; "Place order" on
step 3 is never clicked; the generated suite (chained menu cases and the full wizard case) passes against the page.

Limits: tested on a synthetic page only. Values are generic, so a step that rejects them (a real postcode, a
known customer number) stops at that step; the step that rejected them is still recorded as a state with its
message. Only Next buttons get fills; a step advanced by a tab or a link is reached only by option 1. A chain is
repeated from a fresh page in every test, so a test of step 3 is slower and has more ways to flake than a
one-action test.

## Phase 8f — Sign in again when the session expires

A login session made from a saved credential (7d) was signed in at the start of each exploration and execution
only. A site with a short server-side timeout could end it part-way, and AutoTest then only reported the login
redirects.

- **Exploring** (`explore(relogin=...)`, `pipeline._relogin`). A page that redirects to the login page triggers
  one new sign-in with the saved credential (the same headless sign-in as "Sign in now", run on its own thread
  because Playwright's sync API cannot nest). If it works, the browser context is rebuilt with the new state and
  the page is opened again; at most 3 times a run, once per page. If it fails, the page is listed under "Not
  explored" (login redirects) with the reason.
- **Executing** (`execute(refresh_session=...)`). The generated `goto` helper checks whether a page landed on the
  login page (`AUTOTEST_LOGIN_PATH`, default `/login`) and stops the test as `session_expired` (never passed).
  The executor then signs in again, rewrites the session file, and runs the expired tests once more; at most twice
  a run. Without a saved credential, they stay blocked as session expired.
- Passwords stay where 7d put them: typed by the sign-in code, never in scripts, logs, prompts or output
  (`test_m30_relogin.py` checks the password never appears in any output).

Test (`test_m30_relogin.py`, 6 tests): a site whose session expires after a few requests, signed in again during
exploring and during execution; a failed re-sign-in; no credential; the password never printed; the pipeline hook.

## Phase 8g — Certificate name exception for one internal server

The internal Mage Data application is reached over the VPN at an internal IP address (e.g. `https://10.0.0.5:8443`; the real address is kept out of the repository). Its certificate is
genuine (public CA, in date) but issued for `*.company.example`, so every browser refuses it at the IP address, and
AutoTest never clicks through certificate warnings. The real host name is the proper fix; until it is known:

- `AUTOTEST_TLS_NAME_EXCEPTIONS` lists servers exactly (`host:port`; wildcards, ranges and bare hosts are refused).
- For a listed server, `tlspin.verified_certificate` checks the chain and dates against the same trust store as the
  infrastructure check (system, certifi, `AUTOTEST_CA_BUNDLE`), skipping only the name. The browser is then launched
  with `--ignore-certificate-errors-spki-list=<sha256 of that certificate's public key>`. This is narrower than
  Playwright's `ignore_https_errors`, which would accept every bad certificate in the context: here only that key
  is accepted, so a different certificate at the same address (an interception) and every other site are still
  refused.
- Applied to all four browser launches: exploring, the manual login browser, automatic sign-in, and the generated
  suite (the executor passes the verified pin as `AUTOTEST_CERT_PIN`).
- The TLS infrastructure check reports the exception as a warning (`name_exception: true`) in every run. A listed
  server whose certificate does not verify even without its name fails the check, and gets no exception.
- Machine-specific settings live in `autotest/.env` (git-ignored); the test suite blanks them so tests stay
  independent of the machine.

Diagnosis on the way (for the record): this Mac's own web content filter (`webfilterproxyd`) diverted every non-Safari
connection through a local proxy that stalled on this server's TLS handshake. Setting Screen Time's web content to
Unrestricted and restarting removed it. Nothing in AutoTest works around such a filter.

Test (`test_m32_tls_exception.py`, 11 tests): a local HTTPS server with a test CA and certificates made in the test.
Unlisted: refused as before. Listed: loads, the check says so. Another key at the listed address: refused. Expired
certificate at a listed address: check fails, no exception. Exploring the listed server and running its generated
suite: all pass. Also checked by hand against the Mage server: its login page loads in AutoTest's browser, while
`wrong.host.badssl.com` is still refused.

## Phase 8h — Single-page app support for the internal Mage Data app (built)

First runs against the Mage app explored one screen. Causes found and fixed, each with tests (m33–m35):

* **Session storage in saved logins** (`app/browserstate.py`): the app keeps part of its sign-in in the tab's
  `sessionStorage`; saved sessions now carry it (encrypted with the cookies) and every page gets it back.
* **In-app routing** (`app/approute.py`): the server redirects direct loads of inner pages to a broken HTTP login
  address. AutoTest opens the entry page and lets the app's router show the page, waits until it stops changing,
  and reports the redirect as a finding. The generated tests open pages the same way (`AUTOTEST_APP_ENTRY`).
* **Reads sent as POST** (`AUTOTEST_READ_POSTS`): exact same-site paths the operator lists are let through in
  read-only exploring and tests; everything else stays blocked.
* **No silent losses:** control tries that fail are listed as a coverage gap; a slow login page is reported as slow.
* **Case review:** rejects typing into read-only fields, re-finding a chosen option as "proof", and expected text
  that only exists by joining separate elements (the last still misses one shape of it: a parent's text).
* **Checks that wait:** field values wait up to 5 s; a "rejects" check accepts the page's own invalid marking.

Result on the Mage app (run with Gemini + rules): 6 admin pages, 60 screens, 259 tests; 234 passed, 14 failures are
real accessibility findings (unlabelled dropdowns), 8 were bad or timing-sensitive tests (now mostly rejected).


## Phase 8i — Deeper Mage coverage: clickable non-buttons and create panels (built)

What run 35 left out on the Mage app, and what was added (tests: `test_m36_panels.py`, a local single-page app built
like Mage's admin pages, with its quirks):

* **Clickable non-buttons** (`extraction.py`): Mage's lists are `div.list-group-item`s and its row actions `<i>`
  icons, which have no button role. Full coverage now collects elements with a pointer cursor (outermost only, up to
  150 per page), names icons from their class (`fa-trash` → "Delete (icon)", destructive, never clicked) and reports
  icon-only controls without an accessible name. Repeated row controls use row-scoped locators (`tr:has(> td:text-is
  ("Administrator")) select`), tried on 3 rows; list items on `AUTOTEST_LIST_SAMPLE` (5); the rest are listed as
  "represented by the first rows". `AUTOTEST_MAX_CHAIN` makes the depth of full coverage configurable (1–8).
* **Create panels** (`panelflow.py`): Mage creates roles in a details panel on the same page, sends JSON, and deletes
  without a confirmation. The flow: refused saves (empty, special, too long) with every write blocked; create with
  every field filled (date pickers clicked); found again after a reload; selected (Mage selects its first record by
  itself and loads details twice: retried, then a quiet wait); saved values compared; renamed; deleted; duplicate
  name refused; leftovers swept. The write guard learns a record id only from a response that names the record
  `autotestx…` (`Ledger.learn_record`), so an update or delete can only reach AutoTest's own record. The generated
  tests do the same steps with lazy Playwright locators (the script validator forbids lambdas; it was not relaxed).
* Mage behaviour seen on the way (reported as findings, not worked around): "Showing 18 of 17" after a create, the
  panel switches to Administrator after a create, delete asks no confirmation, the list is not refreshed after a
  delete, typed values reach the model only on blur, a browser reload of an inner page breaks routing.

## Phase 8j — Operations: scheduled runs, backups, monitoring (built)

* **Scheduler** (`scheduler.py`, migration 7 `schedules`, `monitor_state`): a thread in the API process, 30 s tick.
  A due slot is claimed with a conditional UPDATE, so it fires once even with two processes; a slot missed while the
  server was down fires once. Kinds: re-run a reviewed run's approved cases (`Pipeline.rerun`, nothing generated or
  approved), or explore and generate (stops for review unless approve-by-schedule, which the run records). Signs in
  with a saved login first; a failed sign-in is the outcome, no run starts. The outcome compares with the previous
  run: newly failing and fixed tests.
* **Backups** (`backup.py`): SQLite online backup + `integrity_check`, rotation, the vault key included unless told
  otherwise (documented: as private as the data folder), optional run artifacts, restore command that first saves
  what it replaces and writes through SQLite's backup API (copying files under a WAL database corrupted it in a test).
* **Monitoring** (`monitor.py`, `/api/monitor`, Monitoring page): database/schema, disk, backup age and failures,
  scheduler heartbeat, stuck queue, schedule errors/regressions/overdue slots, TCP reachability of scheduled targets,
  recent runs. Alerts to an https webhook once per alert, only if configured.
* Tests: `test_m37_ops.py` (18): cadences, claiming, re-run outcome comparison, failed sign-in, review vs
  auto-approve, backup rotation/restore/damaged backup, daily backup once per slot, alert derivation, webhook
  once-only and https-only, the API.
* Trade-off: the scheduler runs inside the API process (no separate service to deploy). It does not run while the
  API is down, and a second API process would run its own scheduler (safe thanks to the claim, but duplicated work
  for follow-ups). A dedicated worker service is the next step if AutoTest is run by more than one team.

Result on the Mage app (run 36, full coverage, Gemini + rules, test-environment mode), compared with run 35:

| | Run 35 | Run 36 |
|---|---|---|
| Screens explored | 60 | 84 |
| Test cases (automated + manual) | 262 | 288 (282 + 6) |
| Executed / passed | 259 / 234 | 282 / 261 |
| Failed | 22 | 20 |

* 18 of the 20 failures are real accessibility findings: unlabelled dropdowns and icon-only Edit/Delete/Sort
  controls without an accessible name. Some Gemini cases add that check to a case whose title is about something
  else ("Password Lifespan field accepts numeric inputs"), so the title understates why it failed.
* 2 were AutoTest's: a state reached by choosing "Service User" was undone by Mage's late second load of the user's
  details. Generated tests now choose again until the page keeps the option (`choose`); both cases pass on Mage
  (run 37).
* 1 skipped, not passed: a Gemini case needs a test password that was not provided.
* The Roles panel was created, checked, renamed, deleted and refused as a duplicate; nothing was left behind. The
  Statements panel has no Delete, so only its refused saves are tested.

## Phase 8k — Audit of run 36: passes that proved nothing (built)

A case-by-case audit of the Mage run (all 288 cases, against the saved accessibility trees, screenshots and network
records) found that every outcome was recorded correctly, but 67 of the 261 passes would also pass if the feature
were broken, and 8 more proved only part of their title:

| Pattern | Passes | Cause |
|---|---|---|
| "navigates to S…" checked the address | 6 | single-page app: the address never changes |
| "sets 'Username' to 'ADMIN1'" | 23 | the users page was still loading when exploring recorded it; every action tried next "filled in" the user |
| typed or chose a value, then checked the field exists or has a label | ~25 | the check does not depend on the action (Gemini) |
| "screen opens" / "filters" with text that was already on the page | 9 | checked against the screen reached, not against the page before the action |
| "shows '10'", "'29'", "'Save'" | 4 | texts short enough to be found anywhere |

Seven real failures carried titles about something else ("Yes selected by default" failed on a missing label).

Changes:
* **Validator** (`steps.py`): a check is evidence only if it could fail when the action did nothing. Re-checking any
  control that was shown (in the same state) before the action, text that was on the page before it, or an address
  that is the same before and after, is not evidence, for every action (not only clicks). Opening a state counts as
  the action that opened it, so its checks are compared with the page before. Values that exploration recorded as
  changed after at least 80 % of the actions tried on a screen (and at least 3) are the screen still loading, not
  an effect. Loading messages and texts shorter than three characters (or bare numbers under four digits) are not
  evidence.
* **Titles** (`quality.claim_issues`): navigation, filtering, options, length limits and "by default" must be backed
  by a check that can show them; "sensitive"/"masked" cannot be checked and is rejected. Quoted labels are not
  claims.
* **Exploration**: after each action it waits until a loading indicator is gone, including an overlay that only
  says "Loading..." (generated tests' `settle` waits for the same); loading messages and too-short texts are not
  recorded as effects.
* **Rules and prompt**: effect cases drop background values and unusable texts; a state's "screen opens" case is
  only written when its heading is new; Gemini is told which controls keep the address (`opens=`) and that a check
  must be able to fail.
* Re-checking run 36's stored cases with the new rules: 59 of the 60 "proves nothing" passes are rejected (the
  one kept, "shows 'Save'", does show a Save button that was not there before). 61 other cases are rejected too:
  presence and label checks repeated on states where the same control was already shown (the page's own case keeps
  them), "by default" titles checked after an action, and cases that also checked "Loading...". The real
  accessibility findings remain, once per screen, on the page's own cases.
* Tests: `test_m38_evidence.py`.
* Limit: the evidence rule compares with what exploration recorded. A control that exploring did not see before the
  action (outside the element limit, or not yet rendered) still counts as new.

