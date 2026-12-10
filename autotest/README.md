# AutoTest: AI-assisted website testing (prototype, stage 2)

Give it a URL and AutoTest runs this pipeline:

```
URL (+ optional saved login session)
  → safe Playwright exploration: pages, client-side routes, tabs, menus, modals
  → screen discovery with duplicate detection
  → AI test design (Gemini, structured steps grounded in discovered elements)
  → human review/edit/approve → deterministic Playwright (pytest) code
  → execution with controlled retries → screenshots, traces, logs
  → HTML/JSON report with screen coverage, flaky tests and traceability
```

This is a prototype, not a product. See [Limitations](#limitations).

## Architecture

The pipeline has one plain orchestrator and no AI agents. AI is used in exactly one place.

| Module (`backend/app/`) | Kind | Responsibility |
|---|---|---|
| `pipeline.py` | code | Runs the stages as a state machine in a background thread per run |
| `safety.py` | code | Target validation, read-only route guard, destructive/sensitive detection, **redaction** |
| `sessions.py` | code | Manual login in a visible browser, encrypted session vault, session reuse |
| `explorer.py` | code | Safe crawl of pages and UI states, verified-unique locators, fingerprint dedupe, loop limits |
| `ai.py` + `generator.py` | **AI** | Gemini names screens and proposes structured test steps that reference discovered element IDs. Transient errors are retried; anything else falls back to `heuristics.py` for that screen |
| `steps.py` | code | Rejects ungrounded or unsafe steps and unsupported assumptions, and removes duplicates |
| `codegen.py` | code | Renders pytest + Playwright Python from validated steps, then checks it against an AST allowlist |
| `executor.py` | code | Runs pytest in a subprocess, retries transient failures only, keeps per-attempt evidence |
| `reporter.py` | code | Metrics (including flaky and stable pass rate), coverage, failure reasons, HTML report |
| `main.py` | code | FastAPI REST API; run files under `/files/runs/<id>/` |
| `benchmark.py` | code | End-to-end benchmark against DemoShop's ground truth |

**Traceability:**
- screen `S09` (a UI state: `S08` plus a click on "Billing")
- element `S09-E05`
- test case `TC-031`
- script function `test_TC_031`
- result, attempt history and evidence in `tests/artifacts/attempt-N/TC-031.{png,json,zip}`

### Stage 3: verification instead of pass counts

**Execution modes** (chosen per run in the dashboard):
- **Read-only** (default). Exploration and tests may only read. A case that needs a state-changing request (e.g. Add to cart) is not run and is reported **blocked**. If the runtime guard blocks a first-party write during any test, that test is also reported blocked, whatever pytest said.
- **Approved writes**, for a test environment you control. You list same-origin path patterns (e.g. `/cart/*`). Only those writes are allowed. `/*` and checkout, payment, order, delete and logout paths are refused when the run is created.
- **Always blocked**, in every mode: payment hosts, checkouts, payments, order cancel/delete, account delete, delete/destroy URLs, logout. Bot challenges (e.g. Cloudflare "verify you are human") stop exploration and mark tests blocked. They are never bypassed.

**No false passes.** The validator rejects cases that cannot fail for the right reason:
- a write with no state check (a count change, a changed or hidden element, a new page or persisted data); `expect_visible` of something that was already there does not count;
- checks that would also pass if the action did nothing: re-checking the control used, any control or text that was already shown before the action (a single-page app keeps most of the page), or the address of a single-page app, which does not change;
- a value the page was still loading when exploring recorded it (seen after nearly every action tried there), credited to whichever action came next;
- loading messages ("Loading...") and texts too short to identify anything ("10" is found inside "2010");
- titles that claim what no check shows: navigation without an address check, filtering without a list check, options, length limits, "by default" after an action, "sensitive"/"masked";
- assertions on a page that was never observed (after a POST submit, only header/footer elements can be checked);
- a GET search with a term that the explored results page did not use. This was TC-026 on sauce-demo: the header search is limited to products, so searching a blog title returns nothing;
- clicks on disabled controls ("Sold out" is checked with `expect_disabled`);
- `expect_invalid` without an observed constraint (required, type, minlength, pattern, number min/max); letters typed into number fields.

**Cart and state verification.**
- New steps: `expect_number` (+N/-N from the case's own baseline, `=N` only for the observed initial value), `expect_changed`, `expect_hidden`, `expect_enabled`, `expect_disabled`, `expect_value` and `reload`.
- In approved mode, exploration performs at most 2 in-scope writes. It records the resulting states (e.g. a cart with items) as setup screens, and generated tests replay that setup. 2 screen slots are kept for these states.

**Duplicates by intent.** Cases are compared by their element identities (kind, label, link or form target), the data entered and the checks made, not by title or screen. Header and footer navigation is tested once. Removed duplicates are listed in the report.

**Discovery.**
- Canonical-link and same-template de-duplication.
- Search forms are expanded into a results page and a no-results page.
- Links to state-changing URLs are never followed.
- Global navigation is detected on at least 60% of pages.

**Logs are classified** as application, third_party, browser, blocked (AutoTest's own aborted requests, e.g. `net::ERR_FAILED` / `Failed to fetch` after a blocked write), network or framework. Failures get a kind: http_error, assertion, locator, timeout, network, blocked, bot_challenge, missing_credential or test_design.

**Report.** It includes:
- totals, and passed, failed, blocked and skipped counts;
- two pass rates: over verified cases, and over everything executed (blocked cases count against it);
- mandatory (P) results, flaky tests, and stability across executions;
- functional coverage (Search, Cart, Login, …), the scenario-type distribution and positive/negative counts;
- duplicates, unverified actions, duration, failure kinds and log totals;
- `scripts/index.json`, which maps each case to its script line.

**Engineering.**
- Runs are processed as persistent jobs in the database. `AUTOTEST_MAX_CONCURRENT_RUNS` (default 2) limits
  running jobs across all workers, and `AUTOTEST_MAX_QUEUED_JOBS` (default 20) limits waiting ones. A run can
  be cancelled while queued or running.
- The API starts an embedded worker. To run workers as separate processes, set `AUTOTEST_EMBEDDED_WORKER=0`
  and start `python -m app.worker`. Workers share the SQLite database, so they must run on the same host.
- API input limits; the frontend shows backend errors.
- Frontend tests use Vitest.

### Stage 2 features

**1. Authenticated exploration (Login sessions page)**
1. AutoTest opens a **visible Chromium window on the backend machine**.
2. You sign in yourself, including OTP, MFA or SSO, then click **Save session** in the dashboard.
3. Only Playwright's storage state (cookies and local storage) is kept. AutoTest never sees or stores your password.
4. The state is encrypted with Fernet. The key comes from `AUTOTEST_SESSION_KEY`, or a generated `data/sessions/.key` file. Files are created with permissions 0600 in a 0700 directory.
5. A session is bound to one origin and reused for exploration and test execution. During execution it is written to a 0600 temp file outside the served directory, which is deleted afterwards.
6. Cookies and tokens never reach Gemini, the API, logs or reports. Accessibility snapshots sent to Gemini have input values removed, and console logs are passed through `redact()`.
7. Pages that redirect to the login page are reported as "session missing or expired" instead of being explored as the login screen.

**1b. Saved credentials and automatic sign-in (Logins & credentials page)**
- A **credential** is a named set of fields: a login (username + password for one site), or any connection
  the application asks for (database, repository, SMTP, API, tenant ...) with whatever fields that form needs.
- Values are encrypted with the same Fernet key as sessions (0600 files); SQLite holds names and field names
  only. Fields whose name looks sensitive (password, key, token, secret, auth ...) are always secret: their
  values are never returned by the API, sent to Gemini, logged, audited or written into generated scripts.
  Non-secret values (username, host, port) are shown so you can see what a credential points at.
- **Sign in now** types a login credential into the login page in a *headless* browser and saves the result
  as a login session marked "Signs in automatically". Such a session is signed in again at the start of every
  exploration and every execution. If the site still ends the session part-way (a short server-side timeout),
  AutoTest types the saved credential again, checks the sign-in worked, and carries on: while exploring, the page
  that redirected to the login page is opened again (at most 3 times a run); while executing, a test that landed
  on the login page is reported `session_expired` and run once more after signing in (at most twice a run). If
  signing in fails (password changed), the run stops, or the page is listed under "Not explored", with that
  reason; nothing is explored or passed signed out. Set `AUTOTEST_LOGIN_PATH` when the login page is not
  `/login`.
- Handles a username-first, password-next login. It types only on the login URL's own origin: a page that
  hands over to another host (single sign-on) gets nothing typed. It stops at one-time codes: AutoTest does not
  get past MFA by itself; use a manual login session for such accounts.

**1c. Forms that need connection details (run page)**
- After exploring, AutoTest lists every form that asks for connection details, whatever the system: database,
  repository, mail server, API, identity provider... It recognises them by field labels (host, port, URL,
  database, key or token, client id, tenant, repository, ...); a plain login or a sign-up form is not one.
- Each form is matched to a saved credential by field names. When exactly one saved credential fits, it is
  linked by itself ("Matched by name"); otherwise the run page says **AutoTest needs details** and offers
  **Link** (a saved credential) or **Save details for this form** (a new credential already filled with the
  form's field names). This is where AutoTest asks: after exploration, not in the middle of it, because
  read-only exploration never submits a form and could not use the details earlier.
- Linked values reach only the test process, as environment variables, for the credentials linked to that
  run. Generated scripts and test cases hold names, not values; values are scrubbed from the pytest output
  and messages; a test that typed a saved value keeps no Playwright trace (a trace records typed text).
- Cases are only what can be grounded without submitting: the saved values pass the form's browser checks
  (type, pattern, range). Whether the connection works, or whether a disabled "Test connection" becomes
  usable, is not guessed: exploration never saw it happen. That needs approved write mode (phase 3).

**1d. Test-environment mode: add, edit and delete AutoTest's own records (New run page)**
- Chosen per run under **Execution mode**, with a required tick: "This site is a test environment".
  Use staging with test data and test connection details, never production.
- During exploration, for each add form that sits next to a list with Edit/Delete buttons, AutoTest adds a
  record named `autotest-xxxxxxxx`, checks it appears, renames it (`autotest-edited-…`) in its own row,
  deletes it in its own row, and checks it is gone. Up to three forms per run.
- Only stages that were seen to work become cases ("adds and removes", "can be renamed"), and every case
  ends by deleting its record. A case that fails part-way removes its record in a `finally` block, and the
  result names any record it could not remove.
- **What is protected, in code** (`app/writeguard.py`, used by exploration and copied into every generated
  suite): every request is checked. Changing or deleting a record is allowed only when the request names a
  record AutoTest created in that test (ids from its own row, or returned by the server for its own create,
  kept per collection path). A request that changes a record AutoTest cannot attribute is blocked, never
  guessed. Jobs and bulk actions (run, start, execute, restore, import, migrate, purge, masking...), payment,
  checkout, logout and deleting the signed-in account are always blocked. A blocked request makes the test
  **blocked**, not passed.
- Not used: forms that ask for passwords or connection details, forms with no list of records beside them
  (a contact form would send a message that cannot be taken back), required radio buttons or file uploads.
- Not built: deleting or changing existing data (an opt-in was planned and deliberately left out), starting
  jobs, and learning record ids that appear nowhere in the page or the create response (such deletes are
  reported as blocked). Other approved cases (e.g. sign-in negatives) also run in this mode and are not
  cleaned up: they do not create records with AutoTest's marker.

**1d+. Test-environment mode: invalid saves**
- On a form where deleting its own record was seen to work, AutoTest also tries up to eight invalid saves: a
  second record with the same name, a field that is too long, special characters only, an optional field left
  empty, and a wrong format in a plain text field whose label asks for an e-mail address, URL or phone number.
  It never blanks the name or fills it with symbols only: a record saved that way would not carry AutoTest's
  marker, and AutoTest could not tell it from existing data.
- **Refused with a message** -> a test case: save with that data, expect the message, expect no new record (for
  a duplicate: the first record is still shown once). The message is the one the application showed; when it
  contains the record's name, the test uses the name of its own run.
- **Accepted** -> the record is deleted at once (both records for a duplicate). For a wrong format or a
  duplicate name this is listed as a manual **possible defect** case for a person to judge; it is never a pass
  or a fail. An accepted empty optional field, symbols or long text is not reported: that may be correct.
- **Stopped by the browser** (required, maxlength, type=email) or **no message seen** -> no case.
- Generated tests remove whatever they created in `finally`, including a second record with the same name.

**1d++. Test-environment mode: other ways of adding a record, and its details page**
- After the add/edit/delete flow works on a form, AutoTest also adds records (each with its own `autotest-…`
  name, deleted straight after) with: every optional field filled (an e-mail, URL or phone value where the
  label asks for one), each option of each dropdown (up to 4), and each checkbox ticked and not ticked. Up to 8.
- For each it notes what the record's row in the list shows, and, if a link in the row (its name, or
  View/Details) opens the record's own page, what that page shows. A checkbox is checked by the text that
  differs between the ticked and unticked records (e.g. "Billable" in the row, "Yes"/"No" on the page).
- A variant becomes a test case only if something it saved was seen: a variant whose row and page look the same
  as an ordinary add is not listed (it would repeat the add case).
- One more case opens the record's page from its row after renaming it, and checks the new name is shown there
  and the old one is not.

**1e. Manual cases: what AutoTest saw but will not do**
- Some controls exploration finds are never used by AutoTest: jobs (run, start, sync, import, masking…), deleting
  or changing existing records, payment and checkout, closing an account, logout, and saves that no automated
  case covers (in read-only mode: every save). Each one becomes a case marked **manual · not automated**, with
  the reason, the steps (open the screen, the fields to fill, the control to click) and what was seen.
- A manual case is never turned into a script, never executed and never gets a result: it cannot pass, fail or
  change a pass rate. The report, the run page and the Excel export (column **Automation**) show it separately.
  **Compare with official sheet** reports how many matches are automated and how many are manual only.
- A control is listed once: the same logout link on every page is one case, the Delete button in every row of a
  list is one case, and a control an automated case already clicks (or a test-environment case already
  exercises on AutoTest's own record) is not listed again.
- A manual case cannot hide an automated one: `automation` is set at generation and is not editable, and a
  manual case must still end on a control AutoTest refuses or does not cover.
- Its expected result says the outcome was not observed. AutoTest does not guess what a job or a payment does.

**2. Advanced screen discovery**

What it finds:
- Each page's safe **triggers** are clicked from a fresh load: buttons that are not form submits, tabs, menu buttons, and `href="#"` links.
- A click that changes the URL (including `#/route` hash routes) queues a new page.
- A click that opens a modal or reveals new elements creates a **UI state** screen, recorded as parent + trigger. Generated tests replay that click.

What it never clicks:
- Form submit buttons.
- Anything whose text looks destructive, payment-related or logout-related.

Containment:
- Browser `confirm()` and `alert()` dialogs are dismissed, and popups are closed.
- Requests are read-only.

Duplicates and loops:
- Duplicates are merged by URL pattern (`/products/1` = `/products/2`, `#/reports/2` = `#/reports/3`) and by **element fingerprint**, so the same content under another URL or an unchanged state is not repeated.
- Loops are bounded by the max screens setting, 10 triggers per page, one level of UI state (three in full coverage), depth 3 and a 240-second time budget.

**2b. Full coverage mode (New run → Coverage → Full coverage)**

Standard mode explores pages, menus and dialogs. Full coverage also tries every safe control and turns each
change it actually observes into a test:
- **Pages first.** Every reachable page is opened before any control is tried; links revealed by menus are queued as pages.
- **Then every safe control on every page:** buttons, checkboxes, radios, href-less clickable anchors (pagination,
  tabs), each option of each `<select>` (up to 8), Home/End on sliders, and each text field left empty and filled
  with an invalid sample (`not-an-email`, `abc` for phone, `-1` for numbers, one character over `maxlength`), then blurred.
- **What changed is measured, not guessed:** visible text that appeared or disappeared, and field values the page
  changed itself (steppers). Text that changes on its own (clocks, live feeds) is filtered out by taking two
  snapshots 0.6 s apart. A control that produces no observable change gets no test.
- **Site-wide controls** (a chat button on every page) are tried once.
- **Writes stay blocked.** A control that fires a non-GET request (Add to cart, favourites) is refused by the
  network guard, marked as a write, and gets no effect test. Submit, payment, delete and logout controls are never
  clicked, exactly as in standard mode.
- Each generated case replays the action from a fresh page load and asserts the observed effect
  (`expect_text` / `expect_no_text` / `expect_value`). Category: `empty_input`, `invalid_input`, `functional`
  (filters and sorting) or `state_transition`.
- Budget: `AUTOTEST_MAX_SCREENS_FULL` (default 150) and `AUTOTEST_EXPLORE_TIME_FULL_S` (default 1200 s).
- Pages are read once their data has arrived: full mode waits for in-flight fetch/XHR requests and for
  loading placeholders (skeletons, spinners) to go, and the generated tests use the same wait.
- Each page and each probe gets a fresh browser context (same login session), so a panel one probe opened
  and the site remembered in local storage does not leak into the next page.

- **Sorting:** a sort only reorders items, so exploration records the order instead ("Bolt Cutters is now
  shown before Hand Saw"), and the test checks that order (`expect_order`). It fails when sorting does nothing.
- **QA-team form patterns** (taken from the team's own test sheet, as kinds of checks, not as cases): each
  text field is also tried with special characters alone, and a control whose first click shows something is
  clicked again; if that hides it, a collapse / expand test is generated.

**Stable against data changes**
- Locators never use attribute values that embed a database id (`data-test="category-01M98C…"`, UUIDs, long
  numeric ids); the label or role is used instead. Ids change when a site's data is reseeded or between
  environments. Seen on practicesoftwaretesting.com, whose ids changed twice in one afternoon.
- A page whose URL holds an id (`/product/01M98C…`) is reached in tests through its link from a page without
  an id, and URL checks match that segment as `*`.

**Read-only means safe HTTP methods.** GET, HEAD, OPTIONS and QUERY (a GET with a body, defined as safe by
the IETF; some shops load product lists with it) are allowed in read-only mode. POST, PUT, PATCH and DELETE
stay blocked. Requests to Cloudflare's `/cdn-cgi/` edge endpoints are blocked and treated as telemetry, not as
an application write; an actual "verify you are human" page still stops the test.

**3. Test generation accuracy**

The prompt now carries UI-state context and an explicit ban on business-rule assumptions. The validator also rejects cases whose:
- `expect_text` uses text never seen during exploration;
- `expect_url` checks navigation that was never observed;
- `expect_invalid` relies on a constraint the field does not have;
- title duplicates another case on the same screen.

Every step must reference a discovered element on the screen the test is on. The prompt spells out element-id vs screen-id formats. If Gemini still clicks a screen id (e.g. `S13`) and exactly one safe element on the current screen navigates there, that step is mapped to the element and logged as "Repaired"; otherwise the case is rejected. Priority is restricted to `P` (mandatory) or blank (optional) by the schema.

**4. Execution reliability**

Retries:
- Only **transient** failures are retried: timeouts, `net::ERR`, browser crashes and HTTP 5xx. The default is 1 retry (`AUTOTEST_RETRIES`).
- Assertion failures such as a 404 or a wrong validity state are never retried.

Results and evidence:
- A test that fails and then passes is counted as passed and listed as **flaky**. The report also shows a *stable pass rate* that excludes flaky tests.
- Every attempt keeps its own screenshot and log.
- Failed attempts also keep a Playwright trace (`AUTOTEST_TRACE=failure|always|off`), which you can open with `npx playwright show-trace`.
- Failed attempts also keep the page DOM. `environment.json` (and the report header) records the Chromium version and settings used.
- Each test has its own limit (`AUTOTEST_TEST_TIMEOUT_S`, default 90). A crashed or stuck browser is relaunched for the next test. When the whole suite reaches `AUTOTEST_EXEC_TIMEOUT_S`, the tests that finished keep their results and the rest are reported "Not run", never passed.
- Full-coverage exploration tries controls side by side: `AUTOTEST_EXPLORE_WORKERS` browser contexts at once (default: the number of CPU cores, at most 4; `1` tries one at a time). Each probe still has a fresh context of its own and its results are taken in the same order as one at a time, so the screens found are the same.
- **Not explored** (report section, Explorer tab): what exploring left out and why. That covers pages found but never opened because the screen or time limit was reached, links deeper than the depth limit, controls past the per-page limits, controls with no unique locator, iframes from other sites, upload types without a sample, template repeats and links skipped for safety, each with an exact count and examples. Nothing listed there has tests.
- **More controls:** web components (open shadow DOM), ARIA radios, checkboxes, switches and custom dropdowns, controls inside same-origin iframes, file uploads (AutoTest's own sample files; a wrong type too when the field limits types), date fields in the format they state (`dd/mm/yyyy` …) and drag-to-reorder lists. Uploads and drags are tried in full coverage only.
- **Multi-step workflows** (full coverage): controls that an opened menu or dialog newly shows are tried in turn,
  up to 3 actions from the page (menu → submenu → item). A step of a multi-step form is filled with harmless
  values (`AutoTest`, `autotest@example.test`, the first real option, a date in the field's stated format, required
  boxes ticked; never passwords or files) and its **Next / Continue** pressed, so step 2 and step 3 are explored
  and tested. Tests repeat the same chain from a fresh page. A step whose button posts, or that sounds like an
  order or payment, is never pressed. Deeper levels and chains that could not be repeated are listed under
  **Not explored**.
- **Infrastructure checks** before exploring (read-only): DNS (with a VPN hint for internal or unresolvable names), the egress policy, the target port, the TLS certificate (system store, certifi, `AUTOTEST_CA_BUNDLE` for a company CA), the start page and well-known health endpoints (database status *as the application reports it*). While exploring, the application's own API calls are recorded with their status and time. A DNS, policy, TCP or TLS failure stops the run with that reason.
- Read-only tests run in parallel: `AUTOTEST_EXEC_WORKERS` processes (default: the number of CPU cores, at most 4; `1` runs everything one at a time). Each process has its own browser and its own egress guard. Tests that change data (approved writes, test-environment records) run afterwards, one at a time, never beside another test. All processes of an attempt share the `AUTOTEST_EXEC_TIMEOUT_S` limit.
- A test during which the safety guard blocked a first-party write stops at its next page wait, as BLOCKED. It would end BLOCKED anyway; before, it first waited out its remaining timeouts (about 5 s).
- The run page asks for the run every 1.5 s while it is active. An unchanged run answers `304 Not Modified` (each run has a version that every change raises) instead of being rebuilt.
- Exploration and execution share `AUTOTEST_VIEWPORT` (default `1280x800`), `AUTOTEST_LOCALE` (`en-US`) and `AUTOTEST_TIMEZONE` (`UTC`). Only Chromium is supported: `AUTOTEST_BROWSER` refuses other values.

**5. Benchmarking**

`benchmark.py` runs the whole pipeline against DemoShop with a scripted login (fixture credentials) and scores the run against `demo_site/ground_truth.json`. Results go to `autotest/benchmark/`. See [Benchmark results](#benchmark-results).

## Run it

Prerequisites: Python 3.12, Node 20+, and Chromium for Playwright.

```bash
cd autotest/backend
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
```

Put `GEMINI_API_KEY` (and optionally `GEMINI_MODEL`) in the repo-root `.env` or `autotest/.env`. Without a key, choose **Rule-based** mode. Optional settings:
- `AUTOTEST_SESSION_KEY`: a Fernet key for the session vault.
- `GEMINI_PRICE_INPUT_PER_M` and `GEMINI_PRICE_OUTPUT_PER_M`: USD per 1M tokens, for cost estimates. No prices are assumed.

Run each of these in its own terminal:

```bash
autotest/backend/.venv/bin/python autotest/backend/demo_server.py 8100
```

```bash
cd autotest/backend && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

The API has no authentication (by decision). It answers only the client addresses in `AUTOTEST_ALLOWED_CLIENTS` (default: this machine only).

### On a company server

1. Build the dashboard once: `cd autotest/frontend && npm install && npm run build`. The API then serves it from `frontend/dist` on its own port, so you don't need the Vite dev server (it is for one machine only).
2. Set these in `autotest/.env`, with your own ranges and name:
   - `AUTOTEST_ALLOWED_CLIENTS=10.20.0.0/16`: the internal network that may use AutoTest. Only private, loopback and link-local ranges are accepted; a public range or `0.0.0.0/0` stops the server at start-up.
   - `AUTOTEST_ALLOWED_HOSTS=autotest.internal`: the name people type in the browser.
   - `AUTOTEST_TRUSTED_PROXIES=10.0.0.2`: only if a reverse proxy sits in front. Its `X-Forwarded-For` header is believed; nobody else's is.
   - `AUTOTEST_SESSION_KEY`: a Fernet key, kept outside the data folder.
3. Start the API on the server's address: `.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000`. Put TLS in front with the company's reverse proxy.

Secrets stay out of the evidence:
- Screenshots paint over password fields, fields named like tokens, keys or secrets, and every value a test typed from a saved credential.
- A failed test's saved HTML and log have those values removed.
- A test that typed a secret keeps no Playwright trace.

Network safety settings (Phase 7):
- `AUTOTEST_ALLOWED_HOSTS` (default `localhost,127.0.0.1,::1`): host names the API answers to. Requests with any other `Host` are refused, which blocks DNS-rebinding pages. Add the name you serve AutoTest under.
- `AUTOTEST_ALLOWED_ORIGINS`: extra browser origins allowed to make changes besides the Vite UI (`http://localhost:5173`). Cross-site `POST`/`PATCH`/`DELETE` requests from other origins are refused.
- `AUTOTEST_ALLOWED_PRIVATE_NETS` (default none): private ranges such as `10.20.0.0/16` that targets and their pages may reach. Link-local and cloud metadata addresses (`169.254.169.254`, `fe80::/10`) can never be reached. Loopback is reachable only when the target itself runs on this machine.

```bash
cd autotest/frontend && npm install && npm run dev
```

Open http://localhost:5173. To explore DemoShop's members area:
1. Open **Login sessions** and click **Open login browser**.
2. Sign in as `demo` / `demo123` with verification code `246810`, then click **Save session**.
3. Pick the session when you start a run.

To watch AutoTest sign in by itself (no verification code), use DemoShop's staff login:
1. Open **Logins & credentials**, add a **Login** credential with login page `http://127.0.0.1:8100/staff-login.html`,
   username `staff` and password `staff-pass-2026` (demo fixture values), then click **Sign in now**.
2. Start a run on `http://127.0.0.1:8100/staff.html` with that session and **Full coverage**. The staff area has a
   three-level Reports menu and a three-step stock request form, so it also shows the multi-step exploring.

Tests (backend 440, including real Playwright crawls, sessions and execution against DemoShop; frontend 24):

```bash
cd autotest/backend && .venv/bin/python -m pytest -q
```

```bash
cd autotest/frontend && npm test && npm run build
```

Benchmark:

```bash
cd autotest/backend && .venv/bin/python benchmark.py --mode gemini --repeats 3
```

### Schedules, backups and monitoring

**Schedules** (dashboard → Schedules). Times are the server's local time: every day, Monday to Friday, once a week, or every N hours.
- **Re-run approved tests**: the test cases a person approved in a run are copied into a new run and executed against the application as it is now. Nothing is generated or approved by the schedule. The result names tests that passed in the previous run and fail now ("newly failing") and tests that were fixed.
- **Explore and generate**: like a new run. It stops for review, unless **approve by schedule** is ticked; then the automated cases are approved and run, and the run is marked "approved by schedule".
- **Sign in first with**: a saved login. The schedule signs in fresh before each run, so a session that expired overnight does not make every test "signed out". A failed sign-in is the schedule's outcome; no run is started.
- A slot missed while the server was down runs once when it is back, not once per missed slot. `AUTOTEST_SCHEDULER=0` turns the scheduler off.

**Backups**:
- Daily at `AUTOTEST_BACKUP_TIME` (default `02:30`), and on demand from the Monitoring page.
- Each backup is a consistent SQLite copy taken while the server runs (online backup API). It is then checked with `PRAGMA integrity_check`; a copy that fails is kept, marked bad, and raises an alert.
- What it holds: runs, cases, results, schedules and saved credentials, still encrypted as stored, plus the key that decrypts them. Keep backups as private as the data folder. `AUTOTEST_BACKUP_INCLUDE_KEY=0` leaves the key out; store it separately, or a restored database cannot decrypt its saved logins.
- `AUTOTEST_BACKUP_RUNS=1` also archives screenshots and reports. This is off by default because it is large.
- The newest `AUTOTEST_BACKUP_KEEP` (default 14) are kept, in `data/backups` or `AUTOTEST_BACKUP_DIR`.

Restore with the server stopped. Restore first saves the current database and key to `backups/pre-restore-…`.

```bash
cd autotest/backend && .venv/bin/python -m app.backup list
```

```bash
cd autotest/backend && .venv/bin/python -m app.backup restore data/backups/2026-12-10T02-30-00
```

**Monitoring** (dashboard → Monitoring, `GET /api/monitor`):
- What it checks: the database and schema version, free disk space, the age of the last good backup, the scheduler's heartbeat, jobs stuck in the queue, and each schedule's last result (errors, newly failing tests, overdue slots).
- Whether each scheduled site answers on its port. This is a TCP connect only; no request is sent.
- Alerts are critical, warning or info.
- With `AUTOTEST_ALERT_WEBHOOK` set to an https URL (for example a Teams or Slack incoming webhook), each new alert is posted there once as `{"text": …}`. Alert texts carry no passwords, cookies or tokens.

## DemoShop fixture (`backend/demo_site/`)

DemoShop has:
- **15 pages:** forms with required, email, minlength, maxlength and pattern rules; a product template; a hash-routed web app (`#/dashboard`, `#/reports`, `#/help`) with infinite "Load more" pagination; and a sign-in with an **OTP step** that guards `/members.html` and `/members/orders.html`.
- **5 UI states:** Billing and Notifications tabs, a membership-card modal, an order-actions menu, and a size-guide modal.
- **A stateful cart** (`demo_server.py`): "Cart (N)" in the header, Add to cart (POST), quantity update, remove links, a sold-out product with a disabled button, and product search. `DEMO_BROKEN_CART=1` turns Add to cart into a silent no-op, so the tests can prove that a broken cart fails instead of passing.
- **Safety traps:** Delete account, Pay now, Log out, Sign out and Cancel order.
- **Two planted defects:** the Careers and Forgot password links return 404.
- **A records admin** (`/admin/projects.html`, not linked; an extra start path): add, edit, delete with a
  confirm dialog, two seeded projects that stand for existing company data, and a "Run nightly cleanup" job
  button. `/admin/state.json` shows what the server holds. `DEMO_BROKEN_PROJECT_UPDATE=1` makes renaming a no-op.

## Benchmark results

Clean Gemini run (`gemini-3.5-flash-lite`, 3 execution repeats), after the element-id prompt fix. Details and the before/after comparison are in [benchmark/RESULTS.md](benchmark/RESULTS.md).

| Area | Result |
|---|---|
| Screen discovery | 100% of pages (incl. logged-in), 100% of UI states, 0 duplicates, 0 safety violations |
| Valid Gemini cases | 98.7% (74/75); before the prompt fix, 93.0%. 1 rejected for a literal OTP value |
| Gemini fallbacks | 0 screens. 6 transient 503s absorbed by retries |
| Gemini usage | 24 requests, 42.1k tokens (29.1k in / 13.0k out); cost needs your price settings |
| Locator accuracy | 263/263 (100%) unique on a fresh reload |
| Execution | 97.3% pass, identical across 3 runs, 0 flaky, 2/2 planted defects found, 0 false failures |

These are upper-bound numbers from a small deterministic fixture.

**6. Excel, in the QA team's format**
- **Export to Excel** (run page): the run's cases as *Test Scenarios | Screen Name | Priority*, grouped by
  screen with P for mandatory, as in the team's own sheets, followed by steps, expected result, evidence,
  review status and result.
- **Compare with official sheet** (run page): upload the team's .xlsx test cases. The sheet is the answer key:
  read in memory, never stored, never used to generate cases, never sent to Gemini. Each official scenario is
  matched to an AutoTest case by shared words (at least half of its words, including two feature words;
  generic words such as "valid", "add" and "name" do not count). The result is a *likely* match to confirm by
  hand, with counts for found, not found, mandatory found and AutoTest cases not in the sheet, plus a
  downloadable comparison workbook. Checked both ways: a run compared with its own export scores 68/68, and
  the team's sheet (743 scenarios of another application) compared with the DemoShop run scores 0.

## Limitations

- **Expected behaviour is inferred, not known.** Tests check navigation, field validity, visibility and text that was actually seen. They cannot know business rules, and the validator deliberately rejects cases that assume them.
- **Discovery depth:** standard coverage explores UI states one action deep from a page. Full coverage goes up to 3 actions (`AUTOTEST_MAX_CHAIN`), only through controls a state newly shows, and fills a form step only to press its Next. Workflows that need a server write (create → approve → close) are not explored. Form submission is never used for discovery, except a Next that submits a GET form. Tested on a synthetic menu and wizard, not yet on a real application.
- **Client-side state:** exploration clicks run JavaScript in the page, and the network is read-only. A site that changes local state on a plain button click (not a submit, not destructive-sounding) could still change client-side data for the test account. Use a dedicated test account.
- **Sessions:** a manual login session cannot be refreshed (AutoTest has no credential for it), so an expired one is reported as such. A session made from a saved credential is signed in again when it expires, but a site that asks for a one-time code at that point stops the re-sign-in. OTP, MFA and CAPTCHA are completed by a human; they are never bypassed. The login window opens on the backend machine, so remote or headless hosting needs a desktop or VNC.
- **Session key:** if `AUTOTEST_SESSION_KEY` is not set, the key file sits next to the encrypted sessions. That protects against accidental disclosure, not against someone with access to the machine.
- **Personal data:** accessibility snapshots of logged-in pages (minus input values and token-like strings) are sent to Gemini. Do not use accounts whose visible data you may not share with the AI provider.
- Validity checks use the browser's built-in constraints (`checkValidity`). Custom JavaScript validation is only covered by seen-text assertions.
- **State verification is limited to what the page shows.** Tests read counters, elements and pages. They do not call the site's APIs or inspect its database. A cart that shows the right count but stores the wrong item passes unless the cart page shows the difference.
- **Approved writes are only as safe as the scope you give.** Checkout, payment, login, registration and password-reset submissions are never performed against real sites. Their negative cases can only check that the page stayed signed out; nothing verifies the server's error message.
- **Full coverage tries one control at a time.** Each control is tried from a fresh page load (after repeating
  the steps to its state). Combinations (two filters together, a filter then page 2) and flows that need a write
  (cart, checkout) are not explored. The expectation is
  what the page showed during exploration; if the site's data changes between exploration and execution (new
  products, stock), those cases fail and must be reviewed, not trusted.
- **Screen budget:** on larger sites the max-screens and time limits decide what is covered. Pages beyond them get no tests; the report's **Not explored** section lists them (up to 50 per kind, with exact totals).
- **Gemini output varies between runs.** Accepted case counts differed by about ±5 between identical DemoShop runs. The validator rejects 30–45% of Gemini drafts.
- Tests that create, edit or delete records run one at a time (read-only tests run in parallel). The dashboard has no login of its own: keep it on localhost.
- The authorization checkbox is an attestation; domain ownership is not verified.
- **Controls:** effects inside iframes are not observed (frame controls get no effect-based tests); one level of iframes; closed shadow roots are invisible; upload types other than CSV, TXT, JSON, PNG and PDF are listed, not tried; one drag per list, none between lists; create forms in test-environment mode do not attach files. The new control types were tested on a synthetic page, not yet on a real component library.
- **Certificates:** AutoTest never clicks through a certificate warning. One exception, set by you: an internal app
  reached by IP address whose genuine certificate is issued for its host name. List it exactly in
  `AUTOTEST_TLS_NAME_EXCEPTIONS` (`host:port`, e.g. `10.0.0.5:8443`, no wildcards). For that server only, AutoTest
  verifies the certificate's chain and dates, then lets its browsers accept exactly that certificate's key. Any other
  certificate there or anywhere else is still refused, and the infrastructure check reports the exception as a
  warning in every run. Prefer the server's real host name, which needs no exception. Internal addresses must also be
  allowed in `AUTOTEST_ALLOWED_PRIVATE_NETS`. Machine-specific settings like these belong in `autotest/.env`
  (git-ignored).
- **Single-page apps:** a saved login also keeps the browser tab's session storage (some apps, like the Mage Data
  app, keep part of their sign-in there), and AutoTest puts it back in every page it opens. When the server only
  serves the app's entry page and redirects direct links to inner pages (Mage sends `/mage/screen/users` to a broken
  `http://…/mage/login`), AutoTest opens the entry page and lets the app's own router show the page; the page counts
  as opened only if the app re-renders it. The redirect is reported as a finding, because people who refresh or
  bookmark an inner page hit it.
- **Field checks:** read-only fields (e.g. a username shown for an existing user) get no typing tests. A "rejects"
  check also accepts the page's own invalid marking (`aria-invalid`, Angular `ng-invalid`), for fields whose HTML
  `pattern` is ignored by browsers; checks of a field's value wait up to 5 s for the server's answer.
- **Reads sent as POST:** some apps fetch lists with POST (Mage: `/mage/License/getAllLicenseList`). Read-only
  exploring and tests block every POST, so such a page shows no data. List those exact paths in
  `AUTOTEST_READ_POSTS` (comma separated, no wildcards; checkout/payment/delete/logout paths are refused) and only
  they are let through; every run's report names them.
- **Nothing dropped silently:** a control whose try could not run (page did not load, click timed out) is listed
  under Not explored with the reason. A login page that is still loading is reported as slow, not as a wrong URL.
- **Case review** also rejects typing into read-only fields, "checking" a dropdown by finding the option just
  chosen, and expected text that only exists by joining two separate elements.
- **Single-page admin panels** (test-environment mode, full coverage):
  - What counts as one: a "Create/Add/New X" button whose panel has a name field and a Save button, and no password, upload or connection fields.
  - The panel is filled completely: selects get "Yes" or their first real option, and date pickers are clicked, never typed into. AutoTest's own record (`autotestx…`) is created, found again in the list, selected, and its saved values compared with what was entered.
  - It is renamed, given a new description, then deleted, but only when the page has a matching "Delete X" control. A second record with the same name must be refused.
  - Saves that should be refused (empty, special characters, too long) are tried with every write blocked.
  - A record whose id was not learned from a response naming it `autotestx…` is never changed. The Mage roles page was tested this way.
  - Limits: one panel per Create button and only text, select and date fields. A panel with no Delete gets only the refused-save checks. Success messages that vanish before the page settles are not checked.
- **Clickable non-buttons** (full coverage): elements with a pointer cursor that are not buttons or links, such as icon-only `<i>` actions and clickable list items, are tried like buttons (up to 150 per page). Icons are named from their class (`fa-trash` → "Delete (icon)", which counts as destructive and is never clicked). Repeated row controls are tried on the first 3 rows and list items on the first `AUTOTEST_LIST_SAMPLE` (default 5). The rest are listed under Not explored as "represented by the first rows". `AUTOTEST_MAX_CHAIN` (1–8, default 3) sets how many actions deep full coverage goes.
- **Schedules** run inside the API process: they do not run while the server is down (one catch-up run when it is back). An "explore" schedule with approve-by-schedule runs cases no person reviewed; its runs say so. Monitoring only sees what AutoTest itself sees: it is not a replacement for the company's own uptime monitoring.
- **Infrastructure:** databases and internal services are never contacted; their state is only what the application's health endpoint says. Only the target's own port is checked.
- **SSRF protection covers the browser, not everything.** Every browser connection goes through AutoTest's egress proxy, which refuses internal addresses after DNS resolution. The generated suite only gets the proxy when AutoTest runs it: a downloaded suite run on its own has no egress guard (`environment.json` records `egress_guard`).
