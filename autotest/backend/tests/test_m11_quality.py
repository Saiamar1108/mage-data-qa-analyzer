"""Phase 2 regression tests: what a passing case proves, wording, echo checks and new deterministic cases."""

from app import heuristics
from app.codegen import render_tests
from app.models import Element, LocatorSpec, Screen, TestCaseDraft, TestStep
from app.quality import verification_level, wording_issues
from app.steps import accept_drafts, review_issues, validate_case


def _el(sid, n, kind, label, strategy="role", **kw):
    return Element(id=f"{sid}-E{n:02d}", kind=kind, label=label,
                   locator=LocatorSpec(strategy=strategy, role=kind if strategy == "role" else None,
                                       value=label or f"#f{n}"), **kw)


def _screens():
    home = Screen(id="S01", url="http://h/", path="/", headings=["Welcome to DemoShop"], name="Home", elements=[
        _el("S01", 1, "link", "About us", href="http://h/about", target_screen_id="S02"),
        _el("S01", 2, "input", "Search", form_action="/search", form_method="get"),
        _el("S01", 3, "button", "Go", form_action="/search", form_method="get"),
        _el("S01", 4, "link", "Cart (0)", global_nav=True),
        _el("S01", 5, "button", "Add to cart", writes=True, form_action="/cart/add", form_method="post"),
    ])
    home.elements[3].locator.name_pattern = r"^Cart \(\d+\)$"
    about = Screen(id="S02", url="http://h/about", path="/about", headings=["About DemoShop"], name="About")
    form = Screen(id="S03", url="http://h/contact", path="/contact", headings=["Contact"], name="Contact", elements=[
        _el("S03", 1, "input", "Email", input_type="email", required=True, form_action="/contact", form_method="post"),
        _el("S03", 2, "select", "Topic", options=["General", "Billing"], form_action="/contact", form_method="post"),
        _el("S03", 3, "input", "", strategy="css", form_action="/contact", form_method="post"),
        _el("S03", 4, "input", "Quantity", input_type="number", min_value=1, max_value=5, form_action="/contact",
            form_method="post"),
        _el("S03", 5, "input", "Code", pattern="[A-Z]{3}", form_action="/contact", form_method="post"),
    ])
    results = Screen(id="S04", url="http://h/search?q=pen", path="/search?q=pen", headings=["Results"],
                     via={"form_action": "/search", "value": "pen", "kind": "results"},
                     elements=[_el("S04", 1, "link", "Green pen", href="http://h/p/1")])
    return [home, about, form, results]


def _case(*steps, title="Fixture case under test", expected="The checked element shows the 'fixture' state.",
          category="functional"):
    return TestCaseDraft(title=title, category=category, steps=[TestStep(**s) for s in steps], expected_result=expected)


G = lambda sid: {"action": "goto", "screen_id": sid}  # noqa: E731


# ---- verification levels -------------------------------------------------------------
def test_levels_distinguish_presence_state_interaction_navigation_and_outcome():
    sc = _screens()
    presence = _case(G("S01"), {"action": "expect_visible", "element_id": "S01-E01"})
    state = _case(G("S03"), {"action": "expect_invalid", "element_id": "S03-E01"})
    interaction = _case(G("S03"), {"action": "fill", "element_id": "S03-E01", "value": "x"},
                        {"action": "expect_invalid", "element_id": "S03-E01"})
    navigation = _case(G("S01"), {"action": "click", "element_id": "S01-E01"}, {"action": "expect_url", "screen_id": "S02"})
    search = _case(G("S01"), {"action": "fill", "element_id": "S01-E02", "value": "pen"},
                   {"action": "click", "element_id": "S01-E03"}, {"action": "expect_url", "screen_id": "S04"},
                   {"action": "expect_visible", "element_id": "S04-E01"})
    write = _case(G("S01"), {"action": "click", "element_id": "S01-E05"},
                  {"action": "expect_number", "element_id": "S01-E04", "value": "+1"})
    assert [verification_level(c, sc) for c in (presence, state, interaction, navigation, search, write)] == \
        ["presence", "state", "interaction", "navigation", "outcome", "outcome"]


