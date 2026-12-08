"""Forms that need connection details: recognised by their field names, matched to saved credentials, asked
for on the run page when nothing matches, and filled from the vault only inside the test process."""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import connections
from app.models import Element, LocatorSpec, ReviewStatus, Screen
from app.steps import SECRET_ENV

PASSWORD = "Db-Pa55word!"

PAGES = {
    "/index.html": """<!doctype html><html><head><title>Admin</title></head><body>
<nav><a href="/connections.html">Connections</a> <a href="/login.html">Sign in</a></nav>
<main><h1>Admin console</h1></main></body></html>""",
    "/connections.html": """<!doctype html><html><head><title>Connections</title></head><body>
<nav><a href="/index.html">Home</a></nav><main><h1>New database connection</h1>
<form id="conn">
<label for="name">Connection name</label><input id="name" required>
<label for="host">Host</label><input id="host" required>
<label for="port">Port</label><input id="port" type="number" min="1" max="65535" required>
<label for="db">Database</label><input id="db" required>
<label for="user">Username</label><input id="user" required>
<label for="pw">Password</label><input id="pw" type="password" required>
<button type="button" id="test" disabled>Test connection</button>
<button type="submit">Save</button>
</form>
<script>
const f = document.getElementById("conn"), t = document.getElementById("test");
f.addEventListener("input", () => { t.disabled = ![...f.querySelectorAll("input")].every(i => i.value); });
f.addEventListener("submit", e => e.preventDefault());
</script></main></body></html>""",
    "/login.html": """<!doctype html><html><head><title>Sign in</title></head><body><main><h1>Sign in</h1>
<form><label for="u">Username</label><input id="u"><label for="p">Password</label><input id="p" type="password">
<button>Sign in</button></form></main></body></html>""",
}


@pytest.fixture(scope="module")
def site():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            body = PAGES.get(self.path.split("?")[0] if self.path != "/" else "/index.html")
            if body is None:
                self.send_error(404)
                return
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


# ---- recognising forms ------------------------------------------------------------------------
def _el(i, label, kind="input", input_type=None, **kw):
    return Element(id=f"S01-E{i:02d}", kind=kind, label=label, input_type=input_type,
                   locator=LocatorSpec(strategy="label", value=label), **kw)


def _screen(*elements):
    return Screen(id="S01", url="http://x/a", path="/a", title="A", headings=["A"], elements=list(elements))


@pytest.mark.parametrize("labels,expected", [
    (["Host", "Port", "Username", "Password"], True),
    (["Repository URL", "Branch", "Access token"], True),
    (["Client ID", "Client secret", "Tenant"], True),
    (["SMTP server", "Port", "Sender e-mail"], True),
    (["Username", "Password"], False),  # a login
    (["Organization", "Email address", "Password"], False),  # a sign-up: no technical field
    (["Search"], False),
])
def test_recognises_any_kind_of_connection_form(labels, expected):
    els = [_el(i, lbl, input_type="password" if "Password" in lbl else None) for i, lbl in enumerate(labels, 1)]
    assert bool(connections.detect([_screen(*els)])) is expected


def test_the_same_form_on_two_screens_is_listed_once():
    a = _screen(_el(1, "Host"), _el(2, "Port"))
    b = a.model_copy(update={"id": "S02"})
    assert len(connections.detect([a, b])) == 1


# ---- matching saved credentials --------------------------------------------------------------
FORM = connections.ConnectionForm(key="k", screen_id="S01", screen_name="A", title="DB", fields=[
    connections.ConnField(element_id="e1", label="Connection name", kind="other"),
    connections.ConnField(element_id="e2", label="Hostname", kind="host"),
    connections.ConnField(element_id="e3", label="Port", kind="port"),
    connections.ConnField(element_id="e4", label="DB name", kind="database"),
    connections.ConnField(element_id="e5", label="Password", kind="password", secret=True)])


def _cred(cid, *names, login=None):
    return {"id": cid, "name": cid, "login_url": login, "readable": True,
            "fields": [{"name": n, "secret": False, "set": True} for n in names]}


def test_matches_by_name_then_by_kind_and_lists_what_is_missing():
    mapping, missing = connections.match(FORM, _cred("a", "Server", "Port", "Password"))
    assert mapping == {"e2": "Server", "e3": "Port", "e5": "Password"} and missing == ["DB name"]
    mapping, missing = connections.match(FORM, _cred("b", "Host", "Port", "Database", "Password"))
    assert missing == [] and mapping["e4"] == "Database"


def test_links_by_itself_only_when_exactly_one_credential_fits():
    one = FORM.model_copy(deep=True)
    connections.auto_link([one], [_cred("a", "Host", "Port", "Database", "Password"), _cred("b", "Host")])
    assert one.credential_id == "a" and one.linked_by == "auto"
    two = FORM.model_copy(deep=True)
    connections.auto_link([two], [_cred("a", "Host", "Port", "Database", "Password"),
                                  _cred("c", "Host", "Port", "Database", "Password")])
    assert two.credential_id is None  # ambiguous: a person chooses
    login = FORM.model_copy(deep=True)
    connections.auto_link([login], [_cred("l", "Host", "Port", "Database", "Password", login="http://x/login")])
    assert login.credential_id is None  # a login is never used as connection details


def test_environment_names_are_valid_and_carry_only_linked_credentials():
    assert SECRET_ENV.match(connections.env_name("0123456789ab", "Very long field name with spaces!"))
    linked = FORM.model_copy(update={"credential_id": "aaaa1111bbbb"})
    env = connections.environment([linked, FORM], lambda cid: {"Password": "x" + cid})
    assert env == {"AUTOTEST_CRED_AAAA1111_PASSWORD": "xaaaa1111bbbb"}


