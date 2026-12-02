## Three-step Playwright Codegen workflow

- Replaced the main workspace's repeated per-case locator mapping with a three-step upload/organise → saved URL → Codegen recording flow.
- Added a local Python Codegen controller using an explicit, no-shell subprocess invocation, private temporary output, lifecycle cleanup, and current review-snapshot/approval-event binding to one source row.
- Added non-production target confirmation, production-marker blocking, non-sensitive-data acknowledgement, same-origin static AST validation, source traceability, and draft download. Codegen drafts remain separate from Phase 6 approved script generation/export.
- Added Playwright for Python as a dependency; Chromium installation remains an explicit operator setup command. No live browser, website, Gemini, or script execution was used.
- Offline Codegen and UI tests cover URL/security policy, safe launch construction via a mocked subprocess, source association, approval revocation, AST checks, cleanup, and single-page controls.
- Verification: focused Codegen/workspace/navigation/automation/export tests passed (46); full offline suite passed (439); compile/import, `pip check`, and `git diff --check` passed.

## Shared website configuration and reviewed step mapping

- Reused the single session-scoped Website URL field across centrally approved cases, retaining HTTP(S) syntax checks and the configured exact host/port policy.
- Added deterministic source-wording action hints and grouped only exact-normalized module/screen/step matches, with source-row traceability for every grouped occurrence.
- Reused the existing verified page/locator registry and added safe display of reusable approved test-data reference IDs. No selector, route, URL, or data values are shown.
- Added human-reviewed bulk mapping approval bound to source, URL, configuration, and mapping signatures. Readiness is refreshed when those inputs change; invalid, stale, or unapproved mappings remain blockers.
- Added offline tests for shared mapping, source row grouping, suggestions, valid-only bulk approval, URL policy, and readiness refresh. No browser, Gemini request, or live website was used.
- Verification: focused workspace, automation and export UI tests passed (30); full regression suite passed (423); compile/import, `pip check`, and whitespace checks passed.

## Phase 8 – Unified AI QA Workspace UI

- Replaced ten separate primary sidebar workflow entries with one five-stage `AI QA Workspace`, plus optional Settings / Advanced Configuration and About destinations.
- Added a remembered step selector and progress indicator. The selected stage delegates to the existing upload, analysis/coverage, standardisation/suggestions, review, automation planning, or script validation/export page. Hidden stages are not rendered, avoiding automatic processing when users change workflow steps.
- Added shared optional automation configuration settings using the existing bounded JSON loader and validation. Missing configuration does not block analysis/review/coverage and does not infer website details or test data.
- Added confirmed bulk approval and rejection for visible pending standardized cases using the existing review service, with per-item audit events, fresh queue checks, immediate queue refresh, and downstream automation/script cache invalidation.
- Added AppTest coverage for the five-stage navigation, selected-stage rendering, minimal sidebar routes, Settings and About startup. Bulk review tests cover confirm/reason requirements, Select All, partial selection, duplicate IDs, pre-approved exclusion, per-item audit history, queue refresh, and stale automation/script invalidation.
- Verification checkpoint after bulk review: all UI tests passed (77); full suite passed (425).
- No backend workflow logic, Gemini settings, browser execution, generated-script execution, or dependencies changed.

## Phase 7.10 – Final End-to-End Application Audit

- Audited the Streamlit workflow, session-state invalidation, central approval/provenance checks, runtime host guards, AST validation, and safe script export. No confirmed approval or script-export bypass was found in the reviewed paths.
- Added display-only UI redaction for credential-like field names and common inline credential patterns in shared tables and review snapshot rendering; source records remain unchanged.
- Corrected README and project status statements that described implemented workflow pages as placeholders or marked completed phases as pending.
- Verification: 46 focused affected-page UI tests passed, 53 UI tests passed, and the full suite passed with 399 tests. Compile/import/dependency checks passed; an explicit trailing-whitespace scan found none. No Gemini calls, browsers, or generated scripts were executed.
- Limitation: display redaction cannot detect arbitrary confidential values without recognizable labels/patterns; script export writes on the Streamlit server and is not a multi-user download service.

## Phase 7.3 – Excel Upload & Validation UI

- Connected the Excel Upload navigation page to an explicit form submission. The file is not processed on ordinary Streamlit reruns.
- Added a thin adapter that passes the uploaded binary stream and original filename to `read_source_file`, `validate_workbook`, and `build_preview`; no backend logic was changed.
- Added filename/size, worksheet names, validation state/issues, test-case metrics, and a bounded imported-case preview with original row values and filename/worksheet/row traceability.
- Added safe invalid/unsupported/empty-file messages, in-memory session upload/result state, and a clear/reset action. Duplicate IDs and invalid priority values are not echoed in diagnostic text.
- Added offline tests for `.xlsx`, `.xls`, `.csv`, corrupt/empty/unsupported inputs, original row/cell preservation, diagnostic sanitization, session-state clearing, app startup, and the upload page empty state.
- Focused upload and ingestion tests: 33 passed. Full regression suite: 357 passed. Streamlit AppTest startup/empty-state checks passed. No dependencies were added; no Gemini, full pipeline, review, Playwright, or browser action was triggered.

