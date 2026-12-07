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