def test_accepted_cases_carry_objective_severity_criteria_and_trace():
    sc = _screens()
    nav = _case(G("S01"), {"action": "click", "element_id": "S01-E01"}, {"action": "expect_url", "screen_id": "S02"},
                title="'About us' opens About", expected="Clicking 'About us' opens /about.", category="navigation")
    [case], rejected = accept_drafts([("S01", nav, "heuristic")], sc)
    assert rejected == []
    assert case.verification_level == "navigation"
    assert case.verifies == ["the browser is on /about"]
    assert case.trace == ["S01", "S01-E01", "S02"]
    assert case.objective == "Verify that clicking 'About us' opens /about."
    assert case.severity == "minor"


# ---- wording ---------------------------------------------------------------------------
def test_vague_titles_and_expected_results_are_rejected():
    sc = _screens()
    steps = (G("S03"), {"action": "fill", "element_id": "S03-E01", "value": ""},
             {"action": "expect_invalid", "element_id": "S03-E01"})
    vague = [
        _case(*steps, title="Check whether the button works"),
        _case(*steps, title="Email field validation", expected="Works as expected."),
        _case(*steps, title="Email field validation", expected="It should work"),
        _case(*steps, title="Test", expected="Leaving 'Email' empty marks it invalid."),
    ]
    for case in vague:
        assert wording_issues(case, sc), case
        assert review_issues(case, sc)
    good = _case(*steps, title="Email is required", expected="Leaving 'Email' empty marks the field invalid.")
    assert review_issues(good, sc) == []
    # stored cases are not re-judged on wording at run time (codegen only validates steps)
    assert validate_case(vague[0], sc) == []


# ---- checks that cannot fail -----------------------------------------------------------
def test_select_then_read_back_is_rejected_as_an_echo():
    sc = _screens()
    echo = _case(G("S03"), {"action": "select", "element_id": "S03-E02", "value": "Billing"},
                 {"action": "expect_value", "element_id": "S03-E02", "value": "Billing"})
    assert any("only reads back" in i for i in validate_case(echo, sc))


def test_accessible_name_check_only_for_elements_not_located_by_their_name():
    sc = _screens()
    by_label = _case(G("S03"), {"action": "expect_accessible_name", "element_id": "S03-E01"})
    by_css = _case(G("S03"), {"action": "expect_accessible_name", "element_id": "S03-E03"})
    assert any("tautological" in i for i in validate_case(by_label, sc))
    assert validate_case(by_css, sc) == []
    assert verification_level(by_css, sc) == "state"


# ---- deterministic generation ------------------------------------------------------------
def test_pattern_violation_is_checked_against_the_pattern():
    assert heuristics.pattern_violation("[A-Z]{3}") == "!!"
    assert heuristics.pattern_violation("[!]+") == "a b"  # '!!' would match, so it is not used
    assert heuristics.pattern_violation(".*") is None  # nothing can violate it: no case
    assert heuristics.pattern_violation("([") is None  # invalid pattern: no case


def test_heuristics_add_boundaries_accessibility_and_destination_content():
    sc = _screens()
    form_cases = heuristics.cases_for_screen(sc[2], "S01", sc)
    titles = [c.title for c in form_cases]
    assert "Quantity minimum boundary: 1 accepted, 0 rejected" in titles
    assert "Quantity maximum boundary: 5 accepted, 6 rejected" in titles
    assert any(c.category == "accessibility" for c in form_cases)
    assert not any("ignores leading and trailing spaces" in t for t in titles)  # tested the browser, not the app
    assert not any(t.startswith("Choose ") for t in titles)  # select echo removed
    pattern = next(c for c in form_cases if "pattern" in c.expected_result)
    assert pattern.steps[1].value == "!!"

    nav = next(c for c in heuristics.cases_for_screen(sc[0], "S01", sc) if c.category == "navigation")
    assert [s.action for s in nav.steps] == ["goto", "click", "expect_url", "expect_text"]
    assert nav.steps[-1].value == "About DemoShop"

    accepted, rejected = accept_drafts([("S03", c, "heuristic") for c in form_cases], sc)
    assert accepted and not [r for r in rejected if "duplicate" not in r], rejected
    assert all(c.verification_level and c.verifies and c.trace and c.objective and c.severity for c in accepted)


def test_generated_script_documents_what_a_pass_proves():
    sc = _screens()
    draft = _case(G("S03"), {"action": "expect_accessible_name", "element_id": "S03-E03"},
                  title="Unlabelled field exposes an accessible name",
                  expected="The '#f3' field has a non-empty accessible name.", category="accessibility")
    [case], _ = accept_drafts([("S03", draft, "heuristic")], sc)
    source = render_tests([case], sc)
    assert "expect_accessible_name(" in source
    assert "proves=state" in source and "Verifies:" in source