## Phase 7.2.1 – Reconcile Phase 6.6.5 provenance fix

- Replaced set-membership checking with exact indexed comparison against the approved snapshot's non-empty source lines. The validator rejects missing/invalid indices, empty text, text from another step in the same case, and mismatched source text.
- Script generation and export both reuse `validate_plan_provenance`, so the same rejection occurs before rendering and before publication. Existing approval, snapshot, configuration fingerprint, and action-data checks remain intact.
- Added generation regressions for valid ordered references, same-case wrong-step text, missing/invalid indices, and empty text. Added export tampering regressions for wrong, empty, absent text and invalid/missing indices.
- Cause of the discrepancy: the current repository has no Git commits and the project files are untracked, so prior code history cannot be recovered. The checked-out validator contained the pre-fix membership check; the reported Phase 6.6.5 patch had not persisted in this workspace.
- Focused automation tests: 164 passed. Full pytest suite: 346 passed. Compile checks, shared/public import checks, and `pip check` passed. No scripts or browsers were executed and no Gemini requests were made.

## Phase 7.2 – Documentation reconciliation and Streamlit UI foundation

- Reconciled project status to include the user-reported Phase 6.6.5 completion and latest reported 340-test regression checkpoint. The historical Phase 6.6.4 checkpoint remains intact.
- Recorded the Phase 7.2 discovery that the previously reported source-step provenance fix was missing from the checkout; it was reconciled in Phase 7.2.1.
- Replaced the single-page foundation view with native Streamlit multipage navigation for the ten planned workflow areas, grouped in a professional sidebar.
- Added UI session-state helpers and shared metric, status, and empty-safe table components. Placeholder pages clearly state that they are not connected and show no fabricated results.
- Used a neutral Mage Data-inspired visual treatment without creating or claiming official brand assets. No API keys or secret values are rendered.
- No backend service, dependency, Gemini setting, browser behavior, or script execution was changed.

## Phase 6.6.5 – Exact Source-Step Provenance Fix (reported complete)

- The prior project checkpoint reported exact one-based source-step binding enforced during both generation and export, with regression tests for correct, mismatched, invalid-index, forged-export, and value-dependent action references.
- Latest reported full offline suite: 340 passing tests. This is a reported result and was not rerun during Phase 7.2.
- The positional check was absent from the checkout and was implemented and verified during Phase 7.2.1.

## Phase 6.6.4 – Traceable Action Data

- Added immutable action-data bindings tied to the exact standardized review snapshot, source file/sheet/row, step, action parameter, environment, and explicit approval metadata.
- Added safe runtime resolution for approved environment-variable test-data references and deterministic generation for `fill`, `select`, `assert_text`, and `assert_value`. Values never enter generated source, plan reprs, validation diagnostics, or export metadata.
- Extended strict configuration validation, planner binding checks, live approval/configuration provenance validation, canonical export revalidation, and AST allowlisting. Missing, duplicate, stale, unapproved, mismatched, cross-environment, and unsupported resolver references fail closed.
- Wrapped value-bearing Playwright operations in fixed AST-verified helpers that suppress original exceptions and return generic messages, avoiding expected/input value leakage through ordinary operation failures.
- Added offline synthetic tests for all four actions, source/approval mismatch, revoked approval, missing/unapproved values, parameter mismatch, secret non-embedding, configuration round-trip, AST rejection, and export revalidation. No browser or Gemini request was made and no dependency was added.
- Verification: 105 focused tests and 333 full-suite tests passed; compile check covered 92 Python files; public imports passed; `pip check` found no broken requirements.

## Phase 6.6.3 – Runtime Safety Hardening

- Generated scripts revalidate the runtime base URL and combined destination immediately before navigation against literal exact hostname/port entries from the verified environment configuration. Missing, malformed, credential-bearing, unsupported-scheme, wrong-host/port, production-marked and unsafe-route inputs fail before `page.goto`.
- Added a Playwright document-request route handler before actions so cross-host redirects are aborted before following them. Production targeting is a fixed `False` literal and production-marked environments/hosts are excluded.
- Extended the AST validator to require the fixed runtime URL validators, literal allowlist, disabled production flag, early redirect guard and guarded navigation data flow; attempts to remove or weaken those checks are rejected.
- Added offline synthetic tests for host/port behavior, environment changes after export, malformed URLs, schemes, credentials, host tricks, production markers, route manipulation, redirect destinations, AST tampering and valid export.
- Focused runtime/generation/export tests: 72 passed. Full regression suite: 317 passed. Compile check: 91 project Python files; public imports and `pip check` passed. No browser execution, Gemini calls or dependencies added.

## Phase 6.6.2 – Approval & Provenance Hardening

