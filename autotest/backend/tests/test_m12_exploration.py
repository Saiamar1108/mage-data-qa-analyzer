"""Phase 3: filter forms are explored and their tests verify filtering, not just that a select exists."""

import threading

from app import heuristics
from app.codegen import render_tests
from app.executor import execute
from app.codegen import build_suite
from app.explorer import _filter_targets, explore
from app.models import Element, LocatorSpec, ReviewStatus, Screen, TestCaseDraft, TestStep
from app.quality import verification_level
from app.safety import validate_target
from app.steps import accept_drafts, validate_case


def test_filter_targets_submit_like_the_browser():
    form = {"action": "http://h/list", "hidden": [["lang", "en"]], "selects": [
        {"name": "stock", "label": "Availability", "options": [
            {"value": "", "text": "All", "selected": True}, {"value": "in", "text": "In stock", "selected": False}]},
        {"name": "sort", "label": "Sort", "options": [
            {"value": "name", "text": "Name", "selected": True}, {"value": "price", "text": "Price", "selected": False},
            {"value": "new", "text": "Newest", "selected": False}, {"value": "old", "text": "Oldest", "selected": False}]},
    ]}
    targets = _filter_targets(form, "/list", "S02")
    urls = [t for t, _ in targets]
    assert urls[0] == "http://h/list?lang=en&stock=in&sort=name"  # other select keeps its current value
    assert "http://h/list?lang=en&stock=&sort=price" in urls
    assert len(targets) == 3  # at most 2 options per select are tried
    assert targets[0][1] == {"form_action": "/list", "field": "stock", "field_label": "Availability",
                             "value": "In stock", "kind": "filter", "from_screen": "S02"}


def _el(sid, n, kind, label, **kw):
    return Element(id=f"{sid}-E{n:02d}", kind=kind, label=label,
                   locator=LocatorSpec(strategy="role", role=kind, value=label), **kw)


def _screens():
    src = Screen(id="S01", url="http://h/list", path="/list", headings=["Products"], elements=[
        _el("S01", 1, "link", "Blue Mug"), _el("S01", 2, "link", "Green Pen"),
        _el("S01", 3, "select", "Availability", options=["All", "In stock"], form_action="http://h/list",
            form_method="get"),
        _el("S01", 4, "button", "Apply", form_action="http://h/list", form_method="get"),
    ])
    res = Screen(id="S02", url="http://h/list?stock=in", path="/list?stock=in", headings=["Products"],
                 via={"form_action": "/list", "field": "stock", "field_label": "Availability", "value": "In stock",
                      "kind": "filter", "from_screen": "S01"},
                 elements=[_el("S02", 1, "link", "Blue Mug")])
    return [src, res]


def test_filter_case_checks_an_item_kept_and_an_item_removed():
    sc = _screens()
    [(sid, draft)] = heuristics.filter_cases(sc)
    assert [s.action for s in draft.steps] == ["goto", "select", "click", "expect_url", "expect_visible",
                                                "expect_no_text"]
    assert draft.steps[-1].value == "Green Pen"
    [case], rejected = accept_drafts([(sid, draft, "heuristic")], sc)
    assert rejected == []
    assert case.verification_level == "outcome"
    assert "the page does not show the text 'Green Pen'" in case.verifies
    assert "expect_no_text(page, 'Green Pen')" in render_tests([case], sc)


def test_no_filter_case_when_nothing_observed_changed():
    sc = _screens()
    sc[1].elements.append(_el("S02", 2, "link", "Green Pen"))  # e.g. a sort: same items, other order
    assert heuristics.filter_cases(sc) == []


