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


class Element(BaseModel):
    id: str  # e.g. "S02-E05"
    kind: Literal["link", "button", "input", "textarea", "select", "checkbox", "radio"]
    label: str = ""  # human-readable accessible name
    input_type: str | None = None
    locator: LocatorSpec
    href: str | None = None
    target_screen_id: str | None = None
    required: bool = False
    min_length: int | None = None
    max_length: int | None = None
    pattern: str | None = None
    options: list[str] = Field(default_factory=list)
    destructive: bool = False  # never clicked by exploration or generated tests
    sensitive: bool = False  # passwords etc.: values must come from env vars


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
    # "page" = reached by URL; "state" = reached from parent_id by clicking `entry` element ids
    kind: Literal["page", "state"] = "page"
    parent_id: str | None = None
    entry: list[str] = Field(default_factory=list)
    trigger_label: str = ""
    fingerprint: str = ""


StepAction = Literal[
    "goto", "click", "fill", "select", "check",
    "expect_visible", "expect_text", "expect_url", "expect_invalid", "expect_valid",
]


class TestStep(BaseModel):
    """One structured step. AI produces these; Python renders Playwright code from them."""

    __test__ = False  # not a pytest class

    action: StepAction
    element_id: str | None = None
    screen_id: str | None = None
    value: str | None = None  # literal, non-sensitive input or expected text
    secret_env: str | None = None  # env var name for credentials (never a literal)


Category = Literal["positive", "negative", "boundary", "validation", "navigation"]


class TestCaseDraft(BaseModel):
    __test__ = False  # not a pytest class
    title: str
    category: Category
    priority: Literal["P", ""] = ""
    steps: list[TestStep]
    expected_result: str


class ReviewStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class TestCase(TestCaseDraft):
    __test__ = False  # not a pytest class
    id: str  # e.g. "TC-007"
    screen_id: str
    status: ReviewStatus = ReviewStatus.PENDING
    source: Literal["gemini", "heuristic", "manual"] = "heuristic"
    issues: list[str] = Field(default_factory=list)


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
    outcome: Literal["passed", "failed", "skipped", "error"]
    duration_s: float = 0.0
    message: str = ""
    screenshot: str | None = None
    console: list[str] = Field(default_factory=list)
    page_errors: list[str] = Field(default_factory=list)
    trace: str | None = None  # Playwright trace zip (failed attempts)
    attempts: int = 1
    flaky: bool = False  # failed at least once, then passed on a controlled retry
    history: list[dict] = Field(default_factory=list)  # per attempt: outcome, message, screenshot, trace
