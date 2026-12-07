import json
from types import SimpleNamespace

from app.ai import GeminiDesigner, build_prompt
from app.generator import generate
from app.models import Element, LocatorSpec, Screen, TestCaseDraft, TestStep
from app.steps import validate_case


def _screens():
    def el(i, kind, label, **kw):
        return Element(id=f"S01-E{i:02d}", kind=kind, label=label,
                       locator=LocatorSpec(strategy="label", value=label), **kw)
    contact = Screen(id="S01", url="http://h/contact.html", path="/contact.html", title="Contact",
                     headings=["Contact us"], elements=[
                         el(1, "input", "Email", input_type="email", required=True),
                         el(2, "textarea", "Message", required=True, min_length=10),
                         el(3, "input", "Password", input_type="password", sensitive=True),
                         el(4, "button", "Send message"),
                         el(5, "button", "Delete account", destructive=True),
                         el(6, "link", "About", href="http://h/about.html", target_screen_id="S02"),
                     ])
    about = Screen(id="S02", url="http://h/about.html", path="/about.html", title="About", headings=["About"])
    broken = Screen(id="S03", url="http://h/x.html", path="/x.html", status_code=404, error="HTTP 404")
    return [contact, about, broken]


def _case(*steps):
    return TestCaseDraft(title="Fixture case under test", category="positive", steps=list(steps),
                         expected_result="The checked element shows the 'fixture' state.")


def test_validator_rejects_unsafe_or_ungrounded_steps():
    screens = _screens()
    goto = TestStep(action="goto", screen_id="S01")
    assert validate_case(_case(goto, TestStep(action="click", element_id="S01-E05")), screens)
    assert validate_case(_case(goto, TestStep(action="click", element_id="S01-E99")), screens)
    assert validate_case(_case(goto, TestStep(action="fill", element_id="S01-E03", value="hunter2")), screens)
    assert validate_case(_case(goto, TestStep(action="fill", element_id="S01-E04", value="x")), screens)
    assert validate_case(_case(TestStep(action="click", element_id="S01-E04")), screens)  # no goto
    # clicking a link moves to the target screen, so S01 elements are no longer reachable
    assert validate_case(_case(goto, TestStep(action="click", element_id="S01-E06"),
                               TestStep(action="click", element_id="S01-E04")), screens)


def test_validator_rejects_maxlength_as_invalidity():
    screens = _screens()
    screens[0].elements[1].max_length = 20
    case = _case(TestStep(action="goto", screen_id="S01"),
                 TestStep(action="fill", element_id="S01-E02", value="x" * 30),
                 TestStep(action="expect_invalid", element_id="S01-E02"))
    assert any("maxlength" in i for i in validate_case(case, screens))


def test_validator_accepts_grounded_steps():
    screens = _screens()
    ok = _case(TestStep(action="goto", screen_id="S01"),
               TestStep(action="fill", element_id="S01-E03", secret_env="AUTOTEST_PASSWORD"),
               TestStep(action="fill", element_id="S01-E01", value="a@b.co"),
               TestStep(action="expect_valid", element_id="S01-E01"),
               TestStep(action="click", element_id="S01-E06"),
               TestStep(action="expect_url", screen_id="S02"))
    assert validate_case(ok, screens) == []
    empty_password = _case(TestStep(action="goto", screen_id="S01"),
                           TestStep(action="fill", element_id="S01-E03", value=""),
                           TestStep(action="expect_valid", element_id="S01-E03"))
    assert validate_case(empty_password, screens) == []


def test_heuristic_generation_is_grounded_and_unique():
    screens, cases, warnings = generate(_screens(), designer=None)
    assert cases and all(c.source == "heuristic" for c in cases)
    assert len({c.id for c in cases}) == len(cases)
    titles = {c.title for c in cases}
    assert "Email rejects a malformed email" in titles
    assert any("minimum length" in t for t in titles)
    assert any(c.screen_id == "S03" and c.priority == "P" for c in cases)  # broken page gets a check
    assert not any(s.element_id == "S01-E05" for c in cases for s in c.steps)  # never destructive
    assert screens[0].name == "Contact us"


