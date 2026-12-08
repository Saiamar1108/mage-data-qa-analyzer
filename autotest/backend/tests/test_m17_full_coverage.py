"""Full-coverage exploration: every page first, then every safe control, with the observed effect of each
turned into a test that repeats the action and checks what changed.

The fixture is a small client-side app shaped like real shops (filters without URL changes, steppers,
validation messages on blur, a keyboard slider, href-less pagination, a chat button on every page, a live
clock, an add-to-cart that posts). Generated tests are executed against it, and against a copy whose
filter is broken, to show the checks detect a real defect.
"""

import http.server
import threading
from urllib.parse import urlsplit

import pytest

from app import codegen, explorer, generator
from app.executor import execute
from app.models import ReviewStatus

CHAT = """<button id="chat" onclick="document.getElementById('chatbox').hidden=false">Open chat</button>
<div id="chatbox" hidden role="dialog" aria-modal="true"><p>How can we help?</p>
<button onclick="this.parentElement.hidden=true">Close chat</button></div>
<p>Time <span id="clock"></span></p>
<script>setInterval(() => document.getElementById('clock').textContent = new Date().toISOString(), 200)</script>"""

SHOP = """<!DOCTYPE html><html><head><title>Toolbox shop</title></head><body>
<nav><a href="/">Home</a> <a href="/contact">Contact</a> <a href="/product">Claw Hammer</a></nav>
<h1>All tools</h1>
<label><input type="checkbox" id="f-saw" onchange="filt()"> Saws only</label>
<label for="sort">Sort</label>
<select id="sort" onchange="srt()"><option>Featured</option><option>Name (Z - A)</option></select>
<label for="price-sort">Order by price</label>
<select id="price-sort" onchange="byPrice()"><option>Default</option><option>Price (High - Low)</option></select>
<div role="slider" id="price" aria-label="Max price" aria-valuenow="100" tabindex="0"
     onkeydown="if(event.key==='Home'){this.setAttribute('aria-valuenow','10');filt()}">price</div>
<ul id="items"></ul>
<a class="page" style="cursor:pointer" onclick="page2()">2</a>
CHAT
<script>
const ALL = [["Claw Hammer", "hammer", 12], ["Hand Saw", "saw", 25], ["Bolt Cutters", "cutter", 48]];
let items = ALL.slice();
function draw(list) { document.getElementById('items').innerHTML = list.map(i => '<li>' + i[0] + '</li>').join(''); }
function filt() {
  const sawOnly = document.getElementById('f-saw').checked;
  const max = Number(document.getElementById('price').getAttribute('aria-valuenow'));
  items = BROKEN ? ALL.slice() : ALL.filter(i => (!sawOnly || i[1] === 'saw') && i[2] <= max);
  draw(items);
}
function srt() { draw(items.slice().sort((a, b) => b[0].localeCompare(a[0])).map(i => [i[0] + ' (sorted)', i[1], i[2]])); }
function byPrice() { if (!NOSORT) draw(items.slice().sort((a, b) => b[2] - a[2])); }
function page2() { document.getElementById('items').innerHTML = '<li>Spirit Level</li><li>Tape Measure</li>'; }
draw(items);
</script></body></html>"""

PRODUCT = """<!DOCTYPE html><html><head><title>Claw Hammer</title></head><body>
<nav><a href="/">Home</a> <a href="/contact">Contact</a></nav>
<h1>Claw Hammer</h1><p>Price 12</p>
<button onclick="q.value=Math.max(1,Number(q.value)-1)">Decrease quantity</button>
<label for="qty">Quantity</label><input id="qty" type="number" value="1">
<button onclick="q.value=Number(q.value)+1">Increase quantity</button>
<button onclick="fetch('/api/cart',{method:'POST',body:'{}'}).then(()=>msg.textContent='Added to cart')">Add to cart</button>
<p id="msg"></p>
<button onclick="const d=document.getElementById('details'); d.innerHTML = d.innerHTML ? '' : '<p>Forged steel head</p>'">Details</button>
<div id="details"></div>
CHAT
<script>const q = document.getElementById('qty'), msg = document.getElementById('msg');</script>
</body></html>"""

