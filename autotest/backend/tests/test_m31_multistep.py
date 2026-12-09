"""Phase 8g: multi-step workflows in full coverage.

* States of states: controls that only an opened menu shows are tried in turn (menu -> submenu -> item), up to
  MAX_CHAIN actions from the page; deeper ones are listed as not explored.
* Fill, then Next: a step of a multi-step form is filled with harmless sample values (never passwords) and its
  "Next" pressed, so the following steps are explored and tested too.
* The generated suite repeats the same chain of actions and passes against the same page; the wizard's final
  button posts to the server, so exploring never completes it.
"""
from __future__ import annotations

import pytest

from app import codegen, executor, samples
from app.explorer import MAX_CHAIN, explore
from app.generator import generate
from app.models import Element, LocatorSpec, Screen
from app.safety import validate_target
from app.steps import state_after
from tests.test_m28_controls import _serve

APP = b"""<!doctype html><html><head><title>Workflows</title></head><body>
<h1>Workflows</h1>

<nav>
  <button aria-expanded=false onclick="show('m1', this)">Products</button>
  <div id=m1 hidden><p>Product categories</p>
    <button aria-expanded=false onclick="show('m2', this)">Laptops</button>
    <div id=m2 hidden><p>Laptop range</p>
      <button aria-expanded=false onclick="show('m3', this)">Show specs</button>
      <div id=m3 hidden><p>Specs: 16 GB RAM</p>
        <button aria-expanded=false onclick="show('m4', this)">More details</button>
        <div id=m4 hidden><p>Extended details</p></div>
      </div>
    </div>
  </div>
</nav>

<section id=step1>
  <h2>Step 1 of 3: About you</h2>
  <label for=name>Full name</label> <input id=name required>
  <label for=email>Email</label> <input id=email type=email required>
  <label for=country>Country</label>
  <select id=country><option value="">Select a country</option><option>India</option><option>France</option></select>
  <label for=pw>Choose a password</label> <input id=pw type=password>
  <button type=button onclick="next1()">Next</button>
  <p id=err1></p>
</section>
<section id=step2 hidden>
  <h2>Step 2 of 3: Delivery</h2>
  <label for=when>Delivery date</label> <input id=when placeholder="dd/mm/yyyy">
  <label><input id=agree type=checkbox required> I agree to the delivery terms</label>
  <button type=button onclick="next2()">Next</button>
  <p id=err2></p>
</section>
<section id=step3 hidden>
  <h2>Step 3 of 3: Review</h2>
  <p id=review></p>
  <button type=button onclick="fetch('/orders', {method: 'POST'})">Place order</button>
</section>

<script>
function show(id, b) { const d = document.getElementById(id); d.hidden = !d.hidden;
  b.setAttribute('aria-expanded', !d.hidden); }
let pw = '';
function next1() {
  const n = document.getElementById('name'), e = document.getElementById('email'),
        c = document.getElementById('country');
  pw = document.getElementById('pw').value;
  if (!n.value || !e.checkValidity() || !e.value || !c.value) {
    document.getElementById('err1').textContent = 'Please complete step 1'; return; }
  document.getElementById('step1').hidden = true; document.getElementById('step2').hidden = false;
  document.getElementById('review').textContent = 'Deliver to ' + n.value + ' in ' + c.value;
}
function next2() {
  const ok = /^\\d{2}\\/\\d{2}\\/\\d{4}$/.test(document.getElementById('when').value)
             && document.getElementById('agree').checked;
  if (!ok) { document.getElementById('err2').textContent = 'Please complete step 2'; return; }
  document.getElementById('step2').hidden = true; document.getElementById('step3').hidden = false;
}
</script></body></html>"""


@pytest.fixture(scope="module")
def explored(tmp_path_factory):
    server, port = _serve({"/": APP})
    out = tmp_path_factory.mktemp("workflows")
    target = validate_target(f"http://127.0.0.1:{port}/", authorized=False)
    gaps: dict = {}
    screens = explore(target.url, target.origin, out / "screens", max_screens=40, coverage="full",
                      probe_workers=4, time_budget_s=400, gaps=gaps)
    yield target, screens, gaps, out
    server.shutdown()


def _chain(screens, state):
    by_id = {s.id: s for s in screens}
    n = 0
    while state.kind == "state":
        n += 1
        state = by_id[state.parent_id]
    return n


def _with_text(screens, text):
    return [s for s in screens if s.kind == "state" and any(text in t for t in s.appeared)]


def test_nested_menu_is_explored_three_levels_deep(explored):
    _t, screens, gaps, _o = explored
    specs = _with_text(screens, "Specs: 16 GB RAM")
    assert specs, [(s.id, s.trigger_label, s.appeared) for s in screens]
    assert _chain(screens, specs[0]) == 3  # Products -> Laptops -> Show specs
    assert not _with_text(screens, "Extended details")  # a fourth action is beyond the limit ...
    deeper = gaps["deeper_states"]["items"]  # ... and is listed, not silently dropped
    assert any(g["after"] == "Show specs" and str(MAX_CHAIN) in g["reason"] for g in deeper), deeper