class _FakeModels:
    def __init__(self, payload):
        self.payload, self.calls = payload, 0

    def generate_content(self, model, contents, config):
        self.calls += 1
        if isinstance(self.payload, Exception):
            raise self.payload
        return SimpleNamespace(text=json.dumps(self.payload))


def test_gemini_plan_is_validated_and_bad_steps_rejected():
    payload = {"screen_name": "Contact form", "purpose": "Send a message.", "test_cases": [
        {"title": "Empty email invalid", "category": "validation", "priority": "P",
         "expected_result": "Leaving 'Email' empty marks the field invalid.",
         "steps": [{"action": "goto", "screen_id": "S01"}, {"action": "fill", "element_id": "S01-E01", "value": ""},
                   {"action": "expect_invalid", "element_id": "S01-E01"}]},
        {"title": "Hallucinated", "category": "positive", "priority": "", "expected_result": "x",
         "steps": [{"action": "click", "element_id": "S01-E42"}]},
        {"title": "Delete it", "category": "negative", "priority": "", "expected_result": "x",
         "steps": [{"action": "click", "element_id": "S01-E05"}]},
    ]}
    designer = GeminiDesigner("k", "m", client=SimpleNamespace(models=_FakeModels(payload)))
    screens, cases, warnings = generate(_screens(), designer)
    gemini_cases = [c for c in cases if c.source == "gemini"]
    assert [c.title for c in gemini_cases] == ["Empty email invalid"]
    assert screens[0].name == "Contact form"
    assert sum("Rejected" in w for w in warnings) == 2


def test_gemini_failure_falls_back_to_heuristics():
    designer = GeminiDesigner("k", "m", client=SimpleNamespace(models=_FakeModels(RuntimeError("quota"))))
    _, cases, warnings = generate(_screens(), designer)
    assert cases and all(c.source == "heuristic" for c in cases)
    assert any("Gemini failed" in w for w in warnings)


def test_prompt_marks_destructive_and_sensitive():
    p = build_prompt(_screens()[0], _screens())
    assert "DESTRUCTIVE" in p and "SENSITIVE" in p and "S01-E06" in p


def test_validator_rejects_unsupported_assumptions():
    screens = _screens()
    goto = TestStep(action="goto", screen_id="S01")
    # text that never appeared anywhere during exploration
    guessed = _case(goto, TestStep(action="expect_text", value="Your message was sent successfully"))
    assert any("never seen" in i for i in validate_case(guessed, screens))
    seen = _case(goto, TestStep(action="expect_text", value="contact US"))  # heading, case-insensitive
    assert validate_case(seen, screens) == []
    # navigation that was not observed (button click does not navigate)
    nav = _case(goto, TestStep(action="click", element_id="S01-E04"), TestStep(action="expect_url", screen_id="S02"))
    assert any("never observed" in i for i in validate_case(nav, screens))
    # expect_invalid for a value no discovered constraint rejects
    rule = _case(goto, TestStep(action="fill", element_id="S01-E02", value="spam spam spam"),
                 TestStep(action="expect_invalid", element_id="S01-E02"))
    assert any("business-rule" in i for i in validate_case(rule, screens))
    ok = _case(goto, TestStep(action="fill", element_id="S01-E02", value="short"),
               TestStep(action="expect_invalid", element_id="S01-E02"))  # minlength=10
    assert validate_case(ok, screens) == []


def test_duplicate_titles_rejected():
    from app.steps import accept_drafts
    a = TestCaseDraft(title="Email required", category="validation", priority="P",
                      expected_result="Leaving 'Email' empty marks it invalid.",
                      steps=[TestStep(action="goto", screen_id="S01"), TestStep(action="fill", element_id="S01-E01", value=""),
                             TestStep(action="expect_invalid", element_id="S01-E01")])
    b = a.model_copy(update={"title": "EMAIL  required", "priority": ""})
    cases, rejected = accept_drafts([("S01", a, "gemini"), ("S01", b, "gemini")], _screens())
    assert len(cases) == 1 and cases[0].priority == "P" and "duplicate" in rejected[0]


