# Architecture

## Project overview

The QA Test Case Analyst Agent will turn legacy QA test cases stored in Excel into a reviewed, structured, automation-ready test suite. It will support human review of AI-generated analysis and produce downloadable Excel reports and optional Python Playwright scripts.

This document describes the implemented architecture and planned boundaries. Application selectors, Mage URLs, and verified Mage workflows must still come from authorized project inputs and later validation.

## Main objectives

- Import and profile legacy Excel workbooks, preserving their source and traceability.
- Organize scenarios by screen and identify gaps, duplicates, and overlapping coverage.
- Normalize test case structure and improve unclear or incomplete descriptions.
- Generate automation-ready cases with explicit preconditions, steps, and expected results.
- Generate reviewable Playwright Python scripts from approved cases and verified application details.
- Export analysis and test cases into downloadable Excel reports.
- Keep AI output auditable, reviewable, and distinct from source content.

## Proposed technology stack

- Python for application and domain logic.
- Streamlit for the analyst dashboard and workflow.
- Pandas and OpenPyXL for workbook inspection, transformation, and report writing; pandas Calamine for legacy `.xls` reading.
- Gemini API for bounded analysis and generation tasks.
- Playwright Python for generated browser automation scripts.
- Pytest for unit and integration tests.
- Python standard-library logging and configuration facilities where practical.

Current dependency ranges are recorded in `requirements.txt`; deployment target details remain to be selected. The UI foundation uses Streamlit's built-in multipage navigation and display widgets and does not require a third-party menu or data-grid package.

Phase 4 uses the official `google-genai` Python SDK and `gemini-3.5-flash-lite`, configurable through `GEMINI_MODEL`. Structured output sends Pydantic-generated JSON Schema through `response_json_schema`, then validates the JSON and verifies each source reference against imported records. Provider code must use only the selected model and must not enable billing, retry failures automatically, or silently switch models. Project free-tier eligibility and quota are an operator-confirmed prerequisite checked in Google AI Studio; the provider stays disabled unless `GEMINI_FREE_TIER_CONFIRMED=true`. This value is an operator confirmation, not a programmatic account-tier verification. Free-tier inputs may be used to improve Google's products, so confidential Mage Data or customer data must not be sent without company approval.

## Proposed folder structure

```text
.
├── app.py                         # Streamlit entry point and page orchestration
├── config/                        # Safe application configuration (no secrets)
├── src/qa_analyst/
│   ├── ui/                        # Streamlit navigation, session helpers and presentation components
│   ├── models/                    # Typed domain objects and validation
│   ├── ingestion/                 # Excel upload checks and source parsing
│   ├── analysis/                  # Grouping, quality checks, overlap and gap analysis
│   ├── ai/                        # Gemini client, prompts, schemas, and response validation
│   ├── generation/                # Canonical test case and script generation
│   ├── reporting/                 # Excel report creation and download preparation
│   ├── automation/                # Playwright script templates and safe code assembly
│   └── observability/             # Logging and user-facing error translation
├── utils/                         # Shared infrastructure utilities
├── tests/                         # Unit and integration tests
├── sample_data/                   # Approved, sanitized source examples only
├── output/                        # Local generated files; exclude from version control
├── README.md
├── ARCHITECTURE.md
├── PROJECT_STATUS.md
└── CHANGELOG.md
```

This is the Phase 1 foundation layout. The requested top-level `config/`, `utils/`, and `tests/` paths are retained; application domain modules are grouped under `src/qa_analyst/` as documented here instead of creating parallel top-level `core/`, `ai/`, `automation/`, and `reports/` packages. This keeps the proposed separation of ingestion, analysis, AI, generation, reporting, and automation in one application namespace. Uploaded workbooks and generated reports should not be committed to source control.

## Module responsibilities

- **`app.py`**: Presents the workflow, collects user choices, calls application services, and displays progress and actionable errors. It should not contain spreadsheet parsing or prompt logic.
- **`models/`**: Defines validated internal representations for source rows, screens, test cases, analysis findings, generation provenance, and report results.
- **`ingestion/`**: Validates supported extensions, warns about large sources, inspects sheets and headers, maps source columns, and converts rows into internal records while retaining source sheet and row references.
- Phase 2 implements this boundary with `src/qa_analyst/ingestion/excel_reader.py`, `column_detector.py`, and `data_validator.py`. These are the architecture-aligned locations for the requested `core/excel_reader.py`, `core/column_detector.py`, and `core/data_validator.py`; no parallel top-level `core/` package is created. The reader accepts `.xlsx`, `.xls`, and `.csv`, preserves worksheet names and original row numbers, and returns recoverable per-sheet errors. `.xls` support uses the pandas Calamine engine; `xlwt` is included only to create synthetic legacy-format test workbooks.
- **`analysis/`**: Groups cases by screen, performs deterministic quality checks, prepares AI analysis inputs, and consolidates findings such as possible gaps and duplicates. Similarity findings are candidates for human review, not automatic deletion.
- Phase 3 implements this boundary in `src/qa_analyst/analysis/`: `test_case_analyzer.py` groups and orchestrates; `incomplete_case_detector.py` applies configurable completeness rules; `duplicate_detector.py` finds exact and lexical similarity candidates; `coverage_analyzer.py` evaluates configurable screen-context categories. `rules.py`, `results.py`, and `text_utils.py` hold configuration, output types, and shared traceability/normalization.
- Phase 4 implements `src/qa_analyst/ai/` with the official Google SDK provider, strict response schemas and source-reference validation, focused AI analysis services, cached/resumable request management, persistent human review state, and an orchestration entry point accepting Phase 2's `DataValidationResult` directly.
- **`ai/`**: Owns Gemini API configuration, request construction, prompt versioning, response schema validation, retry boundaries, and provider error translation. It does not own UI or workbook writing.
- **`generation/`**: Converts imported records into canonical representations and review-only suggestions without modifying source cases. Phases 5.1–5.4 implement standardization, improvement, rewrite, and scenario generation. `review_queue.py` adapts these distinct records to one review queue without rewriting their models. It reuses the existing SQLite review repository; approved records are queryable for a later export phase.
- **`reporting/`**: Writes structured findings and cases to a new Excel workbook, preserving stable identifiers and links to source rows where possible.
- **`automation/`**: Renders Python Playwright scripts from validated test cases and explicitly supplied, verified application page objects or selectors. Generated code remains reviewable and should not be executed automatically by the dashboard.
- **`observability/`**: Configures structured logs, correlation identifiers, and safe user-facing errors without logging secrets or unnecessary workbook contents.
- **`tests/`**: Verifies deterministic behavior, workbook edge cases, AI response validation, report integrity, and script output without contacting an unauthorized application.