# ---- end to end: explore, match, generate, execute ----------------------------------------------
def _details(main):
    return main.credentials.create("Staging warehouse", "Database", [
        {"name": "Host", "value": "db.staging.test"}, {"name": "Port", "value": "5432"},
        {"name": "Database", "value": "analytics"}, {"name": "Username", "value": "qa_reader"},
        {"name": "Password", "value": PASSWORD}])


def test_saved_details_are_matched_tested_and_never_written_out(api, site):
    client, main = api
    cred = _details(main)
    run_id = main.pipeline.start(site + "/index.html", False, "heuristic", 5, background=False)
    run = main.store.get_run(run_id)
    forms = run["connections"]
    assert [f["title"] for f in forms] == ["New database connection"]  # the login page is not one
    form = forms[0]
    assert form["credential_id"] == cred["id"] and form["linked_by"] == "auto"
    assert {f["label"]: f["kind"] for f in form["fields"]}["Connection name"] == "other"
    cases = {c.id: c for c in main.store.get_test_cases(run_id)}
    mine = [cases[i] for i in form["case_ids"]]
    assert [c.title for c in mine] == [
        "New database connection: saved 'Staging warehouse' details pass the form's checks"]
    # "Test connection" was only ever seen disabled: expecting it to become usable would be a guess
    assert not any("enable" in c.title for c in mine)
    assert all(c.source == "connection" for c in mine)
    script_values = json.dumps([c.model_dump() for c in mine])
    assert PASSWORD not in script_values and "db.staging.test" not in script_values  # names, not values

    for c in mine:
        main.store.upsert_test_case(run_id, c.model_copy(update={"status": ReviewStatus.APPROVED}))
    main.pipeline.execute(run_id, background=False)
    results = {r.test_case_id: r for r in main.store.get_results(run_id)}
    assert [results[c.id].outcome for c in mine] == ["passed"], [results[c.id].message for c in mine]
    run_dir = main.pipeline.run_dir(run_id)
    for path in run_dir.rglob("*"):
        if path.is_file() and path.suffix in (".py", ".txt", ".json", ".html", ".zip", ".xml"):
            assert PASSWORD.encode() not in path.read_bytes(), path
    assert not list(run_dir.rglob("*.zip"))  # tests that typed saved values keep no trace

    # the API lists the form with the linked credential's name, never a value
    listed = client.get(f"/api/runs/{run_id}/connections").json()
    assert listed[0]["credential_name"] == "Staging warehouse" and PASSWORD not in json.dumps(listed)


def test_unmatched_form_is_asked_for_then_linked_and_unlinked(api, site):
    client, main = api
    run_id = main.pipeline.start(site + "/index.html", False, "heuristic", 5, background=False)
    headers = {"Origin": "http://localhost:5173"}
    form = client.get(f"/api/runs/{run_id}/connections").json()[0]
    assert form["credential_id"] is None and form["purpose"] == "Database" and form["suggestions"] == []
    partial = main.credentials.create("Only a host", "Database", [{"name": "Host", "value": "h"},
                                                                  {"name": "Password", "value": "p"}])
    r = client.post(f"/api/runs/{run_id}/connections/{form['key']}", headers=headers,
                    json={"credential_id": partial["id"]})
    assert r.status_code == 400 and re.search(r"no field for: Port, Database, Username", r.json()["error"]["message"])
    cred = _details(main)
    r = client.post(f"/api/runs/{run_id}/connections/{form['key']}", headers=headers, json={"credential_id": cred["id"]})
    assert r.status_code == 200, r.text
    added = r.json()["added_cases"]
    assert len(added) == 1 and {c.id for c in main.store.get_test_cases(run_id)} >= set(added)
    r = client.post(f"/api/runs/{run_id}/connections/{form['key']}", headers=headers, json={"credential_id": None})
    assert r.status_code == 200 and not set(added) & {c.id for c in main.store.get_test_cases(run_id)}
    audit = json.dumps(main.audit.list())
    assert "connection_link" in audit and "connection_unlink" in audit and PASSWORD not in audit


def test_a_failing_case_that_typed_saved_values_keeps_no_trace(api, site):
    """Port 99999 is above the form's max=65535: the check fails, and the failure keeps a screenshot but no
    Playwright trace (a trace records every typed value, the password included)."""
    _client, main = api
    main.credentials.create("Wrong port", "Database", [
        {"name": "Host", "value": "db.staging.test"}, {"name": "Port", "value": "99999"},
        {"name": "Database", "value": "analytics"}, {"name": "Username", "value": "qa_reader"},
        {"name": "Password", "value": PASSWORD}])
    run_id = main.pipeline.start(site + "/index.html", False, "heuristic", 5, background=False)
    form = main.store.get_run(run_id)["connections"][0]
    case = next(c for c in main.store.get_test_cases(run_id) if c.id in form["case_ids"])
    main.store.upsert_test_case(run_id, case.model_copy(update={"status": ReviewStatus.APPROVED}))
    main.pipeline.execute(run_id, background=False)
    result = main.store.get_results(run_id)[0]
    assert result.outcome == "failed" and result.screenshot and not result.trace
    run_dir = main.pipeline.run_dir(run_id)
    assert not list(run_dir.rglob("*.zip"))
    assert not any(PASSWORD.encode() in p.read_bytes() for p in run_dir.rglob("*") if p.is_file())
