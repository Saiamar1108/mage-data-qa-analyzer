"""Single-page apps built like Mage Data's admin pages.

A list of records whose items are clickable <div>s (no button role), an icon-only control, a "Create New Item"
button that opens a details panel, read-only date fields with a picker, Save sending JSON, a "Delete Item" button
for the record selected in the list, and quirks Mage has: the panel takes typed values only on 'change', the first
record is selected by itself after the list loads, and Delete asks no confirmation.

AutoTest must find the clickable items and the icon, create its own record, check what was saved, rename it,
delete it, see a duplicate name refused and the client-side refusals, never touch the records that were there
before, leave nothing behind, and generate tests that do the same.
"""
from __future__ import annotations

import http.server
import json
import re
import socket
import socketserver
import threading

import pytest

from app import codegen, executor, lifecycle, panelflow, writeguard
from app.explorer import explore
from app.safety import validate_target

PAGE = r"""<!doctype html><html><head><title>Items console</title><style>
.item { cursor: pointer; padding: 4px; } .icon { cursor: pointer; display: inline-block; width: 16px; height: 16px; } .toast { color: green; }
.picker { border: 1px solid #999; padding: 4px; } .picker button { margin: 1px; }
</style></head><body>
<h1>Items</h1>
<i class="fas fa-sync-alt icon" id="refresh"></i> <span id="status"></span>
<button id="create">Create New Item</button>
<div id="list"></div>
<div id="toast" class="toast"></div>
<section id="panel">
  <h2>Details</h2>
  <input id="name" placeholder="Item Name"><div id="name-msg"></div>
  <input id="desc" placeholder="Description">
  <select id="enabled"><option value="">Choose...</option><option value="Y">Yes</option><option value="N">No</option></select>
  <div id="enabled-msg"></div>
  <input id="start" placeholder="dd-mm-yyyy" readonly><div id="start-msg"></div>
  <input id="end" placeholder="dd-mmm-yyyy" readonly>
  <div id="picker" class="picker" hidden></div>
  <button id="save">Save</button> <button id="delete">Delete Item</button>
</section>
<table><tr><th>Row</th><th>Status</th></tr>
<tr><td>North</td><td><select class="rowsel"><option>Enabled</option><option>Disabled</option></select></td></tr>
<tr><td>South</td><td><select class="rowsel"><option>Enabled</option><option>Disabled</option></select></td></tr>
</table>
<script>
const M = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
const LONG = ['January','February','March','April','May','June','July','August','September','October','November','December'];
const DAYS = ['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
let model = {}, selected = null, pickFor = null, shown = new Date();
const $ = id => document.getElementById(id);
// the panel takes a typed value only when the field loses focus (Mage's roles did)
for (const id of ['name', 'desc']) $(id).addEventListener('change', e => { model[id] = e.target.value; });
$('enabled').addEventListener('change', e => { model.enabled = e.target.value; });
function toast(t) { $('toast').textContent = t; setTimeout(() => { $('toast').textContent = ''; }, 2500); }
function fill(item) {
  model = {name: item.itemName || '', desc: item.desc || '', enabled: item.enabled || '', start: item.start || '', end: item.end || ''};
  $('name').value = model.name; $('desc').value = model.desc; $('enabled').value = model.enabled;
  $('start').value = model.start; $('end').value = model.end;
  for (const m of ['name-msg', 'enabled-msg', 'start-msg']) $(m).textContent = '';
}
async function load(selectFirst) {
  const items = await (await fetch('/api/items')).json();
  $('list').innerHTML = '';
  for (const it of items) {
    const d = document.createElement('div'); d.className = 'item'; d.textContent = it.itemName;
    d.onclick = () => choose(it.itemId); $('list').appendChild(d);
  }
  if (selectFirst && items.length) setTimeout(() => choose(items[0].itemId), 300);  // selects by itself
}
async function choose(id) {
  const data = await (await fetch('/api/items/' + id)).json();
  selected = id; fill(data.item);
}
function pickerFor(input) {
  pickFor = input; const p = $('picker'); p.hidden = false; p.innerHTML = '';
  const nav = document.createElement('button'); nav.textContent = '>'; nav.setAttribute('aria-label', 'Next month');
  nav.onclick = () => { shown = new Date(shown.getFullYear(), shown.getMonth() + 1, 1); pickerFor(pickFor); };
  p.appendChild(nav);
  const y = shown.getFullYear(), m = shown.getMonth(), last = new Date(y, m + 1, 0).getDate();
  for (let d = 1; d <= last; d++) {
    const dt = new Date(y, m, d), b = document.createElement('div');
    b.textContent = d; b.setAttribute('role', 'gridcell');
    b.setAttribute('aria-label', `${DAYS[dt.getDay()]}, ${LONG[m]} ${d}, ${y}`);
    b.onclick = () => { const v = `${d}-${M[m]}-${y}`; pickFor.value = v; model[pickFor.id] = v; p.hidden = true; };
    p.appendChild(b);
  }
}
$('start').onclick = () => pickerFor($('start'));
$('end').onclick = () => pickerFor($('end'));
$('create').onclick = () => { selected = null; fill({}); };
$('refresh').onclick = () => { load(false); $('status').textContent = 'List refreshed'; };
$('save').onclick = async () => {
  let bad = false;
  if (!model.name) { $('name-msg').textContent = 'Item name is required'; bad = true; }
  else if (/[^A-Za-z0-9 ]/.test(model.name)) { $('name-msg').textContent = 'Special characters are not allowed'; bad = true; }
  if (!model.enabled) { $('enabled-msg').textContent = 'Enabled flag is required'; bad = true; }
  if (!model.start) { $('start-msg').textContent = 'Start date is required'; bad = true; }
  if (bad) return;
  const body = JSON.stringify({itemName: model.name, desc: model.desc, enabled: model.enabled, start: model.start, end: model.end});
  const r = selected === null
    ? await fetch('/api/items', {method: 'POST', headers: {'Content-Type': 'application/json'}, body})
    : await fetch('/api/items/update/' + selected, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body});
  toast(await r.text());
  await load(false);
};
$('delete').onclick = async () => {
  if (selected === null) return;
  await fetch('/api/items/delete/' + selected, {method: 'DELETE'});  // no confirmation, like Mage
};
load(true);
</script></body></html>"""


