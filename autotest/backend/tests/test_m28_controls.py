"""Phase 8b: controls that exploring used to skip: open shadow DOM, ARIA radios/switches/custom dropdowns,
same-origin iframes, file uploads, date fields with a stated format, and drag-to-reorder lists.

One synthetic page holds all of them. Full-coverage exploring must find each control, record what visibly
changed, and the generated suite must pass against the same page. An iframe from another origin is listed as
not explored, never entered.
"""
from __future__ import annotations

import http.server
import socket
import socketserver
import threading

import pytest

from app import codegen, dates, executor, locators, samples
from app.explorer import explore
from app.generator import generate
from app.models import Element, LocatorSpec
from app.safety import validate_target

APP = b"""<!doctype html><html><head><title>Controls</title></head><body>
<h1>Controls</h1>
<p id=status>Nothing chosen</p>

<x-panel></x-panel>
<script>
customElements.define('x-panel', class extends HTMLElement {
  constructor() { super(); const r = this.attachShadow({mode: 'open'});
    r.innerHTML = '<button id=shadowbtn>Shadow action</button><p id=shadowout></p>';
    r.querySelector('button').onclick = () => { r.querySelector('#shadowout').textContent = 'Shadow panel opened'; }; }
});
</script>

<div role=radiogroup aria-label=Plan>
  <div role=radio aria-checked=true tabindex=0 onclick="pick(this)">Monthly plan</div>
  <div role=radio aria-checked=false tabindex=-1 onclick="pick(this)">Yearly plan</div>
</div>
<div role=switch aria-checked=false tabindex=0 aria-label="Email alerts" style="width:40px;height:20px;background:#ccc"
     onclick="this.setAttribute('aria-checked', this.getAttribute('aria-checked') !== 'true'); say('Alerts ' + (this.getAttribute('aria-checked') === 'true' ? 'on' : 'off'))"></div>

<div role=combobox aria-expanded=false aria-controls=colours tabindex=0 onclick="openList()">Choose colour</div>
<ul role=listbox id=colours hidden>
  <li role=option onclick="say('Colour Teal selected')">Teal</li>
  <li role=option onclick="say('Colour Amber selected')">Amber</li>
</ul>

<label for=doc>Attach document</label>
<input id=doc type=file accept=".csv" onchange="fileChosen(this)">
<p id=fileout></p>

<label for=start>Start date</label>
<input id=start type=text placeholder="dd/mm/yyyy" onblur="checkDate(this)">
<p id=dateout></p>

<ul id=tasks>
  <li draggable=true>Write report</li>
  <li draggable=true>Review budget</li>
  <li draggable=true>Plan offsite</li>
</ul>

<iframe id=inner src="/inner.html" title="Settings frame"></iframe>
<iframe id=foreign src="FOREIGN" title="Widget"></iframe>

<script>
function say(t) { document.getElementById('status').textContent = t; }
function pick(el) { document.querySelectorAll('[role=radio]').forEach(r => r.setAttribute('aria-checked', r === el));
  say(el.textContent + ' selected'); }
function openList() { const l = document.getElementById('colours'); l.hidden = false; }
function fileChosen(input) {
  const f = input.files[0]; const out = document.getElementById('fileout');
  out.textContent = f.name.endsWith('.csv') ? 'Ready to import ' + f.name : 'Only CSV files can be imported';
}
function checkDate(input) {
  const m = /^(\\d{2})\\/(\\d{2})\\/(\\d{4})$/.exec(input.value); const out = document.getElementById('dateout');
  if (!input.value) { out.textContent = ''; return; }
  out.textContent = m && +m[1] >= 1 && +m[1] <= 31 && +m[2] >= 1 && +m[2] <= 12 ? 'Starts on ' + input.value : 'Enter a real date';
}
let dragged = null;
document.querySelectorAll('#tasks li').forEach(li => {
  li.addEventListener('dragstart', () => { dragged = li; });
  li.addEventListener('dragover', e => e.preventDefault());
  li.addEventListener('drop', e => { e.preventDefault(); if (dragged && dragged !== li) li.after(dragged); });
});
</script></body></html>"""

INNER = b"""<!doctype html><html><body><h2>Frame settings</h2>
<button onclick="document.getElementById('fo').textContent='Frame saved locally'">Apply frame setting</button>
<p id=fo></p></body></html>"""


def _serve(pages: dict[str, bytes]):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = pages.get(self.path.split("?")[0])
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body or b"not found")

        def log_message(self, *a):
            pass

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = socketserver.ThreadingTCPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


@pytest.fixture(scope="module")
def explored(tmp_path_factory):
    foreign, fport = _serve({"/widget.html": b"<html><body><button>Foreign button</button></body></html>"})
    # "localhost" vs "127.0.0.1": a different origin, as a third-party widget would be
    app = APP.replace(b"FOREIGN", f"http://localhost:{fport}/widget.html".encode())
    server, port = _serve({"/": app, "/inner.html": INNER})
    out = tmp_path_factory.mktemp("controls")
    target = validate_target(f"http://127.0.0.1:{port}/", authorized=False)
    gaps: dict = {}
    screens = explore(target.url, target.origin, out / "screens", max_screens=40, coverage="full",
                      probe_workers=4, time_budget_s=400, gaps=gaps)
    yield target, screens, gaps, out
    server.shutdown()
    foreign.shutdown()


def _elements(screens):
    return {(e.kind, e.label): e for e in screens[0].elements}