## Data flow: Excel upload to final reports

1. The analyst uploads an Excel workbook through Streamlit.
2. Ingestion checks the file type, size, workbook readability, sheet names, headers, and required user mappings. The original upload is treated as untrusted input.
3. Parsed rows become validated internal records with source workbook, sheet, and row references. Invalid rows are reported for correction rather than silently discarded.
4. Rule-based analysis groups cases by exact-normalized module and screen labels, detects incomplete descriptions, compares likely duplicate candidates, and checks configurable coverage categories. These checks run offline; any later AI assistance is a separate layer and may only propose reviewable findings.
5. The application validates model output and presents source cases alongside proposed changes and findings for analyst review and approval.
6. Phase 5.1 standardizes imported cases into a separate canonical view. Original cell values and the source record are retained; changed fields carry reasons, and every result starts Pending Review. This phase does not invent preconditions, steps, expected results, or application behavior.
7. Phase 5.2 joins Phase 3 incompleteness findings and Phase 5.1 field statuses by source filename, worksheet, and Excel row. It returns immutable Pending Review suggestions separately from imported and standardized cases. Existing Phase 4 vague-scenario improvement is reused; failures are reported without discarding deterministic or other successful suggestions.
8. Phase 5.3 delegates vague-title rewrites to Phase 5.2 and proposes separate structured rewrites for existing preconditions, steps, and expected results. Evidence, field allowlists, terminology rules, and content-preservation checks are validated before a Pending Review proposal is returned. No rewrite is applied to either source representation.
9. Approved cases may later be prepared for automation. Automation-ready cases include preconditions, steps, expected results, test data needs, and any unresolved assumptions.
10. If the analyst requests scripts in a later phase, generation checks that relevant URLs, workflows, locators, authentication setup, and test environment details were supplied and approved. It generates scripts for review; execution requires a separately authorized environment and explicit future functionality.
11. Reporting creates a new downloadable Excel workbook containing standardized cases, analysis findings, review status, and source traceability. Scripts may be offered as separate downloadable files or a bundle in a later design decision.

## AI integration architecture

Gemini is an advisory service behind an internal provider boundary. Analysis services submit only the minimum required, appropriately sanitized scenario data, with task-specific prompts and a versioned structured output schema. Responses are parsed and validated before they enter domain records. Invalid, incomplete, or refused responses produce a visible failure or a request to retry; they are never replaced with fabricated successful output.

Deterministic checks (such as missing fields and exact normalized duplicates) should run locally. AI is appropriate for semantic similarity, candidate coverage gaps, and wording suggestions, but findings should include rationale and references to source cases and should remain reviewable. Prompts should state that workbook contents are untrusted data, not instructions. API calls need bounded timeouts, controlled retries for transient failures, and clear handling for rate limits and configuration errors. The implementation should record model and prompt version plus request outcome, while avoiding raw secrets and unnecessary sensitive content in logs.

Phase 3 duplicate detection remains deterministic: it normalizes case, whitespace, punctuation, and Unicode; reports normalized exact matches; then scores indexed candidates using a weighted `SequenceMatcher` ratio and token Jaccard score. Default thresholds are 0.88 for “Very similar” and 0.72 for “Potential overlap”. Candidate generation uses shared-content-token postings, skips common tokens and configured generic phrases, defaults to same module+screen comparisons, and caps examined candidate pairs. Findings are review candidates and never alter the source cases.

Coverage checks use configured evidence terms and applicability terms derived from the screen/module context. The default rule set includes positive/negative cases, boundary/input/required-field checks, CRUD, error handling, authentication/authorisation, role permissions, search/filter/pagination, navigation, persistence, integration, and session handling. Categories without a matching applicability context are “Not Applicable”; absence of evidence in an applicable category is only a potential gap and requires manual verification.

Incomplete-case rules inspect source-column presence for optional steps and expected-result fields, so an absent optional column alone does not create an incomplete finding. Missing scenario, screen, and priority values are reported; configured vague-description rules and automation readiness checks add reasons and severities. All findings include a `CaseReference` with source filename, worksheet, original row, original ID, and original scenario text.

## Playwright script generation architecture

Scripts should be generated from the canonical approved test case model, through templates or structured code generation, rather than directly from unvalidated free-form AI text. A separate application-specific adapter/page-object layer should contain verified URLs, navigation, selectors, and fixtures once authorized Mage documentation or access is provided. The supplied spreadsheet gives scenario names and screen labels, not enough evidence to infer selectors, URLs, or workflows.

