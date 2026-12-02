# QA Test Case Analyst Agent

The QA Test Case Analyst Agent helps review legacy QA test cases, identify coverage gaps and overlaps, standardize scenarios, and produce reviewable test case and Playwright outputs. See [ARCHITECTURE.md](ARCHITECTURE.md) for the system design and [PROJECT_STATUS.md](PROJECT_STATUS.md) for the current development checkpoint.

## Current application scope

The Streamlit frontend is a single-page workspace for Excel/CSV upload, validation, test-case organisation, central review, website URL validation, and Playwright code generation. The sidebar contains only the workspace identity. Existing backend services remain independently usable and are reused by the page.

Automation configuration JSON remains optional for ordinary QA work and for starting a Codegen recording. The main workspace uses the existing central approval queue to associate a Codegen draft with a source row. This recording flow does not require users to configure individual locators. The separate Phase 6 plan-based script-generation/export services continue to require their existing verified configuration, approval, provenance, AST, and path-safety evidence. No generated script is executed.

## Current single-page workspace

The workflow is displayed inline on one page: upload, **Organise Test Cases** (analysis, standardisation and suggestions), review/approval, one **Website URL** field, and **Start Playwright Codegen** for one selected approved source row. AI rewriting and missing-scenario suggestions remain opt-in. Central review transitions continue through `ReviewQueueService` and retain audit events.

The URL is syntax-validated and retained in session state. Production-marked hostnames are blocked, while non-local hosts need explicit authorized non-production confirmation. Codegen requires Playwright and Chromium installed on the machine running Streamlit; it opens a headed browser and Inspector there. Recorded scripts are source-row-linked unapproved drafts. A restricted static AST check gates downloads; these drafts do not enter the plan-based Phase 6 exporter. Entered values are embedded into Codegen output, so use only non-sensitive test data. No scripts are executed by the application.

To enable recording, install project dependencies and the local Chromium browser in the environment that runs Streamlit:

```bash
pip install -r requirements.txt
python -m playwright install chromium
```

The browser and Inspector appear on the Streamlit host machine, not necessarily on the user's computer when the app is remotely hosted. Codegen may not work in a headless server deployment. Cases without a central approval or a completed recording remain labeled for approval, recording, or manual completion.

## Local setup

1. Use Python 3.10 or newer, then create and activate a Python virtual environment.
2. Install the pinned-range dependencies with `pip install -r requirements.txt`.
3. Create a local `.env` file and add `GEMINI_API_KEY` there when AI functionality is authorized. Never commit `.env` or paste the key into chat.
4. Start the Streamlit UI with `streamlit run app.py`.
5. Run the foundation tests with `pytest` or `python -m pytest`.

The production Gemini model is `gemini-3.5-flash-lite`, configured through `GEMINI_MODEL` in `.env`. The application starts without a Gemini key and reports missing configuration without exposing credentials. Set `GEMINI_FREE_TIER_CONFIRMED=true` only after confirming free-tier access and quota for the project in Google AI Studio; the provider refuses requests by default until then. This is an explicit operator confirmation, not an automatic quota lookup. The provider never changes models, retries failed requests automatically, or enables billing. Structured requests use the Pydantic model's `response_json_schema` and validate all returned source references. Google may use Gemini API free-tier content to improve its products; do not submit confidential Mage Data or customer data without company approval.

## Phase 2 – Excel processing engine

The backend reader supports `.xlsx`, `.xls`, and `.csv` files. Excel workbooks are read across all worksheets; empty or unrecognizable worksheets are recorded as sheet-level errors while usable sheets continue. Header aliases are detected without relying on column position, ambiguous matches can be resolved with manual mappings, blank rows are excluded from records, and original sheet and row locations are retained. Validation reports missing or inconsistent values and duplicate IDs without inventing case details. Use the `read_source_file`, `validate_workbook`, and `build_preview` functions under `src/qa_analyst/`.

The additional runtime dependency `python-calamine` enables legacy `.xls` reading through pandas. `xlwt` is used only to create synthetic `.xls` files for offline tests.

## Phase 3 – Test case analysis engine

