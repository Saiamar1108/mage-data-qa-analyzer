"""Typed domain objects shared by every stage of the pipeline."""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class LocatorSpec(BaseModel):
    """How Python will find an element. Verified unique during exploration."""

    strategy: Literal["test_id", "role", "label", "placeholder", "css"]
    value: str
    role: str | None = None  # only for strategy == "role"; value is the accessible name
    # CSS selector of the same-origin <iframe> the element is in (one level), or None for the page itself
    frame: str | None = None
    # Regex for the accessible name when it contains a changing number, e.g. "My Cart (0)" -> ^My Cart \(\d+\)$
    name_pattern: str | None = None


class Element(BaseModel):
    id: str  # e.g. "S02-E05"
    kind: Literal["link", "button", "input", "textarea", "select", "checkbox", "radio", "slider", "file", "draggable"]
    label: str = ""  # human-readable accessible name
    input_type: str | None = None
    locator: LocatorSpec
    href: str | None = None
    target_screen_id: str | None = None
    required: bool = False
    min_length: int | None = None
    max_length: int | None = None
    pattern: str | None = None
    min_value: float | None = None  # observed min/max attributes of number inputs
    max_value: float | None = None
    options: list[str] = Field(default_factory=list)
    destructive: bool = False  # never clicked by exploration or generated tests
    sensitive: bool = False  # passwords etc.: values must come from env vars
    disabled: bool = False  # observed disabled during exploration (e.g. a "Sold out" button)
    readonly: bool = False  # a read-only field (e.g. a username shown for an existing user): never typed into
    # Clicking it changes server state: a submit of a POST form, or a link to a state-changing URL
    # (e.g. /cart/change?quantity=0). Such cases need approved write mode and a verification step.
    writes: bool = False
    form_action: str | None = None  # path of the owning form's action (submit buttons and fields)
    form_method: str | None = None  # "get" | "post"
    global_nav: bool = False  # same link/control appears on most pages (header/footer)
    multiple: bool = False  # <select multiple> / <input type=file multiple>
    accept: str | None = None  # file inputs: the accept attribute (".csv,text/plain", "image/*")
    placeholder: str | None = None  # e.g. "dd/mm/yyyy": the format a custom date field wants
    drag_group: int | None = None  # draggable items sharing one parent list (drag-to-reorder)
    # Clicked like a button but not exposed as one (a <div>/<i> with a pointer cursor): no role for assistive tech
    pseudo: bool = False
    icon_only: bool = False  # a pseudo control that shows only an icon (its label comes from the icon's class)


class Screen(BaseModel):
    id: str  # e.g. "S01"
    url: str
    path: str
    title: str = ""
    status_code: int | None = None
    name: str = ""
    purpose: str = ""
    screenshot: str | None = None  # path relative to data dir
    aria_snapshot: str = ""
    headings: list[str] = Field(default_factory=list)
    elements: list[Element] = Field(default_factory=list)
    error: str | None = None
    # Controls seen several times with the same name and no unique locator (a Delete button in every row).
    # Never used by automated tests; listed as manual cases when AutoTest would not use them anyway.
    unlocated: list[dict] = Field(default_factory=list)
    # "page" = reached by URL; "state" = reached from parent_id by clicking `entry` element ids
    kind: Literal["page", "state"] = "page"
    parent_id: str | None = None
    entry: list[str] = Field(default_factory=list)
    trigger_label: str = ""
    fingerprint: str = ""
    template: str = ""  # structural template key: pages that differ only in content share it
    canonical: str | None = None  # <link rel=canonical>, used to merge alias URLs
    # Approved-write setup reproduced before opening the screen, e.g. add an item, then open the cart.
    # Each entry: {"screen_id": ..., "element_id": ...} = open that screen and click that element.
    setup: list[dict] = Field(default_factory=list)
    # Reached by a GET form (e.g. search): {"form_action": "/search", "field_label": "Search", "value": "grey jacket"}
    via: dict | None = None
    # Full-coverage exploration: how the state was reached from its parent and what visibly changed.
    # trigger_action: click (default) | select (option label) | press (key) | fill (value, then blur).
    trigger_action: Literal["click", "select", "press", "fill", "upload", "drag"] = "click"
    trigger_value: str | None = None
    texts: list[str] = Field(default_factory=list)  # visible text fragments (full coverage only)
    appeared: list[str] = Field(default_factory=list)  # text shown after the trigger and not before
    disappeared: list[str] = Field(default_factory=list)  # text shown before the trigger and gone after
    value_changes: dict[str, str] = Field(default_factory=dict)  # this state's element id -> new field value
    # [first, second]: after the trigger, `first` is shown before `second`; before it, the other way round
    # (a sort that only reorders items shows nothing new and hides nothing).
    order: list[list[str]] = Field(default_factory=list)
    # Multi-step forms: fields of the parent screen filled (field id -> value) right before the entry click,
    # e.g. step 1 of a wizard filled with harmless sample values, then "Next".
    fills: dict[str, str] = Field(default_factory=dict)
    # Test-environment write mode: a create -> edit -> delete lifecycle AutoTest performed with its own
    # autotest-xxxxxxxx record on this screen's form, and what it observed (see app/lifecycle.py).
    lifecycle: dict | None = None