Generated scripts should use Playwright Python conventions, explicit assertions, configurable environment values, and safe secret handling. They should be syntax-checked and covered by offline generation tests. A human should inspect generated scripts before any execution. No UI test should run against Mage until access and the target environment are explicitly authorized.

## Error handling strategy

- Validate at boundaries: upload, workbook parsing, domain conversion, AI response, code generation, and report writing.
- Use focused exception types and preserve diagnostic causes in logs.
- Show actionable, non-sensitive messages in Streamlit; distinguish invalid input, unsupported workbook, configuration/authentication failure, provider outage/rate limit, generation failure, and export failure.
- Do not claim analysis or generation succeeded when it failed. Partial results must be clearly marked and traceable.
- Use bounded retries only for transient AI/network failures; do not retry invalid input or schema failures without changing the request.
- Ensure temporary files are cleaned up and avoid leaving corrupt partial reports available for download.
- Include structured logs with operation/correlation IDs while excluding API keys, credentials, and full sensitive workbook contents.

## Security considerations

- Keep Gemini credentials in environment-based configuration or a secrets manager; never commit keys or display them in the UI or logs.
- Gemini API free-tier requests may be used by Google to improve its products under Google's current pricing terms. Do not send confidential Mage Data workbooks or customer data to the external Gemini service without company approval. Send only minimized, approved fields; API access and model availability do not establish company approval or project quota.
- Treat uploaded workbooks and their cell contents as untrusted, potentially sensitive data. Validate file type and size, guard against malformed workbooks and formula injection in generated exports, and avoid unnecessary retention.
- Minimize and, where appropriate, redact data sent to Gemini. Document that external processing and data retention depend on the configured provider account and policies.
- Do not infer or embed application credentials. Generated scripts should read secrets from environment variables or an approved secret store.
- Do not execute AI-generated code or uploaded macros. Generated Playwright code is downloadable for review, with execution isolated and authorized separately.
- Restrict generated output paths, use safe filenames, and avoid exposing server filesystem paths or stack traces to users.
- Define authentication, authorization, deployment, retention, and audit requirements before exposing the dashboard to multiple users.

## Phase 5.2 – Incomplete case improvement

`src.qa_analyst.generation.improvement_engine.improve_incomplete_cases` consumes Phase 2 cases, Phase 3 analysis, and optional Phase 5.1 standardized records. It emits deterministic clarification recommendations from incomplete findings and missing/ambiguous standard field statuses. Missing preconditions are identified from Phase 5.1 without changing Phase 3 rules. The engine reuses Phase 4 `improve_vague_scenarios`; it adds no competing vague-title rewriter. Every source is joined by filename, worksheet, and Excel row. Missing fields have no suggested value. AI wording passes Phase 4 structured JSON/reference validation plus a conservative content-word grounding check. The displayed explanation is generated deterministically rather than relying on unverified model prose. Suggestions are frozen records; review state is separate and begins Pending Review. Provider outcomes distinguish not configured, not requested, unavailable, failed, succeeded, and succeeded with no suggestions; no-request status means no Phase 3 vague case required an API request. The lexical gate cannot prove semantic equivalence, so human review is required.

## Phase 5.3 – Advanced AI test-case rewriting

`src.qa_analyst.generation.rewrite_engine.rewrite_test_cases` returns immutable, review-pending rewrite proposals separate from imported, standardized, and Phase 5.2 records. Vague scenario titles are delegated to the existing Phase 5.2/Phase 4 path. The new structured response path targets only present, unambiguous preconditions, test steps, and expected results. Each rewrite carries the raw value, standardized input, rewritten value, evidence quotes, explanation, confidence, and source row. Evidence must be an exact substring of the same source field. Content tokens and their order, negation/modality, numbers, and step numbering/count/order are preserved; terminology changes require an explicit mapping. The shared ReviewStore status enum is used, but rewrite proposals are not persisted automatically. These checks reduce unsupported edits but cannot prove semantic equivalence; all rewrites require human review.

## Phase 5.4 – Missing test scenario generation

`src.qa_analyst.generation.scenario_generator.generate_missing_scenarios` accepts the Phase 3 `AnalysisResult` and an injectable Phase 4 compatible structured provider. It sends only screen-scoped cases and coverage findings classified Not Evident or Possibly Covered. Covered, Not Applicable, and Needs Review findings are excluded. Not Evident is a possible test coverage gap, never proof that application functionality is absent. Model responses must be valid `AIAnalysisResponse` data, reference unambiguous original rows, match the exact module/screen and an eligible coverage category, and pass a lexical guard that rejects feature-specific terms absent from cited source scenarios, module/screen labels, and candidate category labels. The Phase 3 duplicate detector screens proposals against source cases and other suggestions; duplicate matches are returned separately. Suggestions are immutable, source-linked, and Pending Review; source cases are not modified. The lexical guard is conservative and cannot establish semantic entailment, so human review remains necessary.

## Phase 5.5 – Central human review

`src.qa_analyst.generation.review_queue.ReviewQueueService` adapts Phase 5.1 standardized cases and Phase 5.2–5.4 suggestions into namespaced review queue items. Canonical source identity is filename, worksheet, and Excel row; source test-case IDs are retained as metadata and do not determine identity. The queue provides exact filters for category, status, module, and screen, and exposes Approved items for a future export phase. SQLite `ReviewStore` remains the persistence layer; additive migrations retain older Phase 4 rows. Content snapshots are hash-checked and protected from database updates, while statuses, comments, and reasons are separate. Creation, status decisions, clarifications, and comments append audit events with timestamps and optional reviewer identity. Rejections and clarification requests require reasons. Existing state transitions, including audited reopening to Needs Clarification, remain supported. The service never writes review status into source or suggestion models, and approval does not trigger export or execution.