- Bound each action plan to its standardized review record ID, immutable snapshot hash, latest approval event ID, source-row metadata, and the configuration fingerprint captured during planning.
- Rechecked the live SQLite review queue before and after script generation and at export. Revoked, rejected, stale, reapproved-after-planning, mismatched-source, and changed-registry plans fail closed.
- Export now requires current review and configuration context, reruns approved-snapshot and verified locator/page/route checks, and compares the artifact with canonical source rendered from the plan before publication.
- Added offline tests for revocation, stale approval events, forged review references, changed snapshot metadata/source steps, changed or unverified locators, missing export context, and valid export.
- Focused Phase 6 tests: 56 passed. Full regression suite: 292 passed. Compile check: 89 project Python files; public imports and `pip check` passed. No Gemini calls or browser execution.

## Phase 6.6.1 – Configuration Security Hardening

- Replaced raw mapping-key diagnostic paths in recursive secret scanning with schema field names or generic placeholders; credential-like keys use a fixed `[credential-field]` segment.
- Added `MAX_CONFIGURATION_NESTING_DEPTH` (32) and structured `maximum_nesting_depth_exceeded` failures during input scanning and JSON decoding. Defensive `RecursionError` conversion preserves the existing `AutomationConfigurationError` format.
- Added offline regression tests for secret-like keys and values, excessive object and JSON-file nesting, and successful parsing of environment, page, locator, and test-data sections.
- Focused configuration tests: 38 passed. Full regression suite: 284 passed. Compile, public import, and dependency checks passed. No live Gemini calls or browser execution.

## Phase 6.5 – Script Export and Regression Integration

- Added export report models and `export_validated_scripts` with module or per-source-row folder layouts.
- Revalidated every generated artifact before writing, including AST restrictions, source identity, deterministic filename, disabled execution flag, and SHA-256 content integrity.
- Added safe path containment, parent-traversal and symlink rejection, duplicate filename reporting, existing-file preservation, and atomic exclusive publication. No export collision replaces an existing file.
- Added exporter unit tests and an end-to-end synthetic Excel test spanning ingestion, validation, standardization, central review approval, readiness, action planning, script generation, AST validation, and export. Source bytes/data and review state/history remain unchanged.
- No scripts were executed; no browser, Gemini, frontend, Mage Data configuration, or dependency was added. Baseline: 266 tests passed. Focused export/integration tests: 14 passed; full regression suite: 280 passed. Compile/import/dependency checks passed.

## Phase 6.4 – Playwright Python Script Generation and Validation

- Added typed generated-script, validation, and exclusion results with source-row traceability.
- Added deterministic generation from Phase 6.3 plans, resolving locator IDs only through the verified Phase 6.2 registry and routes only from the verified page configuration. Scripts are returned in memory with deterministic filenames and SHA-256 digests.
- Added AST-only validation: allowlisted imports and Playwright APIs, constrained module/function structure, literal traceability, input size/node limits, and rejection of unsafe APIs and URL/credential-like string literals. No script is imported or executed.
- Supported navigation, click, check, uncheck, and visibility assertions. Value-dependent actions are rejected until source-backed parameters are represented in action plans.
- Added offline synthetic SauceDemo-like tests for output determinism, all locator strategies, traceability, approval-plan compatibility, malformed/unsafe code, secrets, invalid routes/locators, and unsupported parameterized actions.
- No Gemini calls, browser execution, frontend, Mage Data configuration changes, or dependencies were added. Baseline: 241 tests passed. Focused Phase 6.4 tests: 25 passed; full regression suite: 266 passed. Compile/import/dependency checks passed.

## Phase 6.3 – Automation Action Planning

- Added immutable structured plan, planned-action, and exclusion models plus the deterministic `plan_automation_actions` service.
- Required central approval and the Phase 6.1 `Ready for Automation` classification; ineligible, duplicate-row, not-ready, and configuration-incomplete cases are excluded with explicit reasons.
- Reused the Phase 6.2 adapter and verified locator registry. Plans reference verified locator IDs and explicitly configured relative page routes; navigation without a configured route is excluded.
- Preserved original source-step text and source filename/worksheet/row traceability. Plans omit selector values and resolved URLs, infer no action parameters, and remain non-executable.
- Added nine offline tests using isolated synthetic SauceDemo-like test data. No Mage Data configuration, scripts, browser execution, Gemini calls, UI, or dependencies were added.
- Baseline: 232 passing tests. Final focused planner tests: 9 passed; full regression suite: 241 passed. Compile/import and dependency checks passed.

## Phase 6.2 – Automation Configuration & Verified Locator Registry

- Added immutable environment, page, locator, test-data reference, verification, screenshot-policy, and disabled execution models. The default registry is empty.
- Added strict JSON loading and validation for schema, duplicate identifiers, references, locator strategies, verification metadata, environment scope, exact host allowlists, safe paths, secret exposure, and disabled execution/production targeting.
- Added explicit environment resolution from named environment variables; sensitive URL values are excluded from errors, representations, and safe summaries. No API keys or credentials are stored.
- Added verified locator and approved test-data reference queries plus an adapter that derives Phase 6.1 readiness evidence from row-identity-matched cases and centrally verified configuration.
- Preserved the Phase 6.1 assessment interface. Added offline synthetic tests for configuration security, environment isolation, locator verification, and readiness integration. Focused tests: 50 passed; full regression suite: 232 passed; compile/import and dependency checks passed.
- No Mage Data details, live Gemini calls, browser execution, production configuration changes, or dependencies were added.