CONTACT = """<!DOCTYPE html><html><head><title>Contact</title></head><body>
<nav><a href="/">Home</a> <a href="/product">Claw Hammer</a></nav>
<h1>Contact us</h1>
<label for="email">Your email</label><input id="email" type="text">
<p id="email-error"></p>
CHAT
<script>
const e = document.getElementById('email'), err = document.getElementById('email-error');
e.addEventListener('blur', () => {
  err.textContent = !e.value ? 'Email is required' : /^[^A-Za-z0-9]+$/.test(e.value)
    ? 'Special characters alone are not allowed' : (/^[^@]+@[^@]+$/.test(e.value) ? '' : 'Email format is invalid');
});
</script></body></html>"""


class _App(http.server.BaseHTTPRequestHandler):
    broken = False
    nosort = False
    posts: list = []

    def do_GET(self):
        page = {"/": SHOP, "/contact": CONTACT, "/product": PRODUCT}.get(urlsplit(self.path).path)
        if page is None:
            self.send_response(404)
            self.end_headers()
            return
        body = page.replace("CHAT", CHAT).replace("BROKEN", "true" if self.broken else "false") \
            .replace("NOSORT", "true" if self.nosort else "false").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.posts.append(self.path)
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_):
        pass


def _serve(broken=False, nosort=False) -> str:
    handler = type("A", (_App,), {"broken": broken, "nosort": nosort, "posts": []})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


@pytest.fixture(scope="module")
def full_run(tmp_path_factory):
    site = _serve()
    out = tmp_path_factory.mktemp("full")
    warnings: list[str] = []
    screens = explorer.explore(site + "/", site, out / "screens", max_screens=60, warnings=warnings,
                               coverage="full", time_budget_s=300)
    screens, cases, gen_warnings = generator.generate(screens, None, coverage="full")
    return site, out, screens, cases, warnings


def _state(screens, label, action="click", value=None):
    return [s for s in screens if s.kind == "state" and s.trigger_label == label and s.trigger_action == action
            and (value is None or s.trigger_value == value)]


def test_every_page_is_explored_before_any_control_probe(full_run):
    _, _, screens, _, _ = full_run
    kinds = [s.kind for s in screens]
    assert {s.path for s in screens if s.kind == "page"} >= {"/", "/contact", "/product"}
    assert "page" not in kinds[kinds.index("state"):]  # no page after the first state


def test_site_wide_controls_are_probed_once(full_run):
    _, _, screens, _, _ = full_run
    assert len(_state(screens, "Open chat")) == 1  # the chat button is on all three pages


def test_each_control_effect_is_observed(full_run):
    _, _, screens, _, _ = full_run
    saw = _state(screens, "Saws only")[0]
    assert "Claw Hammer" in saw.disappeared or "Bolt Cutters" in saw.disappeared
    assert any("(sorted)" in t for t in _state(screens, "Sort", "select", "Name (Z - A)")[0].appeared)
    assert "Bolt Cutters" in _state(screens, "Max price", "press", "Home")[0].disappeared
    assert "Spirit Level" in _state(screens, "2")[0].appeared  # href-less pagination anchor
    assert list(_state(screens, "Increase quantity")[0].value_changes.values()) == ["2"]
    assert "Email is required" in _state(screens, "Your email", "fill", "")[0].appeared
    assert "Email format is invalid" in _state(screens, "Your email", "fill", "not-an-email")[0].appeared
    assert "Special characters alone are not allowed" in _state(screens, "Your email", "fill", "!@#$%^&*")[0].appeared
    again = [s for s in screens if s.kind == "state" and s.trigger_label == "Details" and s.disappeared]
    assert again and again[0].disappeared == ["Forged steel head"]  # second click collapsed it
    # a sort only reorders: nothing appears or disappears, the order is the effect
    by_price = _state(screens, "Order by price", "select", "Price (High - Low)")[0]
    assert by_price.order == [["Bolt Cutters", "Hand Saw"]] and not by_price.appeared


