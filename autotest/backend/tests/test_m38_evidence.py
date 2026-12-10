"""Run 36 audit regressions: a passing check must be able to fail when the action did nothing.

The audit of the Mage run found passes that proved nothing: "navigates" checks of an address that never
changes (single-page app), checks of controls or text that were already shown before the action, a value the
page was still loading credited to whatever was tried next, timing-dependent "Loading..." checks, two-digit
texts that match anywhere, and titles claiming behaviour no check observed.
"""

from playwright.sync_api import sync_playwright

from app.ai import build_prompt
from app.heuristics import cases_for_screen, effect_cases
from app.models import Element, LocatorSpec, Screen, TestCaseDraft, TestStep
from app.pagewait import _LOADING_GONE_JS
from app.quality import claim_issues
from app.steps import background_values, evidence_text, review_issues, validate_case

G = lambda sid: TestStep(action="goto", screen_id=sid)  # noqa: E731


def _el(sid, n, kind, label, css=None, **kw):
    loc = LocatorSpec(strategy="css", value=css) if css else (
        LocatorSpec(strategy="role", role=kind, value=label) if kind in ("button", "link")
        else LocatorSpec(strategy="placeholder", value=label))
    return Element(id=f"{sid}-E{n:02d}", kind=kind, label=label, locator=loc, **kw)


def _draft(*steps, title="Fixture case under test", category="functional"):
    return TestCaseDraft(title=title, category=category, steps=list(steps),
                         expected_result="The page shows the 'fixture' result.")


def _app():
    """A single-page app: the roles list (S01) and states of the same address opened from it."""
    page = Screen(id="S01", url="http://h/app/roles", path="/app/roles", headings=["Roles"],
                  texts=["Roles", "Showing 17 of 17 roles", "Auditor", "Translator"], elements=[
                      _el("S01", 1, "button", "Create New Role", target_screen_id="S02"),
                      _el("S01", 2, "input", "Search", css="#roleSearch"),
                      _el("S01", 3, "button", "Save"),
                      _el("S01", 4, "select", "Enabled", css="#enabled", options=["Yes", "No"]),
                      _el("S01", 5, "button", "Delete Role", disabled=True),
                  ])
    created = Screen(id="S02", url=page.url, path=page.path, kind="state", parent_id="S01", entry=["S01-E01"],
                     trigger_label="Create New Role", trigger_action="click", headings=["Roles"],
                     texts=["Roles", "< New Role >", "Discard"], appeared=["< New Role >", "Discard"],
                     elements=[_el("S02", 1, "button", "Save"), _el("S02", 2, "button", "Discard"),
                               _el("S02", 3, "select", "Enabled", css="#enabled", options=["Yes", "No"])])
    searched = Screen(id="S03", url=page.url, path=page.path, kind="state", parent_id="S01", entry=["S01-E02"],
                      trigger_label="Search", trigger_action="fill", trigger_value="Audit",
                      texts=["Roles", "Showing 1 of 17 roles", "Auditor"], appeared=["Showing 1 of 17 roles"],
                      disappeared=["Translator"],
                      elements=[_el("S03", 1, "input", "Search", css="#roleSearch")])
    return [page, created, searched]


# ---- checks that would pass if the action did nothing ---------------------------------------------
def test_same_address_navigation_is_rejected():
    case = _draft(G("S01"), TestStep(action="click", element_id="S01-E01"), TestStep(action="expect_url", screen_id="S02"),
                  title="Create New Role navigates to S02")
    # the generated check compares the address without its query, so the same path proves nothing
    assert any("would also pass if the click did nothing" in i for i in validate_case(case, _app()))
    then = _draft(G("S01"), TestStep(action="click", element_id="S01-E01"), TestStep(action="expect_url", screen_id="S02"),
                  TestStep(action="expect_text", value="< New Role >"), title="Create New Role opens the new role form")
    assert validate_case(then, _app()) == []


def test_checks_of_controls_already_shown_before_typing_are_rejected():
    for check in (TestStep(action="expect_accessible_name", element_id="S01-E02"),
                  TestStep(action="expect_visible", element_id="S01-E03"),
                  TestStep(action="expect_disabled", element_id="S01-E05")):
        case = _draft(G("S01"), TestStep(action="fill", element_id="S01-E02", value="Audit"), check)
        assert any("would also pass if the action did nothing" in i for i in validate_case(case, _app())), check


def test_text_already_listed_does_not_prove_a_filter():
    already = _draft(G("S01"), TestStep(action="fill", element_id="S01-E02", value="Audit"),
                     TestStep(action="expect_text", value="Auditor"))
    assert any("would also pass" in i for i in validate_case(already, _app()))
    result = _draft(G("S01"), TestStep(action="fill", element_id="S01-E02", value="Audit"),
                    TestStep(action="expect_text", value="Showing 1 of 17 roles"))
    assert validate_case(result, _app()) == []


def test_a_state_is_checked_against_the_page_before_the_action_that_opened_it():
    # 'Save' with the same name was already on the page: finding it proves nothing about the panel
    old = _draft(G("S02"), TestStep(action="expect_visible", element_id="S02-E01"))
    assert any("clicking 'Create New Role'" in i for i in validate_case(old, _app()))
    heading = _draft(G("S02"), TestStep(action="expect_text", value="Roles"))
    assert any("would also pass" in i for i in validate_case(heading, _app()))
    new = _draft(G("S02"), TestStep(action="expect_visible", element_id="S02-E02"))
    assert validate_case(new, _app()) == []


def test_plain_presence_checks_without_an_action_stay_valid():
    case = _draft(G("S01"), TestStep(action="expect_visible", element_id="S01-E03"))
    assert validate_case(case, _app()) == []