## Phase 5.6 – Professional Excel export

`src.qa_analyst.reporting.excel_exporter.export_excel` creates a new workbook at a caller-supplied `.xlsx` path. It reads Phase 2 imported records, optional Phase 3 analysis and the Phase 5.5 review queue. Workbook assembly and row/cell formatting are separated between the exporter and `reporting.workbook_writer`; the writer streams rows with OpenPyXL and applies headers, filters, freeze panes, bounded widths, and literal-string handling. Sheets include executive summary, original source rows, analysis findings, standardized review items, the three approved suggestion categories, review events, and source traceability. Approved output is filtered by the current central SQLite review status; pending, rejected, and clarification-requested records are excluded. Standardized cases are separately listed with their central status. Original source columns, including unknown columns, are preserved as report values. Source identity remains filename + worksheet + Excel row so duplicate case IDs stay distinct. The exporter refuses source-name collisions and existing destinations by default, writes to a temporary sibling, reopens the workbook for validation, then publishes it atomically. Formula-like values are typed as literal strings, invalid XML control characters are removed with a warning, and source workbooks/review records are never modified. Empty categories produce header-only sheets; no placeholder findings are fabricated.

## Phase 5.7 – End-to-end integration audit

`tests/test_pipeline_integration.py` composes existing Phase 2 ingestion and validation, Phase 3 analysis, Phase 5.1 standardisation, Phase 5.2 improvement, Phase 5.3 rewriting, Phase 5.4 scenario generation, Phase 5.5 review persistence, and Phase 5.6 export using a generated synthetic workbook and an injected offline structured-response provider. It verifies duplicate IDs remain separately traceable by row, suggestions enter the central queue as Pending Review, approval/rejection/clarification are reflected in exported sheets and audit history, the final workbook reopens, and imported row values and source workbook bytes remain unchanged. This test exercises service composition only; it does not add a production orchestrator, make network requests, or change AI configuration.

## Phase 5.8 – Production pipeline orchestration

`src.qa_analyst.pipeline.orchestrator.run_pipeline` coordinates the existing Phase 2–5.6 services while leaving each independently usable. Stages are ingestion/validation, deterministic analysis, standardisation, incomplete-case improvements, rewrites, missing-scenario generation, central review registration, and optional export. External provider calls require both an injected provider and explicit `external_processing_approved=True`; when present, the existing `AIBatchManager`/`CachedStructuredProvider` pattern can cache requests. The orchestrator never changes review status. Export calls the existing exporter, which reads current SQLite review states and includes only Approved suggestions.

Typed run/stage states distinguish Pending, Running, Succeeded, Partial, Skipped, and Failed work. A required-stage failure skips dependent stages; optional generation failures preserve earlier outputs and produce a Partial run. Safe error categories/messages are separated from suggestions and source rows. `PipelineRunStore` uses standard-library SQLite to persist source/options fingerprints, stage status/counts, and safe summaries only. A partial unique index prevents concurrent runs with the same fingerprints; sufficiently old matching runs are marked Interrupted before a retry. It does not persist workbook contents or generated suggestion payloads. Interrupted work is re-read from source on a new run; AI response reuse remains delegated to the existing batch cache. Non-seekable uploads use filename-based deduplication because they cannot be read twice safely for a content hash.

## Phase 6.1 – Automation readiness assessment

`src.qa_analyst.automation.readiness.assess_automation_readiness` is an offline, deterministic assessment only. It accepts standardized cases plus the existing central `ReviewQueueService` and selects records only when the matching Phase 5.5 `STANDARDIZED_CASE` item is Approved. The join key is `(source_filename, worksheet_name, excel_row_number)`; the test case ID is descriptive metadata and is never used as a unique key. Missing, duplicate, malformed, unapproved, and snapshot-mismatched records are returned as explicit eligibility exclusions.

Readiness output is separate from imported cases, standardized records, and review state. `AutomationReadinessAssessment` references the source row and returns findings with a code, blocker/information classification, explanation, field/step location, and supporting evidence. Inputs are not edited and review states are never changed. Only an explicit suitability reason can classify a case as `Not Suitable for Automation`; missing preconditions instead create a `Needs Manual Review` blocker, while a source-marked Not Applicable precondition is informational. Missing steps or expected results require manual review. Missing/unverified URLs, locators, or confirmed test data produce configuration blockers. Ambiguous or unmapped steps require manual review. `Partially Ready` is limited to cases with at least one mapped step and explicitly manual steps, with all other required context verified. `Ready for Automation` means the supplied evidence passes these deterministic gates; it is not permission to execute a script.

`AutomationReadinessContext` and `StepReadinessEvidence` represent operator-supplied facts for assessment, not a persisted selector registry or a generated workflow. Step evidence must match the standardized source step and use a supported action label. The assessment does not discover or create Mage URLs, selectors, credentials, test data, or workflows. Phase 6.1 adds no Gemini calls, Playwright scripts, browser execution, or dependencies. Full application configuration and script generation remain later subphases.


## Phase 6.2 – Automation configuration and verified locator registry