def test_a_control_that_posts_is_a_write_not_a_ui_effect(full_run):
    _, _, screens, cases, _ = full_run
    add = next(e for s in screens if s.path == "/product" and s.kind == "page" for e in s.elements
               if e.label == "Add to cart")
    assert add.writes and not _state(screens, "Add to cart")
    assert not any("Add to cart" in c.title and c.category != "positive" and not c.requires_writes for c in cases)


def test_changing_text_is_never_an_expectation(full_run):
    _, _, screens, _, _ = full_run
    for s in screens:
        assert not any(t[:2] == "20" and "T" in t for t in s.appeared + s.disappeared), s.id  # ISO clock


def test_every_observed_effect_becomes_a_grounded_case(full_run):
    _, _, screens, cases, _ = full_run
    titles = " | ".join(c.title for c in cases)
    for needle in ("Ticking 'Saws only'", "Choosing 'Name (Z - A)' in 'Sort'", "Pressing Home on 'Max price'",
                   "Clicking '2'", "Clicking 'Increase quantity'", "Leaving 'Your email' empty",
                   "Entering 'not-an-email' in 'Your email'",
                   "Choosing 'Price (High - Low)' in 'Order by price' shows 'Bolt Cutters' before 'Hand Saw'",
                   "Entering '!@#$%^&*' in 'Your email' shows 'Special characters alone are not allowed'",
                   "Clicking 'Details' again hides 'Forged steel head' (collapse / expand)"):
        assert needle in titles, needle


def _run_generated(site, out, screens, cases, name):
    origin = site
    for c in cases:
        c.status = ReviewStatus.APPROVED
    effect = [c for c in cases if c.evidence.startswith("Observed during full-coverage exploration")]
    suite = codegen.build_suite(effect, screens, origin, out / name)
    results, output = execute(suite, effect, timeout_s=300, max_retries=0, origin=origin)
    return {c.title: r for c, r in zip(effect, results)}, output


def test_generated_effect_tests_pass_on_the_working_app(full_run):
    site, out, screens, cases, _ = full_run
    results, output = _run_generated(site, out, screens, cases, "ok")
    failed = {t: r.message for t, r in results.items() if r.outcome != "passed"}
    assert not failed, failed


def test_generated_effect_tests_catch_a_broken_filter(full_run):
    """Same tests, app whose filtering is broken (it always shows every item)."""
    _, out, screens, cases, _ = full_run
    broken = _serve(broken=True)
    shifted = [s.model_copy(update={"url": s.url.replace(urlsplit(s.url).netloc, urlsplit(broken).netloc)})
               for s in screens]
    results, _ = _run_generated(broken, out, shifted, cases, "broken")
    filter_cases = {t: r for t, r in results.items() if "Saws only" in t or "Max price" in t}
    assert filter_cases and all(r.outcome == "failed" for r in filter_cases.values()), \
        {t: r.outcome for t, r in filter_cases.items()}
    others = {t: r.outcome for t, r in results.items() if t not in filter_cases}
    assert all(o == "passed" for o in others.values()), others  # nothing else is blamed


def test_standard_mode_is_unchanged(tmp_path):
    site = _serve()
    screens = explorer.explore(site + "/", site, tmp_path, max_screens=15)
    assert not any(s.texts or s.appeared or s.value_changes for s in screens)
    assert all(s.trigger_action == "click" for s in screens if s.kind == "state")


@pytest.mark.parametrize("value,stable", [
    ("category-01M98CWBGT4JCRGPVFYYD4GF91", False), ("user-3f2a9c1e-4b7d-11ee", False), ("row-123456", False),
    ("increase-quantity", True), ("mat-input-3", True), ("v2-button", True), ("addToCartButton", True)])
def test_attributes_holding_database_ids_are_not_used_as_locators(value, stable):
    """Regression: practicesoftwaretesting.com reseeded its data mid-session and every data-test="category-<id>"
    locator broke. Ids change between environments and reseeds; labels do not."""
    from app.locators import stable_attr
    assert stable_attr(value) is stable