def test_new_kinds_of_control_are_found_with_unique_locators(explored):
    _t, screens, _g, _o = explored
    els = _elements(screens)
    assert ("button", "Shadow action") in els  # inside an open shadow root
    assert els[("radio", "Yearly plan")].locator.role == "radio"
    assert els[("checkbox", "Email alerts")].locator.role == "switch"
    # a combobox is named only by aria-label: its visible text identifies it instead
    assert els[("button", "Choose colour")].locator.value == '[role="combobox"]:text-is("Choose colour")'
    doc = els[("file", "Attach document")]
    assert doc.accept == ".csv"
    assert els[("input", "Start date")].placeholder == "dd/mm/yyyy"
    tasks = [e for e in screens[0].elements if e.kind == "draggable"]
    assert [e.label for e in tasks] == ["Write report", "Review budget", "Plan offsite"]
    assert len({e.drag_group for e in tasks}) == 1
    frame_btn = els[("button", "Apply frame setting")]
    assert frame_btn.locator.frame == "iframe#inner"
    assert ("button", "Foreign button") not in els


def test_observed_effects_become_states(explored):
    _t, screens, _g, _o = explored
    states: dict[tuple, list] = {}
    for s in screens:
        if s.kind == "state":
            states.setdefault((s.trigger_action, s.trigger_label, s.trigger_value), []).extend(s.appeared)
    appeared = lambda key: states.get(key, [])  # noqa: E731
    assert "Shadow panel opened" in appeared(("click", "Shadow action", None))
    assert "Yearly plan selected" in appeared(("click", "Yearly plan", None))
    assert "Alerts on" in appeared(("click", "Email alerts", None))
    assert "Ready to import autotest-sample.csv" in appeared(("upload", "Attach document", "autotest-sample.csv"))
    assert "Only CSV files can be imported" in appeared(("upload", "Attach document", samples.WRONG_TYPE))
    assert "Starts on 15/01/2030" in appeared(("fill", "Start date", "15/01/2030"))
    assert "Enter a real date" in appeared(("fill", "Start date", "32/13/2030"))
    drag = next(s for s in screens if s.kind == "state" and s.trigger_action == "drag")
    assert drag.trigger_label == "Write report" and drag.order == [["Review budget", "Write report"]]


def test_the_foreign_iframe_is_listed_not_entered(explored):
    _t, _s, gaps, _o = explored
    hosts = [x["host"] for x in gaps["foreign_frames"]["items"]]
    assert any(h.startswith("localhost:") for h in hosts)


def test_generated_suite_for_the_new_controls_passes(explored):
    target, screens, _g, out = explored
    screens, cases, _w = generate(screens, None, lambda m: None, coverage="full")
    used = {s.action for c in cases for s in c.steps}
    assert {"upload", "drag"} <= used
    picked = [c for c in cases if not c.requires_writes and c.automation != "manual"]
    suite = codegen.build_suite(picked, screens, target.origin, out / "suite")
    assert (suite / "samples" / "autotest-sample.csv").read_bytes() == samples.content("autotest-sample.csv")
    source = (suite / "test_generated.py").read_text()
    assert "set_input_files(sample_file(" in source
    assert ".drag_to(" in source
    results, _ = executor.execute(suite, picked, timeout_s=600, write_mode="read_only", origin=target.origin)
    bad = [(r.test_case_id, r.outcome, r.message) for r in results if r.outcome != "passed"]
    assert not bad, bad


def test_frame_locators_render_and_resolve_inside_the_iframe():
    spec = LocatorSpec(strategy="role", role="button", value="Apply frame setting", frame="iframe#inner")
    assert locators.render(spec) == \
        "page.frame_locator('iframe#inner').get_by_role('button', name='Apply frame setting', exact=True)"
    calls = []

    class Fake:
        def frame_locator(self, sel):
            calls.append(("frame", sel))
            return self

        def get_by_role(self, role, **kw):
            calls.append(("role", role, kw["name"]))
            return self

    locators.resolve(Fake(), spec)
    assert calls == [("frame", "iframe#inner"), ("role", "button", "Apply frame setting")]


# ---- pure helpers -------------------------------------------------------------------------------
def _field(**kw):
    return Element(id="S01-E01", kind="input", locator=LocatorSpec(strategy="css", value="#d"), **kw)


@pytest.mark.parametrize("kw, fmt, good, bad", [
    ({"input_type": "date"}, "%Y-%m-%d", "2030-01-15", None),
    ({"input_type": "datetime-local"}, "%Y-%m-%dT%H:%M", "2030-01-15T09:30", None),
    ({"input_type": "time"}, "%H:%M", "09:30", None),
    ({"placeholder": "dd/mm/yyyy"}, "%d/%m/%Y", "15/01/2030", "32/13/2030"),
    ({"placeholder": "MM-DD-YYYY"}, "%m-%d-%Y", "01-15-2030", "13-32-2030"),
    ({"label": "Valid until (DD-MMM-YYYY)"}, "%d-%b-%Y", "15-Jan-2030", "32-Abc-2030"),
    ({"label": "Date of birth"}, None, None, None),  # a date, but its format is not stated: not guessed
])
def test_date_formats(kw, fmt, good, bad):
    el = _field(**kw)
    assert (dates.date_format(el), dates.valid_sample(el), dates.invalid_sample(el)) == (fmt, good, bad)


@pytest.mark.parametrize("accept, good, wrong", [
    (None, "autotest-sample.csv", None),
    (".csv", "autotest-sample.csv", samples.WRONG_TYPE),
    ("image/*", "autotest-sample.png", samples.WRONG_TYPE),
    ("application/pdf,.json", "autotest-sample.json", samples.WRONG_TYPE),
    ("text/plain", "autotest-sample.txt", None),  # text/plain allows the .txt wrong-type file: none to try
    (".docx", None, samples.WRONG_TYPE),  # no sample of that type: the accepted-file probe is skipped
])
def test_upload_samples(accept, good, wrong):
    assert samples.pick(accept) == (good, wrong)
