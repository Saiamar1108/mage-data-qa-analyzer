"""Gemini page understanding + test design with structured (Pydantic) output."""

from __future__ import annotations

import logging
import os
import time

from pydantic import BaseModel, Field

from .models import Screen, TestCaseDraft

log = logging.getLogger(__name__)


class ScreenPlan(BaseModel):
    """What Gemini must return for one screen."""

    screen_name: str = Field(description="Short human name for the screen, e.g. 'Contact form'.")
    purpose: str = Field(description="One sentence describing what the user does on this screen.")
    test_cases: list[TestCaseDraft]


REQUEST_TIMEOUT_MS = 60_000


class AIError(RuntimeError):
    pass


PROMPT = """You are a senior QA engineer designing browser tests for ONE screen of a website.
You can only use the elements and screens listed below. They were discovered by a crawler.

## Screen {screen_id}
URL: {url}
Title: {title}
Headings: {headings}
{state_note}
### Elements on this screen (id | kind | label | details)
{elements}

### Other screens (id | kind | path | name | first heading) for navigation
{screens}

### Accessibility snapshot (truncated; input values removed)
{snapshot}

## What to produce
Return up to {max_cases} distinct, meaningful test cases for THIS screen's own functionality. Consider, where
the listed facts support them: positive, negative, empty_input, invalid_input, boundary, validation, functional,
navigation, state_transition, session, integration, error_handling and accessibility scenarios. Different inputs with different
expected outcomes are separate cases; the same behaviour must not be tested twice. Fewer good cases beat
speculative ones; do not pad.
For each case fill: title, objective (one sentence: what risk the case guards against), category (one of the
scenario types above), priority, severity, functionality (e.g. "Login", "Cart", "Search"), preconditions (list),
steps, expected_result (specific and independently checkable), evidence (which listed fact justifies the case),
test_data (values used; credentials only as env var names).
Titles and expected results must name the control and the observable result, e.g. "Email field rejects
'not-an-email'". Vague wording such as "check the button works" or "works as expected" is rejected.

## Rules
- severity: impact if the case fails: "critical" (core flow unusable), "major" (feature broken), "minor"
  (degraded or cosmetic), "trivial".
- A passing case proves only what its checks observe. Prefer checks of an outcome (a count changed, the
  expected result listed, the destination screen's own heading) over checks that an element is merely shown.
- priority: "P" = mandatory business-critical (the screen's core purpose, required-field validation, state
  changes such as adding to a cart); "" = optional (secondary or cosmetic checks). No other values.
- Every case starts with {{"action": "goto", "screen_id": "{screen_id}"}}.
- Actions: goto(screen_id), click(element_id), fill(element_id, value), select(element_id, value),
  check(element_id), reload, expect_visible(element_id), expect_hidden(element_id), expect_text(value),
  expect_url(screen_id), expect_invalid(element_id), expect_valid(element_id), expect_enabled(element_id),
  expect_disabled(element_id), expect_value(element_id, value), expect_number(element_id, value),
  expect_changed(element_id), expect_accessible_name(element_id), expect_no_text(value).
- Only use element ids from the list above. Never invent ids, selectors, URLs or screens.
- ID formats differ: element ids look like "{screen_id}-E05" and go in "element_id"; screen ids look like
  "S07" and go ONLY in "screen_id" of goto/expect_url. Never put a screen id in "element_id".
- Elements marked GLOBAL are site-wide header/footer controls. Do NOT write navigation tests for GLOBAL links:
  site navigation is covered once elsewhere. You may use GLOBAL counters (labels with a number) as checks.
- To navigate to another screen, click the element whose details say "navigates_to=<screen id>", then
  expect_url that screen id. If no element on this screen navigates there, do not write that test.
- "opens=<screen id>" means the control changes this page WITHOUT changing its address (a panel, dialog or
  view of the same URL). expect_url proves nothing there and is rejected: check text or a control that only
  the opened screen shows. Never call it "navigates".
- A check must be able to FAIL if the action did nothing. Re-checking the control you just used, a control
  or text that was already shown before the action, or a field's accessible name after typing into it, is
  rejected. After typing into a search box check what the list shows (e.g. "Showing 2 of 17") or what it
  no longer shows (expect_no_text), not the search box.
- The title states exactly what the checks show, nothing more: do not claim filtering, navigation, a
  default value, the available options, a length limit or that something is "sensitive"/"masked" unless a
  check observes exactly that. An accessibility check gets an accessibility title.
- Never check loading messages ("Loading...") or very short texts such as "10": they depend on timing or
  match inside unrelated text.
- Every case must END with a check. A click or a fill is never proof that something worked.
- Elements marked WRITES change server state (form posts, add/remove/update). A case that clicks one must then
  verify the resulting state: expect_number on a GLOBAL counter ("+1", "-1"; compared with the value when the
  case started), expect_changed, or another state check. expect_visible of something that was already
  visible does not verify a write. After a WRITES click the page that loads was never observed: only GLOBAL
  elements may be checked after it.
- expect_number "=N" is only allowed for the number shown in the element's label, before any action.
- Ground every expectation in facts listed here. Do NOT assume business rules, prices, account rules,
  server responses or error/success messages that are not visible above.
- expect_text: only text that appears in the headings, element labels or snapshot above.
- expect_url: only for a screen named in "navigates_to" of an element the case clicked. A URL alone also
  matches an error page, so follow it with expect_text of a heading that screen showed when one is listed.
- expect_value after select/fill only reads back what the case set and is rejected as verifying nothing.
- expect_accessible_name: only for fields whose details say LOCATED_BY=css/placeholder/test_id.
- expect_no_text(value): text this screen shows that must be gone after an action (e.g. an item a filter
  excludes). Only valid when the screen reached was observed without that text.
- expect_invalid: only when a listed constraint (required, type=email/url, number min/max, minlength, pattern)
  rejects the value. Leaving a required field empty -> fill with "". maxlength never makes a field
  invalid (browsers truncate input), so never test over-long values with expect_invalid.
  Number fields accept only numbers: never type letters into them.
- expect_disabled / expect_enabled: only as observed (DISABLED marks controls seen disabled). Never click a
  DISABLED control.
- expect_value: only for a value this case entered or selected.
- NEVER click elements marked DESTRUCTIVE.
- Fields marked SENSITIVE (passwords, OTP ...) must use "secret_env": "AUTOTEST_<NAME>" and no value.
  To leave a SENSITIVE field empty use "value": "" without secret_env. Never put literal secrets in values.
"""