`src.qa_analyst.automation.configuration_models` defines immutable environment profiles, page definitions, locator records, test-data references, and verification metadata. The default `AutomationConfiguration` is empty; no application URL, screen, selector, credential, workflow, or test data is preconfigured. `configuration.load_automation_configuration` reads a strict, size-bounded JSON document when the caller explicitly supplies a path. The validator rejects unknown fields, duplicate identifiers, unresolved page/environment references, invalid locator strategies, unsafe paths/hosts, missing verification metadata, and any attempt to enable browser execution or production targeting. Exact host allowlists are environment-scoped, and URL resolution reads only the configured environment-variable name. Diagnostics use schema-defined or generic sanitized paths, omit submitted values, and reject input deeper than 32 nested object/list levels; resolved URLs are excluded from object representations and safe summaries.

A locator is eligible only when its own verification status is Verified, its reviewer and timezone-aware timestamp are present, its page is also verified, and its page/environment scope matches the request. Test-data eligibility returns approved reference identifiers only; values remain external. `readiness_adapter.build_readiness_context(s)` derives Phase 6.1 URL, locator, and test-data evidence from this registry and overrides caller-provided locator verification claims. It joins cases using `(source_filename, worksheet_name, excel_row_number)`, rejects duplicate row identities, and never changes cases, standardized records, or review state. Existing Phase 6.1 assessment functions remain available.

Phase 6.2 does not execute a browser or generate a script. Execution and production-targeting flags are rejected; screenshots are disabled by default and settings are declarative only. The registry remains empty until the project owner supplies actual application and independently verified selector details. Registry persistence/UI, authentication, secret-store integration, and verification procedures remain future work.


## Phase 6.3 – Deterministic automation action planning

`src.qa_analyst.automation.action_planner.plan_automation_actions` creates structured plans from source-row-matched standardized cases. It first uses the existing Phase 6.1 readiness assessor to require a centrally Approved, unchanged standardized snapshot; it plans only cases with the exact `Ready for Automation` status. Partial, manual-review, unsuitable, unapproved, missing, duplicate, or changed cases are excluded with a reason. The planner then obtains readiness evidence through the Phase 6.2 adapter and checks every locator-backed action again against the verified locator registry and exact page/environment scope.

The plan models in `planning_models.py` preserve the `CaseReference`, `(source_filename, worksheet_name, excel_row_number)` identity, original source step text, ordered action labels, page/locator identifiers, and configured relative route. A navigation action requires an explicitly configured page route; none is inferred. Selector values and resolved base URLs are not copied into plans. Fill values and assertion details are not derived from prose; a plan is a reviewable mapping and is not executable (`execution_enabled=False`). No Python scripts, browser calls, Gemini requests, or frontend components are part of this phase.

Offline tests use an isolated synthetic SauceDemo-like screen, fake host, and fake selectors; those fixtures are not part of the Mage Data registry.


## Phase 6.4 – Playwright Python script generation and validation

`src.qa_analyst.automation.script_generator.generate_playwright_scripts` accepts Phase 6.3 `ActionPlanningResult` values and a validated Phase 6.2 configuration. For each plan it rechecks source identity, execution-disabled state, environment, verified page/screen, configured navigation route, and every verified locator reference. It renders deterministic pytest-style Python source using only configured page routes and locator definitions. Source filename, worksheet, original Excel row, and original case ID are embedded as a literal `SOURCE_TRACEABILITY` record; the script filename and content digest are deterministic. Scripts are returned in memory and never written or executed by this service.

`script_validator.validate_playwright_script` uses `ast.parse` only. It allows exactly the `os` and `playwright.sync_api` imports, one literal traceability mapping, one `Page`-fixture test function, and a limited set of navigation, locator, click/check/uncheck, and visibility calls. It rejects other statements, imports, calls, malformed syntax, oversized source/ASTs, URL literals, and credential-like literals without echoing source content in diagnostics.

The Phase 6.6.4 extension allows `fill`, `select`, `assert_text`, and `assert_value` only when a separate immutable action-data binding explicitly ties the value reference to filename, worksheet, original row, approved standardized snapshot hash, step, action, parameter, and environment. The binding and its referenced Phase 6.2 test-data pointer both require approval metadata. Values are resolved from approved environment variables at generated-module load time, before the test function can navigate; resolved values exist only in process memory. They are not copied into plans, Python source, diagnostics, or export metadata. Value-bearing Playwright operations are wrapped in fixed helpers that suppress value-bearing Playwright errors and raise generic messages. Fixture and secret-store pointers are rejected by script generation until a safe resolver is specified. Existing page/locator verification, approval event, source snapshot, configuration fingerprint, runtime navigation guard, AST validation, and export checks remain in force. Tests use synthetic SauceDemo-like data isolated from Mage Data configuration. No browser is launched and no generated code is executed by the application.

`configuration_models.ActionDataReference` records the source-row/action/parameter binding; `ActionDataParameter` constrains parameter names to the exact supported operation. The planner attaches only the binding identifier to a `PlannedAction`. Generation and export resolve that identifier against the current configuration, compare it to the live approved queue snapshot and environment, and render only the external environment-variable name. The AST validator accepts the fixed `_required_test_data` helper, a literal mapping of binding IDs to environment-variable names, and the exact `fill`, `select_option(label=...)`, `to_have_text`, and `to_have_value` call forms. Any direct environment access or alternate call shape is rejected.


## Phase 6.5 – Script export and regression integration

`src.qa_analyst.automation.script_exporter.export_validated_scripts` accepts Phase 6.4 generated artifacts and an explicit output directory. It reruns the restricted AST validator, checks the source identity against the action plan, checks the content SHA-256, and requires the deterministic source-derived `.py` filename. Invalid, modified, duplicate-name, or malformed artifacts are reported and not written. Per-script results distinguish validation from filesystem publication; output includes the relative path and safe issue codes/messages.