The analysis package groups imported cases by whitespace/case-normalized module and screen labels. It preserves original label variants and keeps identical screen names in different modules separate; screen lookup reports ambiguity unless a module is specified. Screens below the configured minimum count are flagged in statistics.

`analyze_test_cases(cases, config)` runs completeness findings, candidate duplicate detection, contextual coverage checks, and per-screen/module summaries. It uses no AI service or network. Missing optional `Test Steps` or `Expected Result` source columns are not treated as missing values. No case content is rewritten, and duplicate findings do not remove records.

Duplicate scoring uses normalized exact text first, then an indexed candidate set with a weighted sequence and token similarity score. Defaults classify scores at or above 0.88 as “Very similar” and at or above 0.72 as “Potential overlap”; exact normalized matches are “Exact duplicate”. Generic phrases and common terms are filtered, same-module/same-screen comparison is the default, and cross-screen comparison is opt-in.

Coverage uses configurable categories with screen-context applicability and evidence terms. `Not Evident` means the available scenario descriptions contain no configured evidence for an applicable category; it is a potential gap that must be manually verified. Categories not indicated by screen context are “Not Applicable”. Phase 3 produces reports only and does not generate new scenarios.

The main backend entry point is `src.qa_analyst.analysis.test_case_analyzer.analyze_test_cases`; its result contains screen analysis, module statistics, incomplete-case findings, duplicate findings, and coverage findings with original source references. Rules and thresholds are configured with `AnalysisConfig` in `src/qa_analyst/analysis/rules.py`. Phase 4's `src.qa_analyst.ai.integration.run_ai_analysis` accepts Phase 2 `DataValidationResult` directly, preserves Phase 3 results, and returns review-only AI findings. External processing requires explicit approval; provider calls also require explicit free-tier confirmation. Screen requests can be cached and resumed from an ignored SQLite file in `output/`; that file contains AI response text and should be protected and removed according to a retention policy.

## Phase 5.1 – Test case standardisation

`src.qa_analyst.generation.standardizer.standardize_test_case` and `standardize_test_cases` create a separate canonical view of Phase 2 `ImportedTestCase` records. Standardization is deterministic and formatting-only: it trims/collapses whitespace, normalizes line endings, and preserves title wording, capitalization, and punctuation. Each change has a reason. Original IDs, scenario text, full original row data, unknown columns, worksheet, source filename, and Excel row number remain available. Missing cells, explicit not-applicable values, absent columns, and ambiguous source columns are reported separately. No preconditions, steps, expected results, or application behavior are invented, and results begin Pending Review. This phase does not implement AI rewriting, scenario generation, the dashboard, reporting, or Playwright scripts.

## Phase 5.2 – Incomplete test case improvement

`src.qa_analyst.generation.improvement_engine.improve_incomplete_cases` converts Phase 3 findings and Phase 5.1 missing/ambiguous field statuses into clarification recommendations. It identifies missing preconditions from Phase 5.1 without changing Phase 3 rules. Existing Phase 4 `improve_vague_scenarios` handles wording suggestions; no competing rewriting path was added. Missing content is never filled in. Suggestions retain source row references and are immutable; review status is separate and starts Pending Review. Optional AI failures are reported by provider state while deterministic and successful suggestions remain available. No frontend, report writer, or Playwright generation is included.

## Phase 5.3 – Advanced AI test-case rewriting

`src.qa_analyst.generation.rewrite_engine.rewrite_test_cases` creates separate, review-only proposals for existing QA text. Vague titles reuse the Phase 5.2/Phase 4 path. Populated preconditions, steps, and expected results use a strict structured schema, exact field evidence, and source-row validation. Content terms, negation, numbers, and step structure are guarded; approved terminology substitutions require an explicit mapping. Each suggestion keeps raw source, standardized input, and rewritten text separate. Rewrites remain Pending Review and are never applied automatically. Lexical checks cannot guarantee meaning preservation, so human approval is required. Tests use mocked providers only.

## Phase 5.4 – Missing test scenario generation