def _element_line(el, same_address: frozenset[str] | set[str] = frozenset()) -> str:
    details = []
    if el.input_type:
        details.append(f"type={el.input_type}")
    if el.required:
        details.append("required")
    if el.min_length:
        details.append(f"minlength={el.min_length}")
    if el.max_length:
        details.append(f"maxlength={el.max_length}")
    if el.min_value is not None:
        details.append(f"min={el.min_value:g}")
    if el.max_value is not None:
        details.append(f"max={el.max_value:g}")
    if el.pattern:
        details.append(f"pattern={el.pattern}")
    if el.options:
        details.append("options=" + "/".join(el.options[:10]))
    if el.target_screen_id in same_address:
        details.append(f"opens={el.target_screen_id}")
    elif el.target_screen_id:
        details.append(f"navigates_to={el.target_screen_id}")
    if el.global_nav:
        details.append("GLOBAL")
    if el.writes:
        details.append("WRITES")
    if el.disabled:
        details.append("DISABLED")
    if el.destructive:
        details.append("DESTRUCTIVE")
    if el.sensitive:
        details.append("SENSITIVE")
    if el.kind in ("input", "textarea", "select") and el.locator.strategy not in ("role", "label"):
        details.append(f"LOCATED_BY={el.locator.strategy}")
    return f"{el.id} | {el.kind} | {el.label!r} | {' '.join(details)}"


def _state_note(screen: Screen) -> str:
    if screen.setup:
        return (f"This screen is {screen.path} as it looks after the approved action {screen.trigger_label}. "
                "The goto step reproduces that action automatically.\n")
    if screen.via and screen.via.get("kind") == "filter":
        return (f"This screen is the result of the filter form at {screen.via['form_action']} with "
                f"'{screen.via['value']}' chosen in '{screen.via.get('field_label')}'.\n")
    if screen.via:
        return (f"This screen is the result of the form at {screen.via['form_action']} with "
                f"'{screen.via['value']}' typed into '{screen.via.get('field_label')}'.\n")
    if screen.kind == "state":
        return (f"This is a UI state of {screen.path} reached by clicking '{screen.trigger_label}' on screen "
                f"{screen.parent_id}. The goto step reproduces that click automatically.\n")
    return ""


