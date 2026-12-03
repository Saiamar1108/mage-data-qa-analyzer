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

### Other screens (id | kind | path | name) for navigation
{screens}

### Accessibility snapshot (truncated; input values removed)
{snapshot}

## Rules
- Return 3 to {max_cases} non-duplicate test cases for THIS screen: positive, negative, boundary,
  validation and navigation where applicable. Fewer good cases are better than speculative ones.
- priority: "P" = mandatory (the screen's core purpose, required-field validation, main navigation);
  "" = optional (secondary or cosmetic checks). No other values.
- Every case starts with {{"action": "goto", "screen_id": "{screen_id}"}}.
- Allowed actions: goto(screen_id), click(element_id), fill(element_id, value), select(element_id, value),
  check(element_id), expect_visible(element_id), expect_text(value), expect_url(screen_id),
  expect_invalid(element_id), expect_valid(element_id).
- Only use element ids from the list above. Never invent ids, selectors, URLs or screens.
- ID formats differ: element ids look like "{screen_id}-E05" and go in "element_id"; screen ids look like
  "S07" and go ONLY in "screen_id" of goto/expect_url. Never put a screen id in "element_id".
- To navigate to another screen, click the element whose details say "navigates_to=<screen id>", then
  expect_url that screen id. If no element on this screen navigates there, do not write that test.
- Ground every expectation in facts listed here. Do NOT assume business rules, prices, account rules,
  server responses or error/success messages that are not visible above.
- expect_text: only text that appears in the headings, element labels or snapshot above.
- expect_url: only for a screen named in "navigates_to" of an element the case clicked.
- expect_invalid: only when a listed constraint (required, type=email/url/number, minlength, pattern)
  rejects the value. Leaving a required field empty -> fill with "". maxlength never makes a field
  invalid (browsers truncate input), so never test over-long values with expect_invalid.
- NEVER click elements marked DESTRUCTIVE.
- Fields marked SENSITIVE (passwords, OTP ...) must use "secret_env": "AUTOTEST_<NAME>" and no value.
  To leave a SENSITIVE field empty use "value": "" without secret_env. Never put literal secrets in values.
"""


def _element_line(el) -> str:
    details = []
    if el.input_type:
        details.append(f"type={el.input_type}")
    if el.required:
        details.append("required")
    if el.min_length:
        details.append(f"minlength={el.min_length}")
    if el.max_length:
        details.append(f"maxlength={el.max_length}")
    if el.pattern:
        details.append(f"pattern={el.pattern}")
    if el.options:
        details.append("options=" + "/".join(el.options[:10]))
    if el.target_screen_id:
        details.append(f"navigates_to={el.target_screen_id}")
    if el.destructive:
        details.append("DESTRUCTIVE")
    if el.sensitive:
        details.append("SENSITIVE")
    return f"{el.id} | {el.kind} | {el.label!r} | {' '.join(details)}"


def build_prompt(screen: Screen, screens: list[Screen], max_cases: int = 8) -> str:
    return PROMPT.format(
        screen_id=screen.id, url=screen.url, title=screen.title,
        headings=", ".join(screen.headings) or "(none)",
        elements="\n".join(_element_line(e) for e in screen.elements) or "(no interactive elements)",
        screens="\n".join(f"{s.id} | {s.kind} | {s.path} | {s.name or s.title}" + (" | ERROR" if s.error else "")
                          for s in screens if s.id != screen.id),
        state_note=(f"This is a UI state of {screen.path} reached by clicking '{screen.trigger_label}' on screen "
                    f"{screen.parent_id}. The goto step reproduces that click automatically.\n"
                    if screen.kind == "state" else ""),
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