`generate_missing_scenarios` in `src/qa_analyst/generation/scenario_generator.py` uses Phase 3 coverage findings to request screen-specific scenario titles through the existing structured provider interface. It considers only Not Evident and Possibly Covered classifications; these indicate potential gaps in test descriptions, not confirmed missing application functionality. Suggestions must cite exact source rows, match the requested screen and eligible category, and pass a lexical grounding check. The existing duplicate detector screens proposals against source scenarios and other suggestions. Each immutable suggestion is separate from source cases and begins Pending Review. No source case or workbook is changed. AI requests remain subject to the existing external-processing approval and Gemini safeguards.

## Phase 5.5 – Central human review

`ReviewQueueService` in `src/qa_analyst/generation/review_queue.py` presents standardized cases and Phase 5.2–5.4 suggestions in one filterable queue. Review status, comments, and reasons are kept separate from immutable content snapshots. Decisions and comments are timestamped audit events; rejection and clarification requests require a reason. SQLite persistence reuses the existing `ReviewStore` with additive migrations. Approved records can be queried for later export, but Phase 5.5 does not export, modify source cases, execute tests, or approve items automatically.

## Phase 5.6 – Professional Excel export

`src.qa_analyst.reporting.export_excel` writes a new `.xlsx` report from imported cases, optional Phase 3 analysis, and the Phase 5.5 `ReviewQueueService`. The workbook includes an executive summary, untouched imported case values (including unknown source columns), analysis findings, standardized cases with their current review states, approved improvements, approved rewrites, approved new scenarios, review event history, and row-level source traceability. Only centrally Approved suggestions enter the three approved output sheets; duplicate IDs remain distinct by filename, worksheet, and Excel row.

The output path must be explicit and use an existing directory. Source workbook filename collisions are rejected. Existing output files are preserved unless `overwrite=True` is explicitly passed, and source workbooks are never overwritten. Formula-like untrusted strings are stored as literal text. Empty report categories contain headers without fabricated records. The exporter is backend-only; it has no download UI, automatic acceptance, or test execution.

## Phase 5.7 – End-to-end integration audit

`tests/test_pipeline_integration.py` exercises the complete offline pipeline with a temporary synthetic workbook, mocked structured AI responses, and a temporary SQLite review store. It verifies ingestion through approved Excel export, including row traceability for duplicate IDs, review-state filtering, retained audit events, workbook readability, and source-data preservation. No live Gemini request is made.

## Phase 5.8 – Production pipeline orchestration

`src.qa_analyst.pipeline.run_pipeline` coordinates ingestion, validation, rule-based analysis, standardisation, improvement suggestions, optional rewrite/scenario generation, review registration, and optional Excel export. Existing services remain independently callable. AI processing requires an injected provider and `PipelineOptions(external_processing_approved=True)`; without both, deterministic analysis and improvements still run and AI stages are explicitly skipped. The orchestrator does not approve suggestions. The exporter reads current central review status and only includes approved suggestions.

Run and stage status are returned as typed records and checkpointed in a separate SQLite run store containing hashes, counts, states, and safe summaries, not source rows or suggestions. Concurrent matching runs are blocked. Stale runs are marked Interrupted before a new attempt; callers rerun from the original source, while the existing AI cache may reuse completed responses. See [PROJECT_STATUS.md](PROJECT_STATUS.md) for the current verification result and limitations.

## Phase 6.1 – Automation readiness assessment

`src.qa_analyst.automation.assess_automation_readiness` assesses only centrally Approved standardized cases. It joins the queue record to the standardized source record by filename, worksheet, and Excel row, so duplicate or missing test case IDs do not affect identity. Unapproved or unmatched records are reported as ineligible. Assessments are separate immutable results and do not change cases or review state.

The deterministic assessor reports blockers and evidence for missing or unclear steps/results, precondition ambiguity, test-data availability, URLs, locator verification, and ambiguous actions. Missing preconditions require clarification but do not make a case inherently unsuitable; only an explicit suitability reason produces `Not Suitable for Automation`. Caller-supplied `AutomationReadinessContext` provides verification facts. No Mage selectors, URLs, credentials, or workflows are inferred. This phase does not call Gemini, generate scripts, install Playwright, or execute tests.


## Phase 6.2 – Automation configuration