class Items:
    def __init__(self):
        self.items = {1: {"itemId": 1, "itemName": "Alpha", "desc": "First", "enabled": "Y", "start": "1-Jan-2026",
                          "end": "31-Dec-2026"},
                      2: {"itemId": 2, "itemName": "Beta", "desc": "Second", "enabled": "N", "start": "1-Jan-2026",
                          "end": "31-Dec-2026"}}
        self.next_id = 3
        self.writes: list[tuple[str, str, str]] = []
        self.lock = threading.Lock()


def _serve(state: Items):
    class Handler(http.server.BaseHTTPRequestHandler):
        def _send(self, code, body, kind="application/json"):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n).decode() if n else ""

        def do_GET(self):
            path = self.path.split("?")[0]
            with state.lock:
                if path == "/console.html":
                    return self._send(200, PAGE, "text/html")
                if path == "/api/items":
                    return self._send(200, json.dumps(sorted(state.items.values(), key=lambda i: i["itemId"])))
                m = re.match(r"^/api/items/(\d+)$", path)
                if m and int(m.group(1)) in state.items:
                    return self._send(200, json.dumps({"item": state.items[int(m.group(1))]}))
            self._send(404, "{}")

        def do_POST(self):
            body = self._body()
            with state.lock:
                state.writes.append(("POST", self.path, body))
                data = json.loads(body or "{}")
                if any(i["itemName"] == data.get("itemName") for i in state.items.values()):
                    return self._send(409, "Item Creation Failed: Item already exists", "text/plain")
                data["itemId"] = state.next_id
                state.items[state.next_id] = data
                state.next_id += 1
            self._send(200, "Item Created Successfully", "text/plain")

        def do_PUT(self):
            body = self._body()
            with state.lock:
                state.writes.append(("PUT", self.path, body))
                m = re.match(r"^/api/items/update/(\d+)$", self.path)
                if not m or int(m.group(1)) not in state.items:
                    return self._send(404, "Not found", "text/plain")
                state.items[int(m.group(1))].update(json.loads(body or "{}"))
            self._send(200, "Updated Successfully", "text/plain")

        def do_DELETE(self):
            with state.lock:
                state.writes.append(("DELETE", self.path, ""))
                m = re.match(r"^/api/items/delete/(\d+)$", self.path)
                if m:
                    state.items.pop(int(m.group(1)), None)
            self._send(200, "Item Deleted Successfully", "text/plain")

        def log_message(self, *a):
            pass

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = socketserver.ThreadingTCPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


@pytest.fixture(scope="module")
def console(tmp_path_factory):
    state = Items()
    server, port = _serve(state)
    target = validate_target(f"http://127.0.0.1:{port}/console.html", authorized=False)
    warnings: list[str] = []
    screens = explore(target.url, target.origin, tmp_path_factory.mktemp("panel"), max_screens=20,
                      coverage="full", time_budget_s=240, write_mode="test_env", warnings=warnings)
    yield target, screens, state, warnings
    server.shutdown()