def test_wizard_steps_are_filled_and_followed(explored):
    _t, screens, _g, _o = explored
    page = screens[0]
    step2 = [s for s in _with_text(screens, "Step 2 of 3") if s.fills]
    assert step2 and step2[0].parent_id == page.id and step2[0].trigger_label == "Next"
    labels = {e.id: e.label for e in page.elements}
    filled = {labels[k]: v for k, v in step2[0].fills.items()}
    assert filled == {"Full name": "AutoTest", "Email": "autotest@example.test", "Country": "India"}
    assert "Choose a password" not in filled  # passwords are never filled
    step3 = [s for s in _with_text(screens, "Step 3 of 3") if s.fills]
    assert step3 and step3[0].parent_id == step2[0].id
    s2 = {e.id: e.label for e in step2[0].elements}
    assert {s2[k] for k in step3[0].fills} == {"Delivery date", "I agree to the delivery terms"}
    # without the values, Next only shows the form's own message: a separate, plain-click state
    assert _with_text(screens, "Please complete step 1")
    # "Place order" (it would post the order) is a payment/destructive control: never clicked
    order = next(e for s in screens for e in s.elements if e.label == "Place order")
    assert order.destructive
    assert not any(s.trigger_label == "Place order" for s in screens if s.kind == "state")


def test_generated_suite_repeats_the_chains_and_passes(explored):
    target, screens, _g, out = explored
    screens, cases, _w = generate(screens, None, lambda m: None, coverage="full")
    titles = [c.title for c in cases]
    assert any("(after clicking 'Products' then clicking 'Laptops')" in t for t in titles), titles
    wizard = [c for c in cases if "filling" in c.title and "Step 3 of 3" in c.title]
    assert wizard, titles
    picked = [c for c in cases if not c.requires_writes and c.automation != "manual"]
    suite = codegen.build_suite(picked, screens, target.origin, out / "suite")
    source = (suite / "test_generated.py").read_text()
    assert ", 'India')" in source and "choose(page, " in source and ".check()" in source
    assert "password" not in source.lower().replace("choose a password", "")
    results, _ = executor.execute(suite, picked, timeout_s=600, write_mode="read_only", origin=target.origin)
    bad = [(r.test_case_id, r.outcome, r.message) for r in results if r.outcome != "passed"]
    assert not bad, bad
    assert any(r.test_case_id == wizard[0].id and r.outcome == "passed" for r in results)


# ---- pure helpers -------------------------------------------------------------------------------
def _el(kind="input", **kw):
    return Element(id="S01-E01", kind=kind, locator=LocatorSpec(strategy="css", value="#x"), **kw)


@pytest.mark.parametrize("kw, value", [
    ({}, "AutoTest"),
    ({"input_type": "email"}, "autotest@example.test"),
    ({"input_type": "password", "sensitive": True}, None),
    ({"input_type": "number", "min_value": 5}, "5"),
    ({"placeholder": "dd/mm/yyyy"}, "15/01/2030"),
    ({"max_length": 4}, "Auto"),
    ({"disabled": True}, None),
])
def test_field_values(kw, value):
    assert samples.field_value(_el(**kw)) == value


def test_field_values_for_choices():
    assert samples.field_value(_el("select", options=["Select a country", "India"])) == "India"
    assert samples.field_value(_el("checkbox", required=True)) == "check"
    assert samples.field_value(_el("checkbox")) is None  # optional boxes are left as they are
    assert samples.field_value(_el("file")) is None


@pytest.mark.parametrize("label, is_next", [
    ("Next", True), ("Continue", True), ("Next step", True), ("Go to step 3", True), ("→", True),
    ("Proceed", True), ("Nextcloud", False), ("Submit", False), ("Show next 10", False),
])
def test_next_buttons(label, is_next):
    assert bool(samples.NEXT_TEXT.search(label)) is is_next


def test_state_after_needs_the_same_fills():
    def st(id_, fills):
        return Screen(id=id_, url="u", path="/", kind="state", parent_id="S01", entry=["S01-E09"], fills=fills)
    screens = [st("S02", {}), st("S03", {"S01-E01": "AutoTest"}), st("S04", {"S01-E01": "AutoTest", "S01-E02": "India"})]
    assert state_after(screens, "S01", "S01-E09", "click", None) == "S02"
    assert state_after(screens, "S01", "S01-E09", "click", None, {"S01-E01": "AutoTest"}) == "S03"
    assert state_after(screens, "S01", "S01-E09", "click", None,
                       {"S01-E01": "AutoTest", "S01-E02": "India"}) == "S04"
    assert state_after(screens, "S01", "S01-E09", "click", None, {"S01-E01": "other"}) == "S02"