Phase 6.2 adds a strict JSON configuration interface under `src/qa_analyst/automation/`. The registry starts empty. Configuration can be loaded only from an explicitly supplied path; environment profiles reference a base-URL environment variable and an exact allowed-host list. Diagnostics use schema-defined or generic sanitized paths, never echo submitted values, and reject more than 32 nested object/list levels. URL values and selector values are not included in readiness findings. Verified locator records require reviewer/timestamp metadata and a verified page in the same environment. The Phase 6.1 adapter uses these verified records without changing its public assessor or mutating source/review data.

No Mage Data URL, selector, credential, or workflow is included. Do not add credentials to the registry; use environment-variable names or an approved external secret store. Browser execution, production targeting, Gemini calls, and script generation are not part of Phase 6.2. Synthetic configuration is used in tests only.


## Phase 6.3 – Automation action planning

`src.qa_analyst.automation.plan_automation_actions` creates a structured, non-executable plan for centrally Approved standardized cases that Phase 6.1 classifies exactly `Ready for Automation`. Phase 6.2 verified page and locator records supply page, locator, and route references. The plan retains source row identity and source step text, omits selector values and resolved URLs, and excludes cases missing verified locators or configured routes. It does not infer form values, assertions, workflows, or additional actions. No Python scripts or browser execution are generated.

Tests use independent synthetic SauceDemo-like data; this does not add SauceDemo or Mage Data details to configuration.


## Phase 6.4 – Playwright script generation and validation

The automation package can render deterministic Python source from Phase 6.3 plans and the Phase 6.2 verified registry. Each script carries source filename, worksheet, Excel row, and test case ID traceability. Before a script is returned, a strict Python AST allowlist validates imports, structure, and supported Playwright calls. URL and credential-like literals, unverified locators, and unconfigured routes are rejected. Generated scripts are returned in memory and are not executed.

Supported actions are navigation, click, check, uncheck, visibility assertion, `fill`, `select`, text assertion, and value assertion. The four value-bearing actions require an immutable, explicitly approved `ActionDataReference` bound to the source filename, worksheet, Excel row, approved standardized snapshot, step, action, and parameter. It points to an approved Phase 6.2 environment-variable reference; generated Python resolves that variable at module load, before navigation, and stores the value only in process memory. Source code and export metadata contain reference IDs and variable names, never the resolved value. The AST validator accepts only the fixed resolver helper and these exact value-bearing Playwright calls. Fixture and secret-store references remain unsupported by script generation until safe runtime resolvers are designed. Executing generated scripts and installing their runtime tooling are outside this phase. Tests use isolated synthetic SauceDemo-like fixtures only.


## Phase 6.5 – Script export

`src.qa_analyst.automation.export_validated_scripts` exports Phase 6.4 scripts to an explicit output directory, organized by module or by source test case. Before publication it revalidates the Python AST, generated content digest, safe deterministic filename, and source-row identity. The report records validation and export outcomes separately. Unsafe paths, duplicate names, symlinks, and existing destinations are rejected; existing files are never overwritten, and publication is atomic.

The offline integration test carries a synthetic SauceDemo-like workbook through central approval, readiness, action planning, script generation, validation, and export. It checks original workbook bytes and review history remain unchanged. Export does not execute scripts or launch a browser.


## Phase 6.6.2 – Approval and provenance hardening

Every Phase 6.3 action plan carries the central standardized review item ID, its immutable content hash, the approval event ID for that approval cycle, and a fingerprint of the verified automation configuration. Phase 6.4 checks the live review queue and approved source snapshot before rendering. Phase 6.5 requires the live review queue and configuration, rechecks approval and locator/page/route provenance, and verifies the exported script is the canonical rendering of that plan. Revoked or superseded approvals, mismatched source rows, changed snapshots, missing review context, or changed configuration are rejected without exporting. Review history remains read-only. This is provenance validation within the application and local SQLite trust boundary; it does not authenticate a user who can directly modify the database or run arbitrary code in the application process.


## Phase 6.6.3 – Runtime navigation safety

Generated scripts embed the selected environment's exact normalized hostname/port allowlist and keep production targeting disabled. Before each `page.goto`, they revalidate the current base URL and final base-plus-route destination, rejecting missing or malformed values, credentials, unsupported schemes, unlisted hosts/ports, production-marked hosts, and unsafe routes. A Playwright browser-context document-request guard is registered before actions and aborts disallowed redirects, including popup navigations. The AST validator requires these fixed guards and rejects modified policy constants or removed guard setup. The configured allowlist remains the trust source and must contain only approved nonproduction hosts. No browser was launched in this phase.