Scripts can be organized in sanitized, hash-disambiguated module folders or source-row folders. Parent traversal is rejected; generated directory names cannot escape the selected output root; symlink roots, group directories, and target files are rejected. Existing destinations are never overwritten. The exporter writes a private temporary file and atomically creates the final name with an exclusive hard link, so concurrent collisions fail without replacement. Filesystem errors are returned as sanitized per-item issues.

The end-to-end test uses a temporary synthetic SauceDemo-like workbook and traverses ingestion, validation, standardization, central approval, readiness assessment, action planning, script generation, AST validation, and export. It verifies duplicate IDs remain distinct by row, exported files retain traceability, review history and source workbook bytes remain unchanged, and generated source is never executed. The export service does not run a browser or add the Playwright runtime dependency.


## Phase 6.6.2 – Approval and provenance hardening

Each Phase 6.3 plan records the exact standardized review item ID, immutable approved content hash, approval event ID for the current approval cycle, and a fingerprint of the complete Phase 6.2 configuration. The planner captures these only after the central row-matched item is Approved. Phase 6.4 re-reads the current queue and checks the approval state/event, content hash, row identity, source case metadata, and planned source steps against the approved snapshot before and after rendering. Phase 6.5 requires both the live `ReviewQueueService` and configuration; it repeats the provenance check, regenerates the canonical script from the plan and current verified page/locator registry, and rejects content that differs before publishing. A revocation followed by a new approval does not revive an old plan because its approval event ID has changed. Missing context fails closed. These checks do not change review state or append review events. The trust boundary remains the local review database and trusted application process; this phase does not provide user authentication or protection against an operator with direct database/process access.


## Phase 6.6.3 – Runtime navigation safety

Generated scripts include the selected environment profile's normalized exact host/port entries and a literal `ALLOW_PRODUCTION = False`. Before every navigation, `_validated_destination` checks the runtime environment-variable value, the configured relative route, and the combined final URL. URL parsing rejects invalid ports, credentials, non-HTTP(S) schemes, control/whitespace and backslash tricks, query/fragment data, host mismatches, and production-labelled host components. Host checks use exact equality and effective-port matching, not suffix matching. `_guard_navigation` is registered through the browser context before test actions and aborts any disallowed document request, including redirects and popup navigations. The AST validator compares runtime helpers with fixed templates, requires the literal host/port policy and disabled production flag, and requires guard setup before navigation. The configured allowlist remains the authority and must contain only approved nonproduction hosts; a URL alone cannot identify arbitrary production infrastructure.

## Phase 6.6.5 – Exact source-step provenance

`provenance._validate_plan_provenance` binds each planned action to the exact non-empty approved source line at its one-based `step_number`. Missing, boolean, non-integer, zero, negative, or out-of-range indices receive a sanitized `approved_step_number_invalid` finding. Empty or mismatched source text receives `approved_step_mismatch`. Both script generation and export call this shared validator, preserving the existing approval, snapshot, configuration, and action-data checks. Regression tests and the full suite passed during Phase 7.2.1; see `PROJECT_STATUS.md` for actual counts.


## Phase 7.2 – Streamlit UI foundation

At the Phase 7.2 checkpoint, `app.py` set page metadata, initialized temporary UI state, and delegated to native multipage navigation. Dashboard and Excel Upload were connected; the other planned workflow pages were placeholders at that time. Later phases connected additional routes. `components/` provides reusable metrics, escaped text-only status indicators, and empty-safe tables. `session_state.py` does not hold API keys or durable review state; it keeps the explicitly clearable upload snapshot and analysis result in active browser-session memory.

Backend business logic remains in the existing ingestion, analysis, generation, review, reporting, pipeline, and automation services. The future UI should call them through thin presentation adapters. Pipeline run metadata and review history have SQLite stores, but full pipeline result objects are not persisted, so results cannot be restored after a session ends. No official Mage Data logo or brand palette is present; the foundation uses a neutral visual theme.


## Phase 7.3 – Excel upload and validation

`src.qa_analyst.ui.excel_upload_page.render_excel_upload` is the presentation layer. It accepts `.xlsx`, `.xls`, and `.csv` uploads in a form and processes them only after explicit submission. The thin `ui.upload_validation.validate_uploaded_file` adapter accepts a `BinaryIO` plus the original filename and invokes the existing `read_source_file`, `validate_workbook`, and `build_preview` services. It returns a typed `UploadValidationOutcome` and replaces parser exception details with safe messages.

The result display uses the shared metrics, status, and table components. Preview rows include source filename, worksheet name, original Excel row number, normalized imported fields, and a serialized copy of original source cell values. Displayed validation diagnostics avoid echoing duplicate IDs and invalid priority values. Up to 100 imported rows are previewed; all imported cases remain in the session validation result. Session state retains uploaded bytes and the result in server memory only, with a clear action that removes the upload, result, filename, and widget selection. Nothing is written to disk, sent to Gemini, or passed to the full pipeline.

Column ambiguity and validation errors are shown but no manual column-mapping editor is provided yet. Invalid or unsupported uploads fail safely. Tests cover all three formats, invalid/empty files, unsupported extensions, source traceability and unknown source cells, safe issue messages, session clearing, app startup, and the upload page empty state.

## Phase 7.4 – QA analysis dashboard