def test_expect_no_text_must_be_grounded():
    sc = _screens()
    base = [TestStep(action="goto", screen_id="S01"), TestStep(action="select", element_id="S01-E03", value="In stock"),
            TestStep(action="click", element_id="S01-E04"), TestStep(action="expect_url", screen_id="S02")]

    def case(*extra):
        return TestCaseDraft(title="Filter hides sold-out items", category="functional",
                             expected_result="The 'In stock' list hides 'Green Pen'.",
                             steps=[*base, *[TestStep(**e) for e in extra]])

    assert validate_case(case({"action": "expect_no_text", "value": "Green Pen"}), sc) == []
    never_shown = validate_case(case({"action": "expect_no_text", "value": "Red Notebook"}), sc)
    assert any("never showed" in i for i in never_shown)
    still_shown = validate_case(case({"action": "expect_no_text", "value": "Blue Mug"}), sc)
    assert any("unsupported assumption" in i for i in still_shown)
    no_action = TestCaseDraft(title="Products page lacks a sold-out item", category="functional",
                              expected_result="The 'Products' page has no 'Green Pen'.",
                              steps=[TestStep(action="goto", screen_id="S01"),
                                     TestStep(action="expect_no_text", value="Green Pen")])
    assert validate_case(no_action, sc)
    assert verification_level(case({"action": "expect_no_text", "value": "Green Pen"}), sc) == "outcome"


def test_demo_filter_is_explored_and_its_test_passes(demo_url, tmp_path, monkeypatch):
    """Real browser: the DemoShop availability filter is discovered, and the generated test passes against the
    working filter. The same test fails when the filter is broken (stock filter ignored)."""
    target = validate_target(demo_url, authorized=False)
    start = demo_url.replace("/index.html", "/products.html")
    warnings: list[str] = []
    small = explore(start, target.origin, tmp_path / "small", max_screens=6, interact=False, warnings=warnings)
    # filter variants come after distinct pages; when the budget runs out first, that is reported
    assert not any(s.via and s.via.get("kind") == "filter" for s in small)
    assert any("filter/sort result(s) were explored" in w for w in warnings)
    screens = explore(start, target.origin, tmp_path / "screens", max_screens=25, interact=False)
    filters = [s for s in screens if s.via and s.via.get("kind") == "filter"]
    assert {s.via["value"] for s in filters} == {"In stock only", "Price"}
    drafts = heuristics.filter_cases(screens)
    assert len(drafts) == 1  # only the availability filter changed what was listed; the sort did not
    cases, rejected = accept_drafts([(sid, d, "heuristic") for sid, d in drafts], screens)
    assert not rejected and cases[0].verification_level == "outcome"
    for c in cases:
        c.status = ReviewStatus.APPROVED
    suite = build_suite(cases, screens, target.origin, tmp_path / "tests")
    results, output = execute(suite, cases, timeout_s=120, origin=target.origin)
    assert [r.outcome for r in results] == ["passed"], output[-2000:]

    # mutation: the same approved test against a server whose stock filter is ignored must fail, not pass
    import demo_server
    from conftest import _free_port

    monkeypatch.setenv("DEMO_BROKEN_FILTER", "1")
    port = _free_port()
    server = demo_server.serve(port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        broken_origin = f"http://127.0.0.1:{port}"
        suite = build_suite(cases, screens, broken_origin, tmp_path / "tests-broken")
        results, output = execute(suite, cases, timeout_s=120, origin=broken_origin)
    finally:
        server.shutdown()
    assert [r.outcome for r in results] == ["failed"], output[-2000:]


def test_link_to_another_template_item_is_not_assumed_to_open_the_explored_one():
    """Benchmark regression: on a price-sorted list 'Red Notebook' (/products/2.html) came first, and a case
    claimed it opens the explored 'Blue Mug' page (/products/1.html) because both share the URL template."""
    item = Screen(id="S02", url="http://h/products/1.html", path="/products/1.html", headings=["Blue Mug"])
    lst = Screen(id="S01", url="http://h/list", path="/list", headings=["Products"], elements=[
        _el("S01", 1, "link", "Red Notebook", href="http://h/products/2.html", target_screen_id="S02"),
        _el("S01", 2, "link", "Blue Mug", href="http://h/products/1.html", target_screen_id="S02"),
    ])
    sc = [lst, item]
    wrong = TestCaseDraft(title="'Red Notebook' opens Blue Mug", category="navigation",
                          expected_result="Clicking 'Red Notebook' opens /products/1.html.",
                          steps=[TestStep(action="goto", screen_id="S01"),
                                 TestStep(action="click", element_id="S01-E01"),
                                 TestStep(action="expect_url", screen_id="S02")])
    assert validate_case(wrong, sc)
    nav = [c for c in heuristics.cases_for_screen(lst, "S01", sc) if c.category == "navigation"]
    assert [c.steps[1].element_id for c in nav] == ["S01-E02"]
