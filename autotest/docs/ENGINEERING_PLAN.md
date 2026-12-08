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
| 4 | Server hardening: internal network only, secrets masked in screenshots and traces | Not built |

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