# Changelog

## Phase 6.1 – Automation Readiness Assessment

- Added typed readiness, source identity, eligibility, step evidence, and blocker models under `src/qa_analyst/automation/`.
- Added a deterministic assessor that reads centrally Approved standardized-case queue items and joins them by source filename, worksheet, and Excel row. Case IDs remain metadata only.
- Added explicit eligibility exclusions for pending/rejected records, missing or duplicate source identities, invalid references, and changes from the immutable approved snapshot.
- Added readiness classifications for Ready, Partially Ready, Needs Configuration, Not Suitable, and Needs Manual Review. Every blocker includes a code and explanation, with available source/configuration evidence.
- Missing preconditions require manual review rather than being treated as unsuitable; explicit Not Applicable values are informational. Not Suitable requires an explicit suitability reason.
- Added 16 offline tests covering all statuses, approval filtering, duplicate/missing IDs, missing fields, locator/URL/test-data configuration, ambiguous actions, traceability, approved snapshot integrity, and source/review preservation.
- No Gemini calls, Playwright dependency, scripts, browser execution, or production configuration changes.

## Phase 0 – Project Planning

- Reviewed the project objectives and supplied legacy QA scenario list.
- Documented the proposed modular architecture, responsibilities, data flow, AI and Playwright generation boundaries, error handling, and security considerations in `ARCHITECTURE.md`.
- Created `PROJECT_STATUS.md` with the current phase, pending implementation work, known decisions, and next recommended phase.
- No application code or dependencies were added.

## Phase 1 – Foundation

- Added the minimal Streamlit entry point, dependency constraints, environment example, ignore rules, setup README, centralized settings, and reusable standard logging.
- Added the architecture-aligned `src/qa_analyst/` package scaffold and configuration tests.
- Updated the architecture to explain the layout choice: domain modules live under `src/qa_analyst/`, while the requested `config/`, `utils/`, and `tests/` remain at the project root.
- No Gemini API calls, Excel processing, reporting, or Playwright functionality was implemented.

## Phase 2 – Excel Processing Engine

- Added a multi-sheet reader for `.xlsx`, `.xls`, and `.csv` sources with empty-sheet and per-sheet error reporting, duplicate-safe headers, blank-row handling, original row tracking, and large-file warnings.
- Added normalized column detection with common aliases, ambiguity suggestions, and manual mapping overrides.
- Added a structured imported test case model, deterministic validation, duplicate-ID checks, and dashboard-ready preview statistics.
- Added offline synthetic tests for workbook formats, parsing failures, multiple sheets, header variations, manual mappings, validation, and source traceability.
- Added `python-calamine` for legacy `.xls` input and `xlwt` solely to create offline `.xls` test fixtures. No uploaded source workbook is modified.

## Phase 3 – Test Case Analysis Engine

- Added exact-normalized module/screen grouping, statistics, ambiguity-safe lookups, and low-count screen flags.
- Added configurable incomplete-case findings with severity and reasons; optional fields are checked only when their source columns exist.
- Added duplicate candidate detection using normalized exact matching plus indexed candidate generation and weighted sequence/Jaccard similarity. Cross-screen matching is opt-in; no records are changed or removed.
- Added contextual, configurable coverage rules with Covered, Possibly Covered, Not Evident, Not Applicable, and Needs Review statuses.
- Added structured analysis outputs carrying source filename, worksheet, original row, original case ID, and original scenario traceability.
- Added offline synthetic tests for grouping, rule configuration, duplicate detection, coverage, traceability, and a 2,500-case performance check. No Gemini integration or new dependencies were added.

## Phase 4 – Gemini AI Integration

- Set the default model to `gemini-2.5-flash-lite`, still configurable through `GEMINI_MODEL`.
- Added a lazy, injectable provider using the official `google-genai` SDK. Missing credentials do not prevent local analysis or imports.
- Added a default-closed `GEMINI_FREE_TIER_CONFIRMED` gate, so a configured key alone cannot trigger a possibly billable request.
- Added safe error classification for authentication, quota/rate limits, model access, service, and request failures. Provider errors and logs omit raw SDK payloads, prompts, and credentials; no automatic retry or model fallback is performed.
- Added offline provider tests. The first live check did not reach Google because the configured credential found in `.env` matched a key previously exposed in chat; it must be revoked/replaced before use.
- Current Google documentation lists standard text input/output for `gemini-2.5-flash-lite` as free-tier priced but restricts Gemini 2.5 model access to projects with prior model usage. Check project-specific eligibility/quota in AI Studio before first API call; free-tier content may be used to improve Google's products.

### Subtask 4.2 – Structured response validation

- Added structured JSON generation configuration using the Pydantic response schema, plus strict fields and bounded confidence values.
- Added source-row verification against imported records, including filename, worksheet, original Excel row, and optional original case ID. Canonical original scenario text is returned from the source record, not trusted from the model.
- Added offline tests for malformed JSON, schema violations, fabricated/ambiguous references, ID mismatches, and attempts to return undeclared automation steps.