def _foreign_writes(state: Items) -> list:
    return [w for w in state.writes if re.search(r"/(1|2)$", w[1])]


def test_clickable_items_icons_and_row_controls_are_found(console):
    _t, screens, _s, _w = console
    page = screens[0]
    pseudo = {e.label: e for e in page.elements if e.pseudo}
    assert "Alpha" in pseudo and "Beta" in pseudo, sorted(pseudo)
    icon = next(e for e in page.elements if e.icon_only)
    assert icon.label.startswith("Refresh (icon)") and not icon.destructive
    rows = [e for e in page.elements if e.kind == "select" and e.locator.value.startswith("tr:has(")]
    assert {r.locator.value for r in rows} == {'tr:has(> td:text-is("North")) select',
                                               'tr:has(> td:text-is("South")) select'}


def test_own_record_is_created_checked_renamed_and_deleted(console):
    _t, screens, state, warnings = console
    rec = panelflow.panels(screens[0])
    assert len(rec) == 1, warnings
    rec = rec[0]
    assert rec["thing"] == "Item" and rec["created"]["selected"]
    assert len(rec["created"]["roundtrip"]) == 4  # description, enabled, both dates came back as saved
    assert rec["edit"] and rec["edit"]["desc_id"]  # renamed (only possible with the blur) and described
    assert rec["delete"] is not None and rec["left_behind"] == []
    assert rec["duplicate"] == {"accepted": False, "messages": ["Item Creation Failed: Item already exists"]}
    assert {r["id"] for r in rec["rejects"]} >= {"empty", "special"}
    assert not _foreign_writes(state), state.writes  # Alpha and Beta were never changed
    assert {i["itemName"] for i in state.items.values()} == {"Alpha", "Beta"}  # nothing left behind


def test_generated_panel_tests_pass_and_clean_up(console, tmp_path):
    target, screens, state, _w = console
    drafts = lifecycle.cases(screens)
    from app.models import TestCase
    cases = [TestCase(**d.model_dump(), id=f"TC-{i:03d}", screen_id=sid, source="lifecycle")
             for i, (sid, d, _src) in enumerate(drafts, 1)]
    kinds = {c.steps[1].value.split(":", 2)[2] for c in cases}
    assert {"create", "reject:empty", "reject:special"} <= kinds
    assert any([s.value.split(":")[-1] for s in c.steps[1:]] == ["create", "edit", "delete"] for c in cases)
    assert any("duplicate" in [s.value.split(":")[-1] for s in c.steps[1:]] for c in cases)
    from app.steps import accept_drafts
    accepted, rejected = accept_drafts([(sid, d, "lifecycle") for sid, d, _ in drafts], screens)
    assert len(accepted) == len(drafts), rejected
    before = len(state.writes)
    suite = codegen.build_suite(cases, screens, target.origin, tmp_path / "suite")
    results, _ = executor.execute(suite, cases, timeout_s=600, write_mode="test_env", origin=target.origin)
    outcomes = {r.test_case_id: (r.outcome, (r.message or "")[:200]) for r in results}
    assert all(o == "passed" for o, _m in outcomes.values()), outcomes
    assert not _foreign_writes(state)
    assert {i["itemName"] for i in state.items.values()} == {"Alpha", "Beta"}
    assert len(state.writes) > before  # the tests really saved, renamed and deleted


def test_guard_learns_ids_only_from_records_named_by_the_marker():
    ledger = writeguard.Ledger()
    ours = '{"item": {"itemId": 7, "itemName": "autotestx0a1b2c3d"}}'
    assert ledger.learn_record("http://h/api/items/7", ours)
    assert writeguard.decide("DELETE", "http://h/api/items/delete/7", "fetch", "", "http://h", ledger) is None
    assert writeguard.decide("PUT", "http://h/api/items/update/7", "fetch", "{}", "http://h", ledger) is None
    assert writeguard.decide("DELETE", "http://h/api/items/delete/1", "fetch", "", "http://h", ledger)
    assert writeguard.decide("DELETE", "http://h/api/users/delete/7", "fetch", "", "http://h", ledger)
    other = writeguard.Ledger()  # the marker in a note field, not as the record's name: not learned
    assert not other.learn_record("http://h/api/items/1", '{"itemId": 1, "itemName": "Alpha", '
                                                         '"note": "autotestx0a1b2c3d"}')
    assert not other.learn_record("http://h/api/items/2", '{"itemId": 3, "itemName": "autotestx0a1b2c3d"}')