StepAction = Literal[
    "goto", "click", "fill", "select", "check", "reload", "press", "blur", "upload", "drag",
    "expect_visible", "expect_hidden", "expect_text", "expect_url", "expect_invalid", "expect_valid",
    "expect_enabled", "expect_disabled", "expect_value",
    # Verification of state changes, relative to the element's text when the case opened its screen:
    # expect_number: first number in the element text equals start + delta ("+1", "-1") or a literal ("=0").
    # expect_changed: the element text differs from what it was at the start of the case.
    "expect_number", "expect_changed",
    # The element exposes a non-empty accessible name (only meaningful for elements located without their name).
    "expect_accessible_name",
    "expect_no_text",
    # value is shown before `other` on the page (e.g. after choosing a sort order).
    "expect_order",
    # Test-environment write mode: one observed stage (value: create | edit | delete) of the lifecycle recorded
    # on screen_id. The stage creates/changes/deletes only AutoTest's own autotest-xxxxxxxx record and checks
    # the list page afterwards.
    "lifecycle",
]


class TestStep(BaseModel):
    """One structured step. AI produces these; Python renders Playwright code from them."""

    __test__ = False  # not a pytest class

    action: StepAction
    element_id: str | None = None
    screen_id: str | None = None
    value: str | None = None  # literal, non-sensitive input or expected text
    secret_env: str | None = None  # env var name for credentials (never a literal)
    other: str | None = None  # expect_order: the text that must come after `value`; drag: the target element id


Category = Literal[
    "positive", "negative", "empty_input", "invalid_input", "boundary", "validation", "functional",
    "navigation", "state_transition", "session", "integration", "error_handling", "accessibility",
]
POSITIVE_CATEGORIES = {"positive", "functional", "navigation", "state_transition", "integration", "session"}
NEGATIVE_CATEGORIES = {"negative", "empty_input", "invalid_input", "boundary", "validation", "error_handling"}


class TestCaseDraft(BaseModel):
    __test__ = False  # not a pytest class
    title: str
    category: Category
    priority: Literal["P", ""] = ""
    steps: list[TestStep]
    expected_result: str
    functionality: str = ""  # e.g. "Login", "Cart", "Search"; used to group and report coverage
    preconditions: list[str] = Field(default_factory=list)
    evidence: str = ""  # what was observed during exploration that justifies this scenario
    test_data: list[str] = Field(default_factory=list)  # data used; credentials only as env var names
    objective: str = ""  # why the case exists, in one sentence (derived from expected_result when empty)
    severity: Literal["critical", "major", "minor", "trivial", ""] = ""  # impact if it fails; derived when empty


class ReviewStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class TestCase(TestCaseDraft):
    __test__ = False  # not a pytest class
    id: str  # e.g. "TC-007"
    screen_id: str
    status: ReviewStatus = ReviewStatus.PENDING
    source: Literal["gemini", "heuristic", "manual", "connection", "lifecycle"] = "heuristic"  # connection: saved details
    issues: list[str] = Field(default_factory=list)
    requires_writes: bool = False  # performs a server write: runs only in approved write mode
    # Computed from the validated steps (see quality.py), never supplied by the AI:
    verification_level: str = ""  # presence | state | interaction | navigation | outcome
    verifies: list[str] = Field(default_factory=list)  # the concrete checks a pass relies on
    trace: list[str] = Field(default_factory=list)  # screen / element ids the case depends on
    # manual: a control exploration saw but AutoTest will not use (job, payment, existing data...). Listed for a
    # tester, never executed, never counted as passed or failed. Set at generation only; not editable.
    automation: Literal["automated", "manual"] = "automated"
    manual_reason: str = ""


class RunStage(str, Enum):
    QUEUED = "queued"
    EXPLORING = "exploring"
    GENERATING = "generating"
    AWAITING_REVIEW = "awaiting_review"
    BUILDING = "building_scripts"
    EXECUTING = "executing"
    REPORTING = "reporting"
    COMPLETED = "completed"
    FAILED = "failed"


class TestResult(BaseModel):
    __test__ = False  # not a pytest class
    test_case_id: str
    # blocked: the outcome could not be verified because a safety control stopped it (read-only
    # mode blocked an application write, the action is outside the approved write scope, or the site
    # showed a bot challenge). A blocked case never counts as passed.
    outcome: Literal["passed", "failed", "skipped", "error", "blocked"]
    duration_s: float = 0.0
    message: str = ""
    screenshot: str | None = None
    console: list[str] = Field(default_factory=list)
    page_errors: list[str] = Field(default_factory=list)
    trace: str | None = None  # Playwright trace zip (failed attempts)
    dom: str | None = None  # page HTML at the moment of failure
    attempts: int = 1
    flaky: bool = False  # failed at least once, then passed on a controlled retry
    history: list[dict] = Field(default_factory=list)  # per attempt: outcome, message, screenshot, trace
    failure_kind: str = ""  # assertion | locator | timeout | navigation | blocked | bot_challenge | ...
    log_events: list[dict] = Field(default_factory=list)  # classified, de-duplicated: category, message, count
    log_summary: dict[str, int] = Field(default_factory=dict)  # category -> count
    script_line: int | None = None  # line of the test function in test_generated.py