# ---- a page still loading ------------------------------------------------------------------------
def _loading_parent():
    """After 'Yes' the users page reloads: every action tried next 'sets' Username to the loaded user."""
    parent = Screen(id="S10", url="http://h/app/users", path="/app/users", kind="page", texts=["Users"],
                    elements=[_el("S10", 1, "input", "Username", css="#user"),
                              _el("S10", 2, "input", "Email", css="#email"),
                              _el("S10", 3, "select", "Type", css="#type", options=["All", "Admin"]),
                              _el("S10", 4, "input", "Lifespan", css="#life", input_type="number")])
    kids = []
    for n, (eid, action, value) in enumerate([("S10-E02", "fill", "x"), ("S10-E03", "select", "Admin"),
                                              ("S10-E04", "fill", "7"), ("S10-E02", "fill", "")], start=11):
        sid = f"S{n}"
        kids.append(Screen(id=sid, url=parent.url, path=parent.path, kind="state", parent_id="S10", entry=[eid],
                           trigger_label="x", trigger_action=action, trigger_value=value, texts=["Users"],
                           elements=[_el(sid, 1, "input", "Username", css="#user"),
                                     _el(sid, 4, "input", "Lifespan", css="#life", input_type="number")],
                           value_changes={f"{sid}-E01": "ADMIN1", f"{sid}-E04": "90"}))
    kids[1].appeared = ["Showing 0 of 0 users"]
    return [parent, *kids]


def test_values_the_page_was_still_loading_are_not_credited_to_the_action():
    screens = _loading_parent()
    assert len(background_values({s.id: s for s in screens}, "S10")) == 2
    case = _draft(G("S10"), TestStep(action="select", element_id="S10-E03", value="Admin"),
                  TestStep(action="expect_value", element_id="S12-E01", value="ADMIN1"))
    assert any("still loading" in i for i in validate_case(case, screens))
    # reading back what the case itself typed is judged by the read-back rules, not as a loading artefact
    typed = _draft(G("S10"), TestStep(action="fill", element_id="S10-E04", value="90"),
                   TestStep(action="expect_value", element_id="S10-E04", value="90"))
    assert not any("still loading" in i for i in validate_case(typed, screens))


def test_effect_cases_drop_loading_values_and_unspecific_texts():
    screens = _loading_parent()
    screens[2].appeared = ["Showing 0 of 0 users", "Loading...", "10"]
    titles = [d.title for _sid, d in effect_cases(screens)]
    assert not any("ADMIN1" in t or "'90'" in t for t in titles)
    assert any("Showing 0 of 0 users" in t for t in titles)
    assert not any("Loading" in t or "'10'" in t for t in titles)


def test_a_state_screen_opens_case_needs_text_the_page_did_not_show_before():
    screens = _app()
    titles = [d.title for d in cases_for_screen(screens[1], "S01", screens)]
    assert not any(t.endswith("screen opens") for t in titles)


def test_loading_messages_and_short_fragments_are_not_evidence():
    assert not evidence_text("Loading...") and not evidence_text("Please wait…") and not evidence_text("10")
    assert evidence_text("Showing 1 of 17 roles") and evidence_text("Save") and evidence_text("$10.00")
    screens = _app()
    screens[1].appeared.append("Loading...")
    screens[1].texts.append("Loading...")
    case = _draft(G("S01"), TestStep(action="click", element_id="S01-E01"), TestStep(action="expect_text", value="Loading..."))
    assert any("loading message" in i for i in validate_case(case, screens))


# ---- titles that claim more than the checks show -----------------------------------------------
def test_titles_may_only_claim_what_the_checks_show():
    screens = _app()

    def claims(title, *steps):
        return claim_issues(_draft(G("S01"), *steps, title=title), screens)

    a11y = TestStep(action="expect_accessible_name", element_id="S01-E04")
    assert claims("Enabled select has the correct options", a11y)
    assert claims("Search filters the roles list", a11y)
    assert claims("Reset Password button is marked sensitive", a11y)
    assert claims("Enabled shows Yes selected by default",
                  TestStep(action="click", element_id="S01-E01"), a11y)
    assert claims("Create New Role navigates to the form", TestStep(action="click", element_id="S01-E01"),
                  TestStep(action="expect_text", value="< New Role >"))
    # quoted labels are not claims, and backed claims pass
    assert not claims("'Filter' select exposes an accessible name", a11y)
    assert not claims("Search filters the roles list to 'Auditor'",
                      TestStep(action="fill", element_id="S01-E02", value="Audit"),
                      TestStep(action="expect_no_text", value="Translator"))
    assert not claims("Delete Role is disabled by default", TestStep(action="expect_disabled", element_id="S01-E05"))
    case = _draft(G("S01"), a11y, title="Enabled select has the correct options")
    assert review_issues(case, screens)


def test_prompt_marks_controls_that_keep_the_address():
    prompt = build_prompt(_app()[0], _app())
    assert "S01-E01 | button | 'Create New Role' | opens=S02" in prompt
    assert "navigates_to=S02" not in prompt


# ---- waiting for a page that only says "Loading..." ---------------------------------------------
def test_loading_text_overlay_counts_as_still_loading():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content("<main><p>Users</p><div id=o>Loading...</div></main>")
        assert page.evaluate(_LOADING_GONE_JS) is False
        page.evaluate("document.getElementById('o').style.opacity = '0'")
        assert page.evaluate(_LOADING_GONE_JS) is True  # an invisible leftover never stalls the wait
        page.set_content("<main><p>Loading users is quick</p><button>Load more</button></main>")
        assert page.evaluate(_LOADING_GONE_JS) is True  # ordinary text that mentions loading
        browser.close()