## Phase 6.6.4 – Traceable action data

`ActionDataReference` adds a separately approved binding from one standardized source row and approved snapshot to one value-bearing step/action/parameter. It points to an approved, environment-scoped `TestDataReference`; no value is stored in the binding or action plan. Script generation currently resolves approved environment-variable references at generated-module load time and refuses fixture/secret-store references. It rejects unapproved, missing, ambiguous, stale, cross-row, cross-environment, or action/parameter-mismatched bindings. Configure referenced variables in the trusted runtime environment before use; missing or empty values fail with a sanitized error. The generated value is held only in process memory and is never emitted into Python source, diagnostics, or export metadata. Value-bearing Playwright errors are replaced with generic messages to prevent expected or entered values from appearing in ordinary failure output. Approval metadata is operator-supplied and does not authenticate approvers. Approval and configuration provenance are rechecked at generation and export, and the AST allowlist remains restrictive. No generated script was executed and no browser was launched.

## Phase 6.6.5 – Exact source-step provenance

`provenance._validate_plan_provenance` now checks every action's one-based step number against that exact non-empty line in the centrally approved standardized snapshot. Wrong-step text, empty steps, and missing or out-of-range step numbers fail closed during script generation and export. The current full regression suite passes 346 tests; the earlier 340-test result remains a historical checkpoint.

## Phase 7.2 – Streamlit UI foundation

At the Phase 7.2 foundation checkpoint, only Dashboard and Excel Upload were connected and the other planned pages were placeholders. Later phase sections below record the pages subsequently connected. Shared components provide metric cards, status indicators, and empty-safe tables. UI state is temporary to the browser session; pipeline result payloads are not persisted by the current run store. API keys are not rendered. The Phase 7.10 display redaction is best-effort and cannot identify arbitrary confidential values. The neutral theme does not claim to use official Mage Data logo or brand assets.

## Phase 7.3 – Excel Upload & Validation UI

The Excel Upload page accepts `.xlsx`, `.xls`, and `.csv` files and runs only after the user selects **Validate uploaded file**. It passes the uploaded binary stream and original filename to the existing Excel reader, validator, and preview service. The page shows filename, size, worksheet names, validation status/issues, imported row metrics, and a bounded preview containing filename, worksheet, Excel row, canonical fields, and original row values. File bytes and the validation result remain in Streamlit session memory until cleared or the session ends; no workbook is written to disk. Parser exception details are not shown. Invalid formats and unreadable files receive safe, actionable messages. Ambiguous column matches are reported, but the UI does not yet provide a manual mapping editor. No full pipeline, Gemini, review, or Playwright workflow is triggered from this page.

## Phase 7.4 – QA analysis dashboard

The Dashboard accepts only the current upload with a successful Phase 7.3 validation result. Selecting **Run Analysis** calls the existing deterministic `analyze_test_cases` service once; ordinary Streamlit reruns display the cached result. The page shows actual case completeness counts, duplicate groups, coverage status counts, module/screen counts, and filtered detail tables for incomplete findings, duplicate evidence, coverage findings, and module/screen distribution. Finding details preserve source filename, worksheet, and original Excel row. Replacing or clearing the upload clears cached analysis. Uploads and analysis results are session-only. The Dashboard does not call Gemini, the pipeline orchestrator, review services, or Playwright.

## Phase 7.5 – Standardisation & AI Suggestions UI

The Standardisation & Improvements page requires both a successfully validated upload and a current Phase 7.4 analysis result. Standardization, deterministic improvement suggestions, AI rewrite proposals, and missing-scenario proposals each have an explicit action. Original and standardized fields are separate table columns; improvement/rewrite/scenario outputs are separate tabs and preserve source filename, worksheet, and original row references. AI actions are disabled until Gemini is configured and free-tier access is confirmed, and require a session-level external-processing opt-in plus the action button. The opt-in explains that relevant test-case text is sent to Google Gemini and does not itself make a request. No source case is changed or approved. Result state is session-only and cleared when the upload is replaced or cleared. The page does not add review actions or invoke the full pipeline.