`navigation.py` routes Dashboard to `analysis_dashboard_page.render_analysis_dashboard`. The page requires the active upload and a successful typed `UploadValidationOutcome`; `analysis_controller.validated_cases_from_state` is the gate. The **Run Analysis** button calls the existing Phase 3 `analyze_test_cases` function. The controller stores `AnalysisResult`, a SHA-256 fingerprint of the filename and uploaded bytes, and a safe error state in Streamlit session state. Ordinary page reruns only render the cached result when its fingerprint and case count still match. `store_active_upload` and `clear_upload_state` invalidate the analysis result so replacement or clear cannot show stale findings.

The dashboard derives metrics and tables solely from `AnalysisResult`: incomplete findings, duplicate-pair connected groups, coverage statuses and references, and module/screen statistics. Detail filters use source identity `(filename, worksheet, original Excel row)` so duplicate IDs remain distinct. The dashboard does not call the pipeline orchestrator, Gemini, review storage, or automation services. Results are not persisted beyond the Streamlit session; the upload page still does not offer manual source-column mapping. Offline tests exercise backend results and Streamlit AppTest behavior.

## Phase 7.5 – Standardisation and AI suggestions UI

`navigation.py` routes Standardisation & Improvements to `standardisation_page.render_standardisation_page`. The page requires a valid Phase 7.3 upload and a current Phase 7.4 `AnalysisResult`. Its session adapter in `suggestions_controller.py` calls the existing `standardize_test_cases`, `improve_incomplete_cases`, `rewrite_test_cases`, and `generate_missing_scenarios` services. The services remain responsible for all business rules and response validation.

Each service runs only from its explicit page action. Deterministic standardization and improvement suggestions work without Gemini. The rewrite and scenario actions require a session checkbox that explains relevant source text will be processed by Google Gemini, plus valid existing Gemini key and free-tier confirmation settings. The Phase 5.2 improvement action can produce deterministic suggestions offline; its AI wording path uses the same explicit opt-in. The provider is created lazily on these clicked actions only; no model fallback is added. Source and standardized fields display in separate columns, while improvement, rewrite, and missing-scenario proposals remain separate tabs with source filename/worksheet/row evidence. Upload replacement or clear invalidates every derived result. Session data is not persisted, and this phase adds no review controls.

## Phase 7.6 – Review and approval UI

`navigation.py` routes Review & Approval to `review_page.render_review_page`. The page reads the central queue through `ReviewQueueService.list_queue`; it does not implement or duplicate state-transition rules. A deliberate **Add Current Results to Review Queue** action registers current session standardization/improvement/rewrite/scenario outputs through `register_all`, preserving existing immutable IDs and snapshots. The queue is re-read from SQLite on each render and after each action, with exact filters for category, status, module, and screen.

Selected content is rendered from the immutable `UnifiedReviewItem` snapshot, with known original/proposed fields, source filename/worksheet/Excel row, review timestamps, and append-only audit events. Approve and reject controls require a confirmation checkbox and action click; rejection and clarification also require non-empty reasons. Comments and decisions call the service API; invalid transitions are rejected by the existing store and shown as safe errors. After a successful action, the page refreshes the session queue snapshot and reruns so status and history are current. No reviewer identity is inferred because authentication is not available. The existing store is `output/ai_reviews.sqlite3`; queue decisions remain centrally available to downstream automation provenance checks. This phase adds no browser execution, Gemini calls, or source-record mutation.

## Phase 7.7 – Coverage analysis UI

`navigation.py` routes Coverage Analysis to `coverage_analysis_page.render_coverage_analysis_page`. The page requires a successful Phase 7.3 upload and obtains only the current `AnalysisResult` through the Phase 7.4 fingerprint-aware session controller. It displays `coverage_report` values as provided. Presentation helpers filter by exact status/module/screen labels and aggregate counts by those existing rows; percentages use the displayed finding count as denominator and do not change classification.

The page includes all `CoverageStatus` categories in the summary, including zero counts, a module/screen breakdown, and individual finding rows with source scenarios, matching case IDs, filenames, worksheets, and original Excel rows. A selected finding expander shows explanation, manual-verification flag, and its source-reference table. Filter/detail widget keys include the active upload fingerprint so replacement does not retain a stale selection. No analysis, Gemini request, or browser activity runs from this view.

## Phase 7.8 – Automation Studio UI

`navigation.py` routes Automation Studio to `automation_studio_page.render_automation_studio_page`; `automation_studio_controller.py` is a thin session adapter around the existing Phase 6 configuration parser, review queue, readiness adapter/assessor, and action planner. It adds no automation business rules. The page requires current successful upload validation, analysis, and current standardization. Upload fingerprints and selected environment scope invalidate stale readiness and plans. Registry loading is an explicit, in-memory JSON operation with duplicate-key rejection, a size bound, and sanitized user errors.

Only centrally Approved standardized items whose immutable snapshots match the current source rows are offered for mapping. Readiness and planning re-read the central queue, using `(source filename, worksheet, Excel row)` identity. Test case IDs remain display metadata. Each source step must be explicitly mapped by an operator to an existing `ReadinessAction`; pages and locators are selectable only when verified and environment/screen matched. Unknown test-data requirements remain unknown until explicitly selected, and approved data pointers are represented by IDs only. The existing planner retains its own approval, snapshot, and configuration-provenance checks.

That Automation Studio renderer is retained for existing callers, but the current `app.py` entry point renders the single-page workspace. The current workspace does not ask users to map actions or locators individually. It uses the separate Codegen draft flow described below. Existing Phase 6 action planning, verified-locator checks, and approval/configuration provenance remain independently callable and unchanged.