### Subtask 4.3 – Missing scenario analysis

- Added per-screen suggestions using existing imported scenarios and Phase 3 coverage findings as context.
- Requires exact module/screen match, non-empty suggested scenario, at least one verified evidence reference from the same screen, and no exact-normalized duplicate of an existing scenario.
- Results remain Pending Review and include explanation, confidence, and canonical source references. Provider/validation errors are returned per screen without fabricated findings.
- Added offline tests with an injected provider; no workbook source data is modified.

### Subtask 4.4 – Semantic duplicate analysis

- Added per-screen semantic comparisons using structured, schema-constrained responses.
- Every duplicate candidate must point to exactly two existing source rows from the same module and screen; findings remain Pending Review.
- Added an initial per-screen case limit to bound prompts until the batching subtask is implemented.
- Added offline tests for traceability, cross-screen rejection, small screens, and the per-screen limit.

### Subtask 4.5 – Test case improvement

- Added review-only rewording for cases already flagged as vague by Phase 3; other cases are not sent for rewriting.
- The model receives scenario-level source text and issue context only. The strict response schema does not permit generated steps or expected results, and source values remain unchanged.
- Added offline tests for targeting, traceability, preserved originals, invalid extra output, and provider failure handling.

### Subtask 4.6 – Coverage reasoning

- Added AI explanations for configured Phase 3 coverage findings, excluding Not Applicable categories.
- AI findings must match the source screen/module and a category in the rule-based report; every referenced case is verified against that screen's imported rows.
- Phase 3 statuses remain authoritative, AI reasoning always requires manual review, and provider failures preserve the existing coverage report.
- Added offline tests for status preservation, evidence traceability, unknown categories, and quota failure.

### Subtask 4.7 – Batching and recovery

- Added configurable screen-wise record chunking and per-run request limits.
- Added a local SQLite response cache keyed by model, operation/version, screen, and input; changed inputs or versions invalidate reuse.
- Added durable batch progress. Completed responses are restored after interruption, while incomplete/failed work is retried on resume. The database stores input hashes rather than source records and is written under ignored `output/`.
- Added offline tests for chunking, bounds, invalidation, resume, and input-text persistence checks.

### Subtask 4.8 – Human review

- Added persistent review states: Pending Review, Approved, Rejected, and Needs Clarification.
- Decisions require explicit transitions; Approved and Rejected items can only be reopened through Needs Clarification. Every transition is recorded in audit history.
- New AI findings begin Pending Review. Review content and comments are stored in an ignored local SQLite file and require access controls and retention.
- Added offline tests for persistence, allowed/blocked transitions, audit history, and input validation.

### Subtask 4.9 – Phase 2/3 integration

- Added `run_ai_analysis` to accept Phase 2 `DataValidationResult`, run the unchanged Phase 3 analyzer directly on its `ImportedTestCase` records, and expose all Phase 4 analysis services in one result.
- External AI processing requires explicit approval; without it, callers receive local rule-based results and a clear skip reason.
- Wrapped structured requests with screen-keyed cache/progress persistence, a per-run request cap, and a circuit breaker after provider errors. Quota failures stop subsequent calls while preserving Phase 3 output.
- Added a synthetic Excel end-to-end integration suite for traceability, non-mutation, caching, external-processing approval, and quota handling.

### Subtask 4.10 – Final offline verification checkpoint

- Full suite: 108 passed, including Phase 1/2/3 regression and all Phase 4 mocked/offline tests.
- Python compilation/imports, dependency integrity, and whitespace/diff checks passed.
- Corrected the non-secret `.env` model entry to `gemini-2.5-flash-lite` while preserving the credential line. The free-tier gate was enabled after the user confirmed free-tier quota and no paid billing.
- For live verification, confirmed the replacement key is loaded from `.env` without displaying it, selected model is exact, and free-tier confirmation is true. A minimal request reached Google but failed with `model_unavailable` (HTTP 404). No paid fallback or billing change occurred; the synthetic AI analysis was skipped.
- Reran the complete offline regression suite after the live attempt: 108 passed.

### Production model promotion – 2026-12-01

- After the user-approved live verification succeeded with a synthetic QA case and the corrected `response_json_schema` configuration, promoted `gemini-3.5-flash-lite` to the production `GEMINI_MODEL` and safe default.
- Added/updated `.env.example` with a blank API-key field, the selected model, and a closed free-tier confirmation flag. The local `.env` model entry changed; its credential and billing settings were left untouched.
- Updated README and architecture notes. No paid-model fallback was introduced.
- Reran the full offline suite after the promotion: 108 passed. No live request was made during promotion.

### Phase 5.1 – Test Case Standardisation Engine

