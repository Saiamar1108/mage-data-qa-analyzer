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
- checks that would also pass if the click did nothing: re-checking the clicked control, or text already on the page;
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
  exploration and every execution, so it does not expire during a run. If signing in fails (password
  changed), the run stops with that reason instead of exploring signed out.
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
- Loops are bounded by the max screens setting, 10 triggers per page, one level of UI state, depth 3 and a 240-second time budget.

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

The API has no authentication (by decision). Keep it on `127.0.0.1` or a trusted private network.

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

Tests (backend 73, including real Playwright crawls, sessions and execution against DemoShop; frontend 9):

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
- **Discovery depth:** UI states are explored one click deep from a page. Multi-step flows (e.g. fill a form, then a wizard step 2) and states inside states are not explored. Form submission is never used for discovery.
- **Client-side state:** exploration clicks run JavaScript in the page, and the network is read-only. A site that changes local state on a plain button click (not a submit, not destructive-sounding) could still change client-side data for the test account. Use a dedicated test account.
- **Sessions:** cookies can expire; AutoTest detects login redirects but cannot refresh a session. OTP, MFA and CAPTCHA are completed by a human; they are never bypassed. The login window opens on the backend machine, so remote or headless hosting needs a desktop or VNC.
- **Session key:** if `AUTOTEST_SESSION_KEY` is not set, the key file sits next to the encrypted sessions. That protects against accidental disclosure, not against someone with access to the machine.
- **Personal data:** accessibility snapshots of logged-in pages (minus input values and token-like strings) are sent to Gemini. Do not use accounts whose visible data you may not share with the AI provider.
- Validity checks use the browser's built-in constraints (`checkValidity`). Custom JavaScript validation is only covered by seen-text assertions.
- **State verification is limited to what the page shows.** Tests read counters, elements and pages. They do not call the site's APIs or inspect its database. A cart that shows the right count but stores the wrong item passes unless the cart page shows the difference.
- **Approved writes are only as safe as the scope you give.** Checkout, payment, login, registration and password-reset submissions are never performed against real sites. Their negative cases can only check that the page stayed signed out; nothing verifies the server's error message.
- **Full coverage is one action deep.** Each control is tried from a fresh page load. Combinations (two filters
  together, a filter then page 2) and flows that need a write (cart, checkout) are not explored. The expectation is
  what the page showed during exploration; if the site's data changes between exploration and execution (new
  products, stock), those cases fail and must be reviewed, not trusted.
- **Screen budget:** on larger sites the max-screens limit decides what is covered. Pages beyond it get no tests, and the report does not know they exist.
- **Gemini output varies between runs.** Accepted case counts differed by about ±5 between identical DemoShop runs. The validator rejects 30–45% of Gemini drafts.
- No parallel test execution within a run. The dashboard has no login of its own: keep it on localhost.
- The authorization checkbox is an attestation; domain ownership is not verified.
- **SSRF protection covers the browser, not everything.** Every browser connection goes through AutoTest's egress proxy, which refuses internal addresses after DNS resolution. The generated suite only gets the proxy when AutoTest runs it: a downloaded suite run on its own has no egress guard (`environment.json` records `egress_guard`).