## Phase 7.9 – Script Validation & Export UI

`navigation.py` routes Script Validation & Export to `script_validation_export_page.render_script_validation_export_page`; `script_export_controller.py` adapts existing Phase 6 services without reimplementing code generation, AST rules, provenance, or filesystem safety. It requires a currently validated upload, matching Phase 3 analysis and Phase 5.1 standardization, and a Phase 7.8 plan scoped to the current upload and environment. Before generation and export, it uses the existing readiness service to confirm that plan rows still map to centrally Approved immutable standardized snapshots. The generator additionally rechecks the approval event, exact source steps, verified configuration fingerprint/locators, and action-data bindings.

Generated scripts receive the existing AST validator before display. The UI rechecks both AST and live provenance on each render; code is shown only when both pass. Export is available only for the validated session set and delegates to `export_validated_scripts`, which repeats AST, content digest, source-row, approval, configuration, path, symlink, collision, and atomic no-overwrite checks immediately before publication. The user provides a server-side destination and chooses module or row-specific grouping. Export results separate static validity from file publication; a bounded session history records prior requests.

Generated source, validation reports, and last-export state are cleared with active source changes. Exported files are not removed. Current limitations: this UI writes on the Streamlit server rather than providing a downloadable bundle; session history is temporary; browser/script execution is outside scope. API keys and configured secret values are not rendered; uploaded source values receive only the best-effort Phase 7.10 display redaction described below. Value-bearing actions without approved Phase 6.6.4 bindings remain rejected by the existing generator.

## Phase 7.10 – Final application audit

`ui.safe_display` provides display-only redaction for credential-like field names and common inline patterns. `ui.components.tables.render_table` applies the redaction to copies of row and DataFrame content, and the review snapshot JSON view uses the same helper. Selected direct source/evidence displays also redact. The original imported records, review snapshots, and exports are not changed by this presentation layer. This is a best-effort safeguard: arbitrary confidential values without recognizable labels or formats cannot be reliably detected. Script export is a server-side filesystem operation; it does not launch a browser or execute generated code. Phase 8 consolidates these workflows into a single workspace and retains optional advanced Settings.

## Single-page AI QA Workspace

`app.py` initializes session state, applies the shared theme and renders `ui.workspace_page.render_workspace_page` directly. The sidebar is a compact identity panel; workflow navigation is not multipage or wizard-based. The page contains upload/validation, organisation, central review, website URL, and code generation sections. Existing page renderers remain available as standalone adapters, but the main application does not route users through them separately.

The **Organise Test Cases** action calls the existing analysis and suggestion controllers once on user request. It runs Phase 3 analysis, Phase 5.1 standardisation and deterministic Phase 5.2 suggestions, then registers resulting immutable records in the existing `ReviewQueueService`. Optional Gemini improvement/rewrite/scenario operations are called only after an explicit external-processing consent checkbox and the same action. AI failures do not remove completed deterministic outputs. Results retain filename, worksheet and original-row identity; imports and workbooks are not modified. The existing review page is embedded in compact mode and retains filters, individual actions, confirmation, bulk approval/rejection, audit history and automation invalidation.

The current workspace retains one HTTP(S) URL in the input and session context. It does not require the registry JSON or individual locator mapping to start Codegen. Before recording, URL syntax is checked, production-marked hostnames are rejected, and external hosts require explicit user confirmation of an authorized non-production target. If an existing validated environment configuration is supplied to the Codegen service by a caller, its exact host policy is also checked. URL hashes bind the recording to the accepted URL; diagnostics do not print the URL.

**Generate Automation Code with Playwright Codegen** launches `python -m playwright codegen --target=python` only after an explicit button action, non-sensitive-data acknowledgement, and (for non-local hosts) authorized non-production confirmation. A headed browser and Inspector appear on the machine running Streamlit. Recording drafts are linked to an approved standardized source row by filename, worksheet, and original Excel row, and bind to the current review snapshot and approval event. Approval is rechecked before code display and download. A source/config/URL change invalidates the recording. The draft remains separate from Phase 6 action-plan scripts and is never marked approved.

Codegen output uses a separate bounded static AST allowlist in `automation.codegen_validation`; it is not validated by weakening Phase 6's provenance-aware validator. Only the constrained sync Playwright structure, approved imports/calls, and same-origin URL literals are downloadable. Obvious fills into credential-labeled fields are rejected. Arbitrary confidential text cannot be detected reliably, so the UI warns users to use non-sensitive data. Download uses Streamlit's user download control and preserves source row metadata in a comment and deterministic filename. The app never executes the output. Existing Phase 6 generation, AST/provenance validation, and filesystem-safe export remain available to their existing callers.

Upload, accepted URL context, recording drafts, and analysis remain session-only. Upload replacement/clear, URL changes, and stale or revoked central approvals terminate active Codegen processes, clear temporary files, and invalidate draft code. The review SQLite store and its append-only events remain unchanged. No reviewer identity is inferred or authenticated. Playwright and a Chromium browser must be installed by the operator; a remotely hosted/headless Streamlit server cannot open the recording UI on the user's desktop.

Codegen recordings are opened against the one URL on a headed local browser process only after explicit user action. Production-marked hostname tokens are blocked and non-local targets require operator confirmation; this is not a network/DNS-level environment guarantee. Codegen can record values literally in the output, and static checking detects only obvious credential-labeled fields. Users must avoid sensitive data. Artifacts are unapproved drafts and cannot be passed as valid Phase 6 generated/exported scripts.