def test_pages_with_an_id_in_the_url_are_reached_through_their_link():
    from app.models import Element, LocatorSpec, Screen
    home = Screen(id="S01", url="https://x.test/", path="/", kind="page", elements=[
        Element(id="S01-E01", kind="link", label="Claw Hammer", href="https://x.test/product/01M98CWBKEE8T5X5RNY22PKRDZ",
                locator=LocatorSpec(strategy="role", role="link", value="Claw Hammer"))])
    product = Screen(id="S02", url="https://x.test/product/01M98CWBKEE8T5X5RNY22PKRDZ",
                     path="/product/01M98CWBKEE8T5X5RNY22PKRDZ", kind="page")
    by_id = {s.id: s for s in (home, product)}
    elements = {e.id: e for s in by_id.values() for e in s.elements}
    lines = codegen._open_screen(product, by_id, elements)
    assert lines[0] == "goto(page, '/')" and "Claw Hammer" in lines[1] and "01M98" not in "".join(lines)
    from app.locators import id_free_path
    assert id_free_path(product.path) == "/product/*"


def test_a_stale_canonical_on_another_path_does_not_hide_a_page(tmp_path):
    """Regression: an Angular app still showed the home page's <link rel=canonical> when /auth/register was
    read, and the register page was dropped as an "alias" of the home page."""
    pages = {"/": '<a href="/register">Register</a><h1>Home</h1>',
             "/register": '<h1>Create account</h1><label for="n">Name</label><input id="n">'}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = pages.get(urlsplit(self.path).path)
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            html = f'<!DOCTYPE html><html><head><link rel="canonical" href="/"></head><body>{body}</body></html>'.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_port}"
    screens = explorer.explore(site + "/", site, tmp_path, max_screens=5, interact=False)
    assert {s.path for s in screens} == {"/", "/register"}


def test_a_field_that_corrects_an_out_of_range_value_rejects_it(tmp_path):
    """practicesoftwaretesting.com clamps a quantity of 0 to 1 instead of flagging it invalid. That rejects the
    value; a field that keeps it must still fail."""
    from app.models import Element, LocatorSpec, Screen, TestCase, TestStep
    page_html = {"/clamp": "<input id='q' type='number' min='1' max='99' value='1' "
                           "oninput=\"if(+this.value<1)this.value=1\">",
                 "/keeps": "<input id='q' type='number' value='1'>"}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = f"<!DOCTYPE html><html><body><label for=q>Quantity</label>{page_html[urlsplit(self.path).path]}" \
                   "</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_port}"
    field = lambda sid: Element(id=f"{sid}-E01", kind="input", label="Quantity", input_type="number", min_value=1,
                                locator=LocatorSpec(strategy="css", value="#q"))
    screens = [Screen(id=sid, url=site + path, path=path, kind="page", elements=[field(sid)])
               for sid, path in (("S01", "/clamp"), ("S02", "/keeps"))]
    cases = [TestCase(id=f"TC-00{i}", screen_id=sid, title=f"0 rejected {sid}", category="boundary",
                      expected_result="0 is rejected", status=ReviewStatus.APPROVED,
                      steps=[TestStep(action="goto", screen_id=sid),
                             TestStep(action="fill", element_id=f"{sid}-E01", value="0"),
                             TestStep(action="expect_invalid", element_id=f"{sid}-E01")])
             for i, sid in ((1, "S01"), (2, "S02"))]
    suite = codegen.build_suite(cases, screens, site, tmp_path / "suite")
    results, _ = execute(suite, cases, timeout_s=120, max_retries=0, origin=site)
    outcome = {r.test_case_id: r.outcome for r in results}
    assert outcome == {"TC-001": "passed", "TC-002": "failed"}, [r.message for r in results]


def test_generated_sort_test_catches_a_sort_that_does_nothing(full_run):
    _, out, screens, cases, _ = full_run
    nosort = _serve(nosort=True)
    shifted = [s.model_copy(update={"url": s.url.replace(urlsplit(s.url).netloc, urlsplit(nosort).netloc)})
               for s in screens]
    results, _ = _run_generated(nosort, out, shifted, cases, "nosort")
    sort_cases = {t: r.outcome for t, r in results.items() if "Order by price" in t}
    assert sort_cases and set(sort_cases.values()) == {"failed"}, sort_cases
    assert all(o == "passed" for t, o in ((t, r.outcome) for t, r in results.items()) if t not in sort_cases)