class _FlakyModels:
    """503 once, then a valid plan with usage metadata."""

    def __init__(self, payload):
        self.payload, self.calls = payload, 0

    def generate_content(self, model, contents, config):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("503 UNAVAILABLE. high demand")
        usage = SimpleNamespace(prompt_token_count=1000, candidates_token_count=200, total_token_count=1200)
        return SimpleNamespace(text=json.dumps(self.payload), usage_metadata=usage)


def test_gemini_retries_transient_errors_and_counts_tokens(monkeypatch):
    payload = {"screen_name": "Contact", "purpose": "p", "test_cases": [
        {"title": "Email required", "category": "validation", "priority": "P",
         "expected_result": "Leaving 'Email' empty marks it invalid.",
         "steps": [{"action": "goto", "screen_id": "S01"}, {"action": "fill", "element_id": "S01-E01", "value": ""},
                   {"action": "expect_invalid", "element_id": "S01-E01"}]}]}
    sleeps = []
    designer = GeminiDesigner("k", "m", client=SimpleNamespace(models=_FlakyModels(payload)), sleep=sleeps.append)
    stats = {}
    generate(_screens(), designer, stats=stats)
    g = stats["gemini"]
    assert g["retries"] == 1 and g["failures"] == 0 and sleeps == [3.0]
    assert g["prompt_tokens"] == 1000 and g["output_tokens"] == 200
    assert stats["proposed"]["gemini"] == 1 and stats["valid_pct"]["gemini"] == 100.0
    assert stats["fallback_screens"] == []

    from app.ai import estimate_cost
    monkeypatch.delenv("GEMINI_PRICE_INPUT_PER_M", raising=False)
    assert estimate_cost(g)["usd"] is None
    monkeypatch.setenv("GEMINI_PRICE_INPUT_PER_M", "1.0")
    monkeypatch.setenv("GEMINI_PRICE_OUTPUT_PER_M", "2.0")
    assert estimate_cost(g)["usd"] == 0.0014


def test_prompt_describes_ui_states():
    screens = _screens()
    state = screens[1].model_copy(update={"kind": "state", "parent_id": "S01", "trigger_label": "Billing", "entry": ["S01-E04"]})
    p = build_prompt(state, screens)
    assert "UI state" in p and "'Billing'" in p


def test_screen_id_click_repaired_only_when_unambiguous():
    from app.steps import accept_drafts
    screens = _screens()

    def nav(target):
        return TestCaseDraft(title=f"Go to {target}", category="navigation",
                             expected_result=f"The browser is on '{target}'.",
                             steps=[TestStep(action="goto", screen_id="S01"),
                                    TestStep(action="click", element_id=target),
                                    TestStep(action="expect_url", screen_id=target)])

    repairs: list[str] = []
    cases, rejected = accept_drafts([("S01", nav("S02"), "gemini"), ("S01", nav("S03"), "gemini")], screens,
                                    repairs=repairs)
    assert [s.element_id for s in cases[0].steps] == [None, "S01-E06", None]  # the only link to S02
    assert repairs == ["[S01/gemini] 'Go to S02': click S02 -> S01-E06 ('About')"]
    assert len(rejected) == 1 and "unknown element 'S03'" in rejected[0]  # nothing navigates to S03

    # two links to S02 -> ambiguous -> not repaired, rejected
    extra = screens[0].elements[5].model_copy(update={"id": "S01-E07", "label": "About us"})
    screens[0].elements.append(extra)
    repairs.clear()
    cases, rejected = accept_drafts([("S01", nav("S02"), "gemini")], screens, repairs=repairs)
    assert not cases and not repairs and "unknown element 'S02'" in rejected[0]


def test_prompt_explains_id_formats():
    p = build_prompt(_screens()[0], _screens())
    assert 'Never put a screen id in "element_id"' in p and "S01-E05" in p