- Added deterministic standardization from `ImportedTestCase` to a separate `StandardizedTestCase` representation.
- Normalized whitespace and line endings only; preserved title meaning, capitalization, and punctuation. Each modification records its original value and reason.
- Added field states for Present, Missing, Not Applicable, Not Provided, and Ambiguous Source. Explicit not-applicable markers are configurable.
- Preserved IDs, original scenario and row data, unknown columns, source filename, worksheet, and Excel row number. Results remain Pending Review; no source case is mutated or auto-approved.
- Added eleven offline standardizer tests. Full regression suite: 119 passed. Compile/import checks passed; no Gemini API calls were made.

### Phase 5.2 – Incomplete Test Case Improvement Engine

- Added immutable, source-linked clarification and wording suggestion models with separately managed review records that begin Pending Review.
- Reused Phase 3 incomplete findings and Phase 5.1 field statuses; missing preconditions are identified from standardized records without changing Phase 3 detection.
- Reused the existing Phase 4 vague-scenario improvement service. Added a conservative lexical grounding check and source identity validation; explanations are deterministic, and no missing steps, preconditions, expected results, or application behavior are generated.
- Added per-screen provider outcomes and safe exception isolation so failed requests do not erase deterministic or successful suggestions.
- Added offline tests for missing/ambiguous fields, duplicate IDs, traceability, immutable suggestions, provider states/failures, malformed responses, unsupported additions, and source preservation.
- No live Gemini calls or changes to credentials, model, billing, imported cases, or workbooks.
- Final offline verification: Phase 5.2 tests 12 passed; complete regression suite 131 passed. Compile/import checks and `pip check` passed.

### Phase 5.3 – Advanced AI Test Case Rewriting

- Added immutable rewrite suggestions with separate Pending Review records, raw and standardized source values, exact field evidence, source references, and confidence.
- Reused Phase 5.2/Phase 4 for vague-title proposals. Added strict structured rewriting only for populated, unambiguous preconditions, test steps, and expected results.
- Added evidence, row identity, protected-content, negation/modality, number, and step-structure validation. Terminology substitutions require explicit configuration.
- Added offline mocked-provider tests for field rewrites, title reuse, terminology, unsupported output, meaning changes, provider failures, traceability, and source preservation.
- No live Gemini calls or changes to production model, credentials, billing, imported records, or workbooks.
- Final offline verification: Phase 5.3 tests 12 passed; complete regression suite 143 passed. Compile/import checks and `pip check` passed.

### Phase 5.4 – AI-Powered Missing Test Scenario Generation

- Added immutable, source-linked scenario suggestion models with separate Pending Review records and duplicate proposal records.
- Added a screen-scoped generation service reusing Phase 3 coverage classifications, Phase 4 structured response/reference verification, and Phase 3 duplicate detection.
- Only Not Evident and Possibly Covered categories are candidates. Covered, Not Applicable, and Needs Review are excluded. Responses must match the exact screen, module, eligible category, and valid source rows.
- Added lexical grounding validation against source scenario text and eligible coverage labels. Unsupported feature-specific wording is rejected; no steps, expected results, application behavior, or workbook changes are produced.
- Added mocked offline tests for traceability, review state, coverage exclusion, unsupported category/wording, exact and similar duplicates, malformed responses, provider failures, and source preservation.
- No live Gemini request or change to production model, API key, or billing. Phase 5.4 generation plus Phase 4 missing-scenario tests: 20 passed. Complete offline regression suite: 160 passed. Compileall, dependency check, public import, and source whitespace checks passed.

### Phase 5.5 – Centralised Human Review & Approval Engine

- Added unified review queue models and adapters for standardized cases, Phase 5.2 improvements, Phase 5.3 rewrites, and Phase 5.4 missing-scenario suggestions.
- Reused SQLite `ReviewStore` with additive migration for module, screen, source references, and content hashes. Existing Phase 4 records remain preserved and namespaced Phase 5 queue categories do not misclassify legacy findings.
- Added immutable content snapshots, row-based source identity, indexed filtering, approved-item retrieval, and append-only creation/decision/comment events with reviewer and timestamp metadata.
- Added centralized approve, reject-with-reason, clarification-with-question, comment, and return-to-pending actions. Invalid/repeated transitions and duplicate action IDs are rejected; rejected items and audit history remain retained.
- Added offline tests for all four categories, filters, states, reasons, comments, migration, duplicate source IDs, immutable snapshots, content conflicts, audit history, and approved-item retrieval.
- No live Gemini requests or changes to model, API key, or billing. Review-store and queue tests: 12 passed; full offline suite: 166 passed. Compile, dependency, public import, and source whitespace checks passed.

### Phase 5.6 – Professional Excel Export Engine

- Added typed export request/result/error models and a reporting service that builds an Excel workbook from imported cases, optional Phase 3 analysis, and the Phase 5.5 review queue.
- Added report sheets for executive summary, original cases, analysis findings, standardized cases, approved improvements, approved rewrites, approved new scenarios, review history, and source traceability.
- Approved sheets use current central review status; pending, rejected, and clarification-requested suggestions are excluded. Standardized cases remain separately labeled with their current status.
- Added streaming OpenPyXL formatting, filters, frozen headers, bounded widths, unknown source-column preservation, formula-literal handling, XML control-character sanitization, output collision protection, atomic publication, and reopen validation.
- Added offline tests for export categories, status filtering, duplicate IDs/row traceability, unknown columns, source preservation, formula-like content, empty datasets, analysis findings, output safety, worksheet formatting, and 3,000 source cases.
- No live Gemini requests or changes to model, API key, billing, source workbooks, or imported records. Full offline suite: 173 passed. `compileall`, `pip check`, and public import checks passed.