def build_prompt(screen: Screen, screens: list[Screen], max_cases: int = 10) -> str:
    here = screen.path.split("?")[0]
    same_address = {s.id for s in screens if s.path.split("?")[0] == here}
    return PROMPT.format(
        screen_id=screen.id, url=screen.url, title=screen.title,
        headings=", ".join(screen.headings) or "(none)",
        elements="\n".join(_element_line(e, same_address) for e in screen.elements) or "(no interactive elements)",
        screens="\n".join(f"{s.id} | {s.kind} | {s.path} | {s.name or s.title}" + (" | ERROR" if s.error else "")
                          + (f" | heading={s.headings[0]!r}" if s.headings and not s.error else "")
                          for s in screens if s.id != screen.id),
        state_note=_state_note(screen),
        snapshot=screen.aria_snapshot[:2500] or "(empty)",
        max_cases=max_cases,
    )


TRANSIENT = ("429", "500", "502", "503", "504", "UNAVAILABLE", "RESOURCE_EXHAUSTED", "DEADLINE", "Timeout",
             "timed out", "ConnectError", "RemoteProtocolError")


class GeminiDesigner:
    """One structured Gemini call per screen, with bounded retries and usage accounting."""

    def __init__(self, api_key: str, model: str, client=None, retries: int = 2,
                 backoff_s: tuple[float, ...] = (3.0, 10.0), sleep=time.sleep) -> None:
        self.model = model
        if client is None:
            from google import genai
            from google.genai import types

            # A hung request must never stall the pipeline: fail fast and fall back to rules.
            client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS))
        self._client = client
        self.retries, self.backoff_s, self._sleep = retries, backoff_s, sleep
        self.stats = {"calls": 0, "retries": 0, "failures": 0, "prompt_tokens": 0, "output_tokens": 0,
                      "total_tokens": 0, "latency_s": 0.0, "errors": []}

    def _record_usage(self, response) -> None:
        usage = getattr(response, "usage_metadata", None)
        if usage is None:
            return
        self.stats["prompt_tokens"] += getattr(usage, "prompt_token_count", 0) or 0
        self.stats["output_tokens"] += getattr(usage, "candidates_token_count", 0) or 0
        self.stats["total_tokens"] += getattr(usage, "total_token_count", 0) or 0

    def plan_screen(self, screen: Screen, screens: list[Screen]) -> ScreenPlan:
        from google.genai import types

        prompt = build_prompt(screen, screens)
        attempt = 0
        while True:
            attempt += 1
            self.stats["calls"] += 1
            started = time.monotonic()
            try:
                response = self._client.models.generate_content(
                    model=self.model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_json_schema=ScreenPlan.model_json_schema(),
                        temperature=0.2,
                    ),
                )
                self._record_usage(response)
                return ScreenPlan.model_validate_json(response.text or "")
            except Exception as exc:  # provider errors, schema errors, empty responses
                message = f"{type(exc).__name__}: {str(exc).splitlines()[0][:200] if str(exc) else ''}"
                transient = any(t in message for t in TRANSIENT)
                if transient and attempt <= self.retries:
                    self.stats["retries"] += 1
                    self._sleep(self.backoff_s[min(attempt - 1, len(self.backoff_s) - 1)])
                    continue
                self.stats["failures"] += 1
                self.stats["errors"].append(f"{screen.id}: {message[:120]}")
                raise AIError(message) from exc
            finally:
                self.stats["latency_s"] = round(self.stats["latency_s"] + time.monotonic() - started, 2)


def estimate_cost(stats: dict) -> dict:
    """Cost needs prices from the operator (USD per 1M tokens); none are assumed."""
    try:
        price_in = float(os.getenv("GEMINI_PRICE_INPUT_PER_M", ""))
        price_out = float(os.getenv("GEMINI_PRICE_OUTPUT_PER_M", ""))
    except ValueError:
        return {"usd": None, "note": "Set GEMINI_PRICE_INPUT_PER_M and GEMINI_PRICE_OUTPUT_PER_M to estimate cost."}
    usd = stats["prompt_tokens"] / 1e6 * price_in + stats["output_tokens"] / 1e6 * price_out
    return {"usd": round(usd, 5), "price_input_per_m": price_in, "price_output_per_m": price_out}
