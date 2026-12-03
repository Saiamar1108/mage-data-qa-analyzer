# Benchmark: stage 2, Gemini, DemoShop

- **Model:** `gemini-3.5-flash-lite`
- **Command:** `benchmark.py --mode gemini --repeats 3`
- **Scoring:** against `backend/demo_site/ground_truth.json`, with a scripted DemoShop login (fixture credentials)

| Run | Raw data | Change |
|---|---|---|
| A, 2026-12-03 22:06 | [`benchmark-gemini-20261203-220606.json`](benchmark-gemini-20261203-220606.json) | stage-2 baseline |
| B, 2026-12-03 22:17 (**current**) | [`benchmark-gemini-20261203-221747.json`](benchmark-gemini-20261203-221747.json) | prompt now explains element-id vs screen-id formats and how to navigate; an unambiguous screen-id-click repair was added |

## Screen discovery (identical in both runs)

| Metric | Result |
|---|---|
| Screens discovered | 20 (15 pages + 5 UI states) |
| Page recall (public + logged-in) | **100%** (15/15) |
| Logged-in page recall | **100%** (`/members.html`, `/members/orders.html`) |
| UI-state recall (tabs, menu, modals) | **100%** (5/5) |
| Unexpected or duplicate screens | 0 |
| Safety violations (trap clicked, `/logout.html` visited) | **0** |
| Exploration time | ~30s |

## Test generation

| Metric | Run A | Run B |
|---|---|---|
| Gemini cases proposed | 86 | 75 |
| Accepted after validation | 80 (93.0%) | 74 (**98.7%**) |
| Rejected: screen id used as element id | 4 | **0** |
| Rejected: literal value typed into a password/OTP field | 2 | 1 |
| Steps fixed by the screen-id repair | n/a | 0 (the prompt change alone removed the error) |
| Gemini fallback screens | 0 | 0 |
| Priority `P` / blank | 54 / 28 | 59 / 17 |
| Categories | nav 37, positive 34, validation 8, boundary 3 | nav 41, positive 23, validation 8, boundary 4 |

Both runs also include 2 rule-based cases for the two 404 screens, which have no elements to send to Gemini. This is by design, not a fallback.

Each column is a single generation run. LLM output varies between runs, so treat the 93% → 98.7% change as indicative. The screen-id error class disappearing is the clear signal.

## Gemini usage and cost

| Metric | Run A | Run B |
|---|---|---|
| Requests (screens + retries) | 26 (18 + 8 retries) | 24 (18 + 6 retries) |
| Failures after retry | 0 | 0 |
| Tokens in / out / total | 27,003 / 14,235 / 41,238 | 29,085 / 12,978 / 42,063 |
| Gemini latency, total | 212s | 244s |

- **Retries:** all of them were transient `503 UNAVAILABLE` responses. Without the retry policy, those screens would have fallen back to rule-based cases.
- **Latency:** mostly retry back-off.
- **Cost:** not computed. Set `GEMINI_PRICE_INPUT_PER_M` / `GEMINI_PRICE_OUTPUT_PER_M` (USD per 1M tokens) to get an estimate; no prices are assumed.

## Locator accuracy (both runs)

Every element was re-opened in a fresh browser with the same session:
- **263/263 (100%)** locators still resolved to exactly one element.
- All 72 elements used by test steps resolved.
- No locator-related failures occurred during execution.

## Execution reliability (3 identical runs each)

| Metric | Run A | Run B |
|---|---|---|
| Passed / failed / skipped (each of 3 runs) | 79 / 2 / 1 | 73 / 2 / 1 |
| Pass rate | 97.5% | 97.3% |
| Outcome consistency across the 3 runs | 100% | 100% |
| Flaky (passed on retry) | 0 | 0 |
| Planted defects found | 2/2 | 2/2 |
| False failures | 0 | 0 |
| Duration per run | ~23s | ~21s |

In both runs, the 2 failures are exactly the planted 404 defects. The single skipped test needs a credential env var that isn't set (`AUTOTEST_OTP` in run A, `AUTOTEST_SHORT_PASSWORD` in run B); this is expected.

## Caveats

- DemoShop is small, static and deterministic, so these numbers are an upper bound. Real sites will show lower recall (multi-step flows, deeper states), some flakiness and more fallbacks.
- "Valid" means the case passed the grounding and safety validator. It does not mean a human judged the scenario useful; a manual usefulness review is still needed.