### Phase 5.7 – End-to-End Integration Audit

- Added `tests/test_pipeline_integration.py`, composing existing workbook ingestion, validation, Phase 3 analysis, standardisation, improvements, rewrites, scenario generation, central review storage, and Excel export.
- Added a synthetic multi-row workbook with duplicate IDs, an incomplete source field, vague and populated scenarios, and an unknown source column. Injected provider doubles returned structured responses locally; no Gemini SDK calls or network access were used.
- Verified row-based source references survive each engine, suggestions begin Pending Review, explicit approval/rejection/clarification appear correctly in export and audit history, duplicate IDs remain separate, output reopens, and source workbook bytes/imported cell data are unchanged.
- Focused integration test: 1 passed. Full offline regression suite: 174 passed. No production modules or Gemini configuration were changed.

### Phase 5.8 – Production QA Pipeline Orchestration

- Added `src/qa_analyst/pipeline/` with a single `run_pipeline` entry point, typed run/stage/result models, and SQLite run metadata storage.
- Coordinated existing ingestion, validation, analysis, standardisation, improvement, rewrite, scenario, review registration, and optional export services without moving their business logic.
- Added explicit external-processing approval gates and reused the existing structured-provider cache when AI stages are enabled. Deterministic results remain available without a provider; stage failures are visible and preserve successful upstream/optional outputs.
- Added concurrent-run protection keyed by source/options fingerprints and stale-run recovery to Interrupted. Run storage excludes source rows and suggestion content. Review decisions remain independent and export uses the current central queue status.
- Added eight offline orchestration tests for success, no-provider behavior, provider outages, required-stage failure, stage persistence, duplicate execution, stale-run recovery, approved export, traceability, and source preservation.
- No live Gemini calls or production model, key, or billing changes. Focused tests: 8 passed; full offline suite: 182 passed. Compile, imports, `pip check`, and `git diff --check` passed.
# Phase 7.4 – QA Analysis Dashboard UI

- Connected the Dashboard navigation page to the existing Phase 3 `analyze_test_cases` service through a Streamlit session adapter. Analysis requires a successfully validated current upload and runs only after the explicit **Run Analysis** action; results remain cached across ordinary reruns.
- Added dashboard metrics for test-case completeness, duplicate groups, coverage statuses, modules, and screens. Added filtered tabs for incomplete findings, duplicate pairs/groups, coverage evidence, and module/screen distribution, preserving source filename, worksheet, and Excel row references.
- Upload replacement and clear/reset now invalidate cached analysis and errors. The Dashboard shows an explicit empty state until validation and analysis have completed.
- Added offline controller and Streamlit AppTest coverage for validated-upload gating, findings and traceability, explicit execution, rerun persistence, replacement, and clearing. Updated the navigation smoke test for the functional dashboard.
- Verification: focused UI tests 7 passed; full suite 362 passed; AppTest startup, compileall, and `pip check` passed. No dependencies, backend logic, Gemini configuration, or browser execution were changed.

# Phase 7.5 – Standardisation & AI Suggestions UI

- Connected the Standardisation & Improvements navigation page to the existing standardizer, incomplete-case improvement engine, rewrite engine, and missing-scenario generator through a thin session adapter. Each operation requires an explicit user action; no full pipeline is invoked.
- Standardized views show original and standardized values in separate columns and retain source filename, worksheet, and Excel row. Improvement suggestions, AI rewrite proposals, and missing scenario suggestions are displayed separately with reasons/evidence and review status; source records are not modified or approved.
- AI requests require configured Gemini credentials, confirmed free-tier settings, and a session-level external-processing opt-in whose warning describes Google Gemini processing. Users must also click the specific AI action. Deterministic standardization and improvement suggestions remain available offline.
- Results are held in session state and cleared when the upload is replaced or cleared. Added offline tests for service invocation, opt-in behavior, source preservation/traceability, failure handling, rerun behavior, and invalidation.
- Verification: focused tests 16 passed; full offline regression suite 371 passed. Streamlit AppTest startup, compile checks, public imports, and `git diff --check` passed. `pip check` reported no broken requirements. No live Gemini request was made.

# Phase 7.6 – Review & Approval UI