## Phase 7.6 – Review & Approval UI

The Review & Approval page uses the existing `ReviewQueueService` and local SQLite `ReviewStore`. Current session standardization and suggestion results are registered only after an explicit action; existing queue records remain available and are filtered by category, status, module, and screen. Item details include original/proposed values, reason/evidence, source filename/worksheet/row, and append-only audit events. Approval and rejection require confirmation; rejection and clarification require a reason; comments are appended through the existing service. Every successful action refreshes the queue and history. Reviewer identity is not inferred or authenticated and remains unset. Only the central Approved status is available to existing downstream services. The store persists in `output/ai_reviews.sqlite3`; protect this local file and define retention/access controls before multi-user deployment.

## Phase 7.7 – Coverage Analysis UI

The Coverage Analysis page requires the active validated upload and a current analysis result for its source fingerprint. It renders the existing `AnalysisResult.coverage_report` without changing classifications. Filters select status, module, and screen; summary counts and percentages are calculated from the displayed backend findings, and a breakdown groups those findings by module and screen. Details show category, evidence, related scenarios/test cases, source filename, worksheet, and original Excel rows. `Not Evident` is described as a potential gap rather than proof of missing functionality. No AI request or browser action is involved.

## Phase 7.8 – Automation Studio UI

Automation Studio requires a validated active upload, a matching Phase 3 analysis result, and standardized records created for that upload. It loads the existing automation configuration JSON in memory after an explicit user action and displays safe registry metadata only: environment/page identifiers, screen names, locator identifiers and strategies, and verification state. Base URL values, routes, selector values, and test-data pointers are not displayed. The registry remains empty until an operator supplies a valid configuration.

The page uses the central review queue and Phase 6 readiness service to confirm Approved status and exact standardized snapshot provenance by source filename, worksheet, and Excel row. Local selections and case status fields do not confer approval. Operators map source steps explicitly to actions and verified locator references; unresolved mappings remain blockers. Readiness exposes the five backend statuses. Action planning uses the existing planner, which rechecks current approval and configuration provenance; revoked or stale cases are hidden from cached plans on rerender.

Configuration, mappings, and results are session-only. No scripts are generated or run, browsers launched, or Gemini requests made. Action-data values are never displayed; plans can show approved reference IDs only. Phase 7.8 verification: 386 full-suite tests passed; see `PROJECT_STATUS.md` for focused tests and startup/dependency checks.

## Phase 7.9 – Script Validation & Export UI

The Script Validation & Export page requires the validated active upload, matching analysis and standardization, and current Automation Studio action plans. It checks each plan's row identity against the current centrally Approved standardized snapshot before generation. The existing generator then revalidates approval, source-step provenance, verified locators, action-data bindings, and configuration fingerprint while producing deterministic Python source; its AST validator must accept a script before it is returned.

The page displays source traceability and generation exclusions, rechecks AST and live approval/configuration provenance before showing Python code, and hides stale or invalid scripts. Export requires a valid current report and calls the existing exporter, which repeats digest, AST, approval, snapshot, configuration, path, collision, and no-overwrite checks at publication. Users choose an output directory and module or source-row organization. Export reports and a bounded session history show validation and publication status separately.

Scripts are only inspected and written to the selected server-side directory. This page does not execute scripts, launch a browser, or call Gemini. Generated/validated artifacts are cleared when source upload changes. Export history is session-only; exported files are not deleted when the session state is cleared. Phase 7.9 verification: 395 full-suite tests passed; see `PROJECT_STATUS.md` for focused checks and limitations.

## Phase 7.10 – Final end-to-end application audit

The audit confirmed that UI tables and review snapshots now redact values in fields with credential-like names and common inline credential formats. This is display-only and does not mutate source records. Pattern-based redaction cannot identify arbitrary confidential values that are not labeled or recognizable; review uploaded workbooks before displaying them. Export remains a server-side filesystem operation and does not execute scripts. The audit ran 399 tests successfully; see `PROJECT_STATUS.md` for the scope and remaining limitations.