- Connected Review & Approval to the existing `ReviewQueueService` and `ReviewStore`; no separate transition logic or backend business rules were added. Current session results are registered only on explicit request and retain immutable snapshots and row-based source identity.
- Added category/status/module/screen filters and selected-item detail with known original/proposed values, rationale/evidence, source references, timestamps, and append-only audit events.
- Added confirmation-gated approval and rejection, required rejection and clarification reasons, and append-only reviewer comments. Reviewer identity is not inferred. Every successful action refreshes the queue and rerenders current status/history.
- Added offline service and Streamlit AppTest coverage for filters, all suggestion categories, approve/reject/clarify/comment, reason and confirmation controls, history, refresh, stale results, and session state.
- Verification: focused review tests 16 passed; full offline regression suite 375 passed. Streamlit AppTest startup, compile checks, public imports, `pip check`, and `git diff --check` passed. No Gemini request or browser execution occurred.

# Phase 7.7 – Coverage Analysis UI

- Added a dedicated Coverage Analysis page connected to the existing coverage report through current validated-upload and analysis-fingerprint checks.
- Added all five coverage status counts and filtered percentages, module/screen breakdown, category/module/screen filters, finding evidence, related source scenarios, and source filename/worksheet/original Excel row details.
- Added empty and missing-analysis states, a clear explanation that Not Evident represents a potential gap, and source-fingerprint keyed filter/detail state to avoid stale selections after upload replacement.
- Added offline tests for status counts/percentages, filters, module/screen aggregation, traceability, missing analysis, and upload replacement. No backend calculations were changed.
- Verification: focused coverage and navigation tests 6 passed; full offline regression suite 379 passed. Streamlit AppTest startup, compile checks, public imports, `pip check`, and `git diff --check` passed. No Gemini request or browser execution occurred.

## Phase 7.8 – Automation Studio UI

- Connected Automation Studio navigation to a read-only page over Phase 6 configuration validation, approval-gated readiness assessment, and deterministic action planning.
- Added in-memory JSON registry loading with duplicate-key rejection, size limits, generic sanitized errors, and safe inventory display. Base URL values, routes, selectors, and test-data pointers are not shown.
- Added environment selection, verified page/locator references, explicit source-step action mapping, readiness status metrics and filters, blocker/evidence details, and traceable structured action plans.
- Central approval and exact standardized snapshot provenance are rechecked through existing backend services; duplicate test case IDs remain distinguished by filename, worksheet, and Excel row. Revoked or stale cases are hidden from cached plans on rerender.
- Added seven offline tests for configuration, approval gating, stale approval, row traceability, upload invalidation, value concealment, and all five readiness status displays.
- Focused Phase 7.8 plus Phase 6/UI tests: 77 passed. Full regression suite: 386 passed. Compile, import, Streamlit AppTest startup, dependency, and whitespace checks passed.
- No Gemini calls, browser launch, script generation/execution, dependency additions, source mutation, or production configuration changes.

## Phase 7.9 – Script Validation & Export UI

- Connected Script Validation & Export navigation to the existing Phase 6 script generator, AST validator, provenance validator, and collision-safe exporter.
- Added session-bound UI adapters requiring the active validated upload, current analysis/standardization, a current Phase 7.8 action plan, and its environment. Before generation, the UI checks plan source rows against centrally Approved standardized snapshots; generation and export repeat their existing approval, snapshot, configuration fingerprint, AST, digest, and safety checks.
- Added generated-script traceability, sanitized generation exclusions, live validation status, code inspection only for currently valid scripts, module/source-row export organization, user-selected output path, collision/path failure reporting, and session export history.
- Revoked or mismatched plans are blocked before generation/export. Cached scripts are revalidated against the current queue before code display; invalid scripts are hidden and export is disabled. Upload replacement clears generated and validated script state.
- Added eight offline UI/controller tests for approved generation, configuration fingerprint mismatch, revoked approval, row/snapshot provenance, AST display, safe path/collision behavior, export history, and upload invalidation.
- Focused script UI, Automation Studio, and Phase 6 generation/export tests: 78 passed. Full regression suite: 395 passed. Compile/import, Streamlit AppTest startup, `pip check`, and whitespace inspection passed.
- No browser or script execution, Gemini call, dependency addition, source/review mutation, or backend generation/validation/export business logic change.
## Single-page AI QA Workspace redesign

- Consolidated the upload, organise, review, URL, and Playwright code flows into one Streamlit page. Removed the primary multipage workflow navigation while keeping existing backend services and secondary renderers available for tests and reuse.
- Added one **Organise Test Cases** action that runs existing analysis, standardisation, deterministic improvement suggestions, and central review registration. Optional Gemini improvement/rewrite/scenario operations run only after explicit user opt-in and remain review-only.
- Added website URL input and Continue validation. A URL without registry configuration is syntax-only and does not unlock automation. A configured URL is checked against the existing exact environment host policy; verified pages/locators and central approval remain required.
- Added a unified **Generate Playwright Code** action that uses existing readiness, action planning, generation, AST validation, and live provenance checks. Only currently validated scripts are displayed/downloadable. Scripts are not executed.
- Added offline controller and AppTest coverage for organization, duplicate-ID source-row identity, source preservation, URL host policy, malformed URLs, and single-page navigation.
- Verification: focused UI tests passed (43); all UI test modules/AppTest coverage passed (70); full regression suite passed (418). Compile/import and dependency checks passed. No live Gemini requests, browser launches, script execution, production access, or dependency changes.
