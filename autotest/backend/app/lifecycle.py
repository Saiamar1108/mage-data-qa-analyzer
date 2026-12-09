"""Test-environment write mode: create -> edit -> delete with AutoTest's own records.

During exploration, for each page with an "add" form (a POST form with a name-like field) next to a list that
shows Edit/Delete controls, AutoTest:

1. fills the form with a fresh marker name ``autotest-xxxxxxxx`` (other required fields get harmless sample
   values; e-mail addresses use the reserved ``example.test`` domain) and submits it;
2. checks the list: the marker name must appear;
3. clicks Edit **in the row that shows the marker**, renames the record to ``autotest-edited-xxxxxxxx`` and saves;
   the new name must appear and the old one must be gone;
4. clicks Delete **in that row** (accepting the confirmation only for this click) and checks the name is gone.

Every request goes through ``writeguard.decide``: a change to a record AutoTest did not create is aborted.
Only stages that were observed to work become test cases, and every case ends by deleting its record; a test that
fails half-way removes what it created in a ``finally`` block and reports any record it could not remove.

Then, only on forms where deleting its own record was observed (so anything accidentally created can be
removed), it tries a few invalid saves (see ``_variants``): another record with the same name, a name or field
that is too long, special characters only, an empty optional-looking field, a wrong format in a text field whose
label asks for an e-mail address, URL or phone number. For each it records what happened:

* ``rejected``: nothing was added and a message appeared -> a test case checks that message and the list;
* ``accepted``: the record was saved -> it is deleted at once; for a wrong format or a duplicate name this is
  reported as a possible defect for a person to judge (a manual case), never as a passing test;
* ``browser``: the browser's own validation stopped the save (already covered by ordinary cases);
* ``unclear``: nothing was added and no message was seen -> no case.

Variants that would save a record without AutoTest's marker in its name (an empty or symbols-only *name*) are
never tried: if the application accepted one, AutoTest could not tell that record from existing data.

What this does not do: it never edits or deletes records it did not create, never starts jobs, never fills
forms that ask for passwords or connection details, and never uses forms without a visible list of records
(a contact form would send a message that cannot be taken back).
"""

from __future__ import annotations

import re
import secrets
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from . import browserstate, connections, dates, locators, writeguard
from .pagewait import NetTracker, wait_quiet
from .models import Element, Screen, TestCaseDraft, TestStep

MAX_LIFECYCLES = 3
MAX_VARIANTS = 8  # invalid saves tried per form
LONG_INPUT, LONG_TEXTAREA = 300, 5001
SPECIAL = "!@#$%^&*()"
_FORMAT = {  # a text field whose label asks for a format the browser does not check (type=text)
    "e-mail address": (re.compile(r"(?i)e-?mail"), "not-an-email"),
    "URL": (re.compile(r"(?i)\b(url|website|web site|link)\b"), "not a url"),
    "phone number": (re.compile(r"(?i)\b(phone|mobile|tel)\b"), "call me maybe"),
}
MESSAGE = re.compile(r"(?i)\b(required|invalid|must|cannot|can't|can not|already|exists?|duplicate|taken|too long|"
                     r"too short|at most|at least|maximum|minimum|characters?|error|not (?:a |an )?valid|please|only|allowed|"
                     r"enter a|empty|blank|unique|limit|exceed)")
NAME_LABEL = re.compile(r"(?i)\b(name|title|label|subject|summary|heading)\b")
EDIT_TEXT = r"^\s*(edit|rename|modify|update|change)\b|✎|✏"
DELETE_TEXT = r"^\s*(delete|remove|destroy|trash)\b|🗑"
CONFIRM_TEXT = r"^\s*(delete|remove|confirm|yes|ok|continue)\b"
_TEXT_TYPES = {None, "", "text", "search"}


def new_name() -> str:
    return "autotest-" + secrets.token_hex(4)


def edited_name(name: str) -> str:
    return name.replace("autotest-", "autotest-edited-", 1)


# ---- candidates --------------------------------------------------------------
def _fill_value(el: Element) -> str | None:
    """What to type into a required field of the add form, or None when AutoTest should not use the form."""
    t = (el.input_type or "").lower()
    if el.kind == "select":
        options = [o for o in el.options if o.strip()]
        return options[0] if options else None
    if el.kind == "checkbox":
        return "check"
    if el.kind in ("radio", "slider"):
        return None
    if el.kind == "textarea":
        return "Created by AutoTest"
    if dates.date_format(el):  # native date/time types, or a text field that states its date format
        return dates.valid_sample(el)
    return {"email": "{name}@example.test", "number": str(int(el.min_value)) if el.min_value is not None else "1",
            "url": "https://example.test", "tel": "5550100", "date": "2030-01-15", "text": "AutoTest sample",
            "": "AutoTest sample", "search": "AutoTest sample"}.get(t)


def candidates(screens: list[Screen]) -> list[dict]:
    """Add forms AutoTest may use: POST, a name-like text field, a submit, no passwords or connection details."""
    out, seen = [], set()
    for screen in screens:
        if screen.kind != "page" or screen.error:
            continue
        forms: dict[str, list[Element]] = {}
        for el in screen.elements:
            if el.form_action and (el.form_method or "").lower() == "post" and not el.global_nav:
                forms.setdefault(el.form_action, []).append(el)
        for action, els in forms.items():
            if (screen.template or screen.path, action) in seen or writeguard.ALWAYS_BLOCKED_PATH.search(action):
                continue
            submit = next((e for e in els if e.kind == "button" and e.writes and not e.destructive
                           and not e.disabled), None)
            fields = [e for e in els if e.kind != "button" and e.kind != "link"]
            if not submit or not fields or any(e.sensitive or (e.input_type or "") == "password" for e in fields):
                continue
            if any(connections.field_kind(e.label) in connections.CORE for e in fields):
                continue  # connection forms need real details (Logins & credentials), not sample values
            name = next((e for e in fields if (e.kind == "textarea" or (e.input_type or "") in _TEXT_TYPES)
                         and e.kind != "select" and NAME_LABEL.search(e.label or "")), None)
            if not name or name.kind == "textarea":
                continue
            fills = [{"element_id": name.id, "value": "{name}"}]
            usable = True
            for e in fields:
                if e is name or not e.required:
                    continue
                value = _fill_value(e)
                if value is None:
                    usable = False
                    break
                fills.append({"element_id": e.id, "value": value})
            if usable:
                seen.add((screen.template or screen.path, action))
                out.append({"screen": screen, "submit": submit, "fills": fills, "action": action})
    return out


# ---- in-page probes ----------------------------------------------------------
_HAS_ROW_CONTROLS_JS = """([edit, del]) => {
  const E = new RegExp(edit, 'i'), D = new RegExp(del, 'i');
  const label = e => (e.getAttribute('aria-label') || e.innerText || e.value || e.title || '').trim();
  return [...document.querySelectorAll('a[href], button, input[type=submit], input[type=button], [role=button]')]
    .some(c => c.getClientRects().length && (E.test(label(c)) || D.test(label(c))));
}"""

# The row that shows `name`: the smallest container holding the name and an Edit/Delete control. A container
# with two Delete (or two Edit) controls holds several records, so the name's row was not found.
_ROW_CONTROLS_JS = """([name, edit, del]) => {
  const E = new RegExp(edit, 'i'), D = new RegExp(del, 'i');
  const label = e => (e.getAttribute('aria-label') || e.innerText || e.value || e.title || '').trim();
  const role = c => (c.tagName === 'A' || c.getAttribute('role') === 'link') ? 'link' : 'button';
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node, host = null;
  while ((node = walker.nextNode())) if (node.nodeValue.includes(name)) { host = node.parentElement; break; }
  for (let el = host; el && el !== document.body; el = el.parentElement) {
    const ctrls = [...el.querySelectorAll('a[href], button, input[type=submit], input[type=button], [role=button]')]
      .filter(c => c.getClientRects().length);
    const edits = ctrls.filter(c => E.test(label(c))), dels = ctrls.filter(c => D.test(label(c)));
    if (!edits.length && !dels.length) continue;
    if (edits.length > 1 || dels.length > 1) return null;
    const spec = c => c ? {role: role(c), name: label(c)} : null;
    return {edit: spec(edits[0]), delete: spec(dels[0])};
  }
  return null;
}"""

def own_row(page, name: str, role: str, label: str):
    """(row, control) for the record showing `name`. Raises ValueError for anything that is not AutoTest's."""
    if not writeguard.OWN_MARK.fullmatch(name):
        raise ValueError(f"'{name}' is not an AutoTest record")
    control = page.get_by_role(role, name=label, exact=True)
    row = page.locator("*", has_text=name).filter(has=control).last
    return row, row.get_by_role(role, name=label, exact=True)


def harvest(ledger: writeguard.Ledger, row, control) -> None:
    try:
        ledger.harvest(row.evaluate(writeguard.ROW_TOKENS_JS, control.element_handle(timeout=3000)))
    except PlaywrightError:
        pass


def _post_data(request) -> str | None:
    try:
        return request.post_data
    except Exception:  # binary bodies
        return None


# ---- exploration -------------------------------------------------------------
def _handlers(origin: str, ledger: writeguard.Ledger, blocked: list[str], dialog: dict, telemetry):
    """Route guard, response learner and dialog handler for one lifecycle context."""

    def route(rt) -> None:
        req = rt.request
        reason = writeguard.decide(req.method, req.url, req.resource_type, _post_data(req), origin, ledger, telemetry)
        if reason:
            if req.method.upper() not in writeguard.SAFE_METHODS or req.resource_type == "document":
                blocked.append(f"{req.method} {urlsplit(req.url).path}: {reason}")
            return rt.abort()
        return rt.continue_()

    def learn(resp) -> None:
        req = resp.request
        body = _post_data(req)
        if req.method.upper() == "GET" and urlsplit(req.url).netloc == urlsplit(origin).netloc \
                and "json" in (resp.headers.get("content-type") or ""):
            try:
                ledger.learn_record(req.url, resp.text())
            except PlaywrightError:
                pass
            return
        if req.method.upper() in writeguard.SAFE_METHODS or not body or not writeguard.OWN_MARK.search(body):
            return
        text = None
        if "json" in (resp.headers.get("content-type") or ""):
            try:
                text = resp.text()
            except PlaywrightError:
                text = None
        ledger.learn_response(req.url, resp.headers.get("location"), text)

    def on_dialog(d) -> None:
        dialog["seen"] = True
        accept, dialog["accept"] = dialog["accept"], False
        d.accept() if accept else d.dismiss()

    return route, learn, on_dialog


def discover(browser, screens: list[Screen], origin: str, *, context_options: dict, storage_state, load,
             report, warn: list[str], deadline: float, telemetry=None, validation_deadline: float | None = None) -> int:
    """Perform the lifecycle on up to MAX_LIFECYCLES add forms; record what was observed on the form's screen."""
    done = 0
    by_url = {s.url: s for s in screens}
    for cand in candidates(screens):
        if done >= MAX_LIFECYCLES:
            break
        if time.monotonic() > deadline:
            warn.append("Test-environment mode: time budget reached before every add form was tried.")
            break
        screen: Screen = cand["screen"]
        ledger, blocked = writeguard.Ledger(), []
        dialog = {"accept": False, "seen": False}
        context = browser.new_context(**context_options, storage_state=storage_state)
        browserstate.apply(context, storage_state)

        route, learn, on_dialog = _handlers(origin, ledger, blocked, dialog, telemetry)
        context.route("**/*", route)
        context.on("response", learn)
        page = context.new_page()
        page.on("dialog", on_dialog)
        page.set_default_timeout(5000)
        _NETS[id(page)] = NetTracker().attach(page)  # every request, as Playwright's networkidle counts them
        try:
            record = _run_one(page, cand, screen, origin, ledger, dialog, load, report, warn, by_url,
                              validation_deadline or deadline)
        except PlaywrightError as exc:
            warn.append(f"Test-environment mode: add form on {screen.path} could not be used: "
                        f"{str(exc).splitlines()[0][:150]}")
            record = None
        finally:
            _NETS.pop(id(page), None)
            context.close()
        if blocked:
            warn.append(f"Test-environment mode on {screen.path}: the own-data guard blocked "
                        + "; ".join(dict.fromkeys(blocked))[:400])
        if record:
            record["blocked"] = list(dict.fromkeys(blocked))[:10]
            screen.lifecycle = record
            done += 1
    return done


_NETS: dict[int, NetTracker] = {}  # the request tracker of each page discover() opened


def _settle(page) -> None:
    """After a click or submit: no request for 500 ms (what networkidle means) and no change at all to the page,
    text included, for 300 ms, both at once. Before, the 300 ms came after the 500 ms; and networkidle returned at
    once when the click did not load a new document, so a fetch it started was not waited for."""
    net = _NETS.get(id(page))
    if net is None:
        try:
            page.wait_for_load_state("networkidle", timeout=4000)
        except PlaywrightError:
            pass
        page.wait_for_timeout(300)
        return
    wait_quiet(page, net, net_ms=500, dom_ms=300, net_max_ms=4000, dom_max_ms=3000, text=True)


def _shows(page, text: str) -> bool:
    try:
        return page.get_by_text(text).count() > 0
    except PlaywrightError:
        return False


def _run_one(page, cand, screen: Screen, origin: str, ledger, dialog, load, report, warn, by_url,
             deadline: float = float("inf")) -> dict | None:
    elements = {e.id: e for e in screen.elements}
    load(screen.url, page)
    if not page.evaluate(_HAS_ROW_CONTROLS_JS, [EDIT_TEXT, DELETE_TEXT]):
        warn.append(f"Test-environment mode: the form posting to {cand['action']} on {screen.path} was not used: "
                    "no list with Edit/Delete controls is shown next to it, so a record it creates could not be "
                    "found or removed.")
        return None
    name = new_name()
    report(f"Test environment: adding '{name}' with '{cand['submit'].label}' on {screen.path}")
    _fill_form(page, cand, elements, name)
    locators.resolve(page, cand["submit"].locator).click()
    _settle(page)

    # where does the new record show up with its Edit/Delete controls?
    pages = [screen.url] + [page.url] + [s.url for s in by_url.values()
                                          if any(e.target_screen_id == screen.id for e in s.elements)]
    list_url, controls = None, None
    for url in dict.fromkeys(pages):
        if urlsplit(url).scheme not in ("http", "https") or not url.startswith(origin):
            continue
        load(url, page)
        found = page.evaluate(_ROW_CONTROLS_JS, [name, EDIT_TEXT, DELETE_TEXT]) if _shows(page, name) else None
        if found:
            list_url, controls = url, found
            break
    if not list_url:
        warn.append(f"Test-environment mode: submitted '{cand['submit'].label}' on {screen.path} with the name "
                    f"'{name}', but no list showed that name with Edit/Delete controls. If the record was created, "
                    "AutoTest could not find it to remove it; please check the site for it.")
        return None
    split = urlsplit(list_url)
    record = {"form_action": cand["action"], "submit_id": cand["submit"].id, "fills": cand["fills"],
              "list_path": split.path + (f"?{split.query}" if split.query else ""), "created": True,
              "edit": None, "details": None, "delete": None, "left_behind": []}
    current = name

    # edit, inside the record's own row
    if controls.get("edit"):
        spec = controls["edit"]
        row, ctl = own_row(page, name, spec["role"], spec["name"])
        harvest(ledger, row, ctl)
        ctl.click()
        _settle(page)
        field = page.evaluate(writeguard.FIELD_WITH_VALUE_JS, name)
        if field and field.get("save"):
            new = edited_name(name)
            target = page.locator("input, textarea").nth(field["index"])
            target.fill(new)
            target.locator("xpath=ancestor::form[1]").get_by_role("button", name=field["save"], exact=True).click()
            _settle(page)
            load(list_url, page)
            if _shows(page, new) and not _shows(page, name):
                record["edit"] = {"role": spec["role"], "name": spec["name"], "save": field["save"]}
                current = new
            else:
                warn.append(f"Test-environment mode: renaming '{name}' with '{field['save']}' on {screen.path} was "
                            "not reflected in the list; no edit case is generated.")
        else:
            warn.append(f"Test-environment mode: after '{spec['name']}' on {screen.path} no field holding the "
                        "record's name was found; no edit case is generated.")
        load(list_url, page)

    # the record's own details page, opened from its row
    del_spec = (controls or {}).get("delete")
    if del_spec:  # the page shows the list: loaded after the edit, or by the search for the new record
        record["details"] = _open_details(page, current, del_spec, old=name if current != name else None)
        if record["details"] is None:
            warn.append(f"Test-environment mode: no link in the row of '{current}' on {record['list_path']} opened "
                        "a page showing the record's name; no details-page case is generated.")

    # delete, inside the record's own row
    deleted = _delete_own(page, current, list_url, dialog, ledger, load)
    if deleted:
        record["delete"] = deleted
    if not record["delete"]:
        load(list_url, page)
        record["left_behind"] = [n for n in (name, edited_name(name)) if _shows(page, n)]
        if record["left_behind"]:
            warn.append(f"Test-environment mode: AutoTest could not delete its own test record "
                        f"{', '.join(record['left_behind'])} on {record['list_path']}; please delete it by hand.")
        warn.append(f"Test-environment mode: deleting the record on {screen.path} was not observed, so no "
                    "add/edit/delete case is generated for this form (a case must remove what it creates).")
        return record
    record["creations"] = _creations(page, cand, screen, elements, list_url, record, dialog, ledger, load, report,
                                     warn, deadline)
    record["validation"] = _validation(page, cand, screen, elements, list_url, dialog, ledger, load, report, warn,
                                       deadline)
    return record


def _delete_own(page, name: str, list_url: str, dialog, ledger, load, loaded: bool = False) -> dict | None:
    """Delete AutoTest's own record `name` from inside its row; the control used, or None if it stayed.
    `loaded`: the page shows `list_url`, freshly loaded. Ends with the list loaded again (the deletion's proof)."""
    if not loaded:
        load(list_url, page)
    spec = page.evaluate(_ROW_CONTROLS_JS, [name, EDIT_TEXT, DELETE_TEXT]) if _shows(page, name) else None
    spec = (spec or {}).get("delete")
    if not spec:
        return None
    row, ctl = own_row(page, name, spec["role"], spec["name"])
    harvest(ledger, row, ctl)
    dialog["accept"], dialog["seen"] = True, False
    ctl.click()
    modal = page.locator(writeguard.DIALOG_SELECTOR)
    if not dialog["seen"]:  # no browser confirm(): give an in-page confirmation box up to 400 ms to appear
        try:
            modal.last.wait_for(state="visible", timeout=400)
        except PlaywrightError:
            pass
    confirm = None
    if modal.count():
        pattern = re.compile(CONFIRM_TEXT, re.I)
        buttons = modal.last.get_by_role("button")
        for i in range(buttons.count()):
            text = (buttons.nth(i).inner_text() or "").strip()
            if pattern.search(text):
                buttons.nth(i).click()
                confirm = text
                break
    _settle(page)
    dialog["accept"] = False
    load(list_url, page)
    return {"role": spec["role"], "name": spec["name"], "confirm": confirm, "native_dialog": dialog["seen"]}

def _remove_own(page, name: str, list_url: str, dialog, ledger, load, tries: int, loaded: bool = False) -> None:
    """Delete `name` until the list no longer shows it (at most `tries` deletes). Every check reads a list loaded
    after the previous delete: _delete_own ends by loading it. Leaves the page on the list."""
    try:
        if not loaded:
            load(list_url, page)
        for _ in range(tries):
            if not _shows(page, name) or not _delete_own(page, name, list_url, dialog, ledger, load, loaded=True):
                return
    except PlaywrightError:
        return


# ---- details page and create variants ----------------------------------------------
MAX_CREATIONS = 8  # create variants tried per form
MAX_OPTIONS = 4  # options tried per dropdown
VIEW_TEXT = re.compile(r"(?i)^\s*(view|details?|open|show|more)\b")
_SAMPLE_FORMAT = {"e-mail address": "{name}@example.test", "URL": "https://example.test",
                  "phone number": "5550100"}


def _open_details(page, name: str, delete: dict, old: str | None = None) -> dict | None:
    """Click the link in the record's own row that opens its page (its name, or View/Details); the page must show
    the current name (and not the old one after a rename). The link used, or None."""
    row, _ctl = own_row(page, name, delete["role"], delete["name"])
    links = row.get_by_role("link")
    label = None
    for i in range(min(links.count(), 10)):
        text = (links.nth(i).inner_text() or "").strip()
        if text == name or VIEW_TEXT.search(text):
            label = text
            break
    if label is None:
        return None
    row.get_by_role("link", name=label, exact=True).first.click()
    _settle(page)
    if not _shows(page, name) or (old and _shows(page, old)):
        return None
    return {"role": "link", "name": "{name}" if label == name else label}


def _form_fields(cand: dict, screen: Screen) -> list[Element]:
    return [e for e in screen.elements if e.form_action == cand["action"] and not e.disabled and not e.sensitive
            and e.kind in ("input", "textarea", "select", "checkbox") and (e.input_type or "") != "password"]


def _sample(el: Element) -> str | None:
    """A harmless value for an optional field: the format its label asks for, else the create stage's sample."""
    if el.kind == "input" and (el.input_type or "") in ("", "text"):
        for what, (pattern, _bad) in _FORMAT.items():
            if pattern.search(el.label or ""):
                return _SAMPLE_FORMAT[what]
    return _fill_value(el)


def _create_variants(cand: dict, screen: Screen) -> list[dict]:
    """Other ways to add a record: optional fields filled, each dropdown option, each checkbox on and off."""
    filled = {f["element_id"] for f in cand["fills"]}
    fields = _form_fields(cand, screen)
    out: list[dict] = []
    optional = {e.id: _sample(e) for e in fields if e.id not in filled and e.kind in ("input", "textarea")}
    optional = {k: v for k, v in optional.items() if v}
    if optional:
        out.append({"kind": "optional", "overrides": optional})
    for e in fields:
        if e.kind == "select":
            options = [o for o in e.options if o.strip()]
            if e.id in filled:  # a required dropdown: the create stage already uses its first option
                options = options[1:]
            out += [{"kind": "option", "field_id": e.id, "overrides": {e.id: o}} for o in options[:MAX_OPTIONS]]
        elif e.kind == "checkbox" and e.id not in filled:
            out += [{"kind": "checkbox", "field_id": e.id, "overrides": {e.id: v}} for v in ("check", "uncheck")]
    out = out[:MAX_CREATIONS]
    for i, v in enumerate(out, 1):
        v["id"] = f"c{i}"
    return out


_HEX_ONLY = re.compile(r"(?i)^[0-9a-f\s\-]*$")


def _usable_token(text: str) -> bool:
    """Text a test may look for: at least 2 characters, and not something a random autotest name could contain."""
    return len(text) >= 2 and not _HEX_ONLY.match(text) and "autotest-" not in text


def _lines(text: str, name: str) -> list[str]:
    return [t.strip() for t in re.split(r"[\n\t]", text or "") if t.strip() and name not in t]


def _contrast(mine: dict, other: dict, where: str) -> None:
    """For a checkbox pair: text shown with one state and not anywhere in the other's text (case ignored)."""
    a, b = mine.get(f"_{where}_text"), other.get(f"_{where}_text")
    if a is None or b is None:
        return
    shows = [t for t in dict.fromkeys(_lines(a, mine["_name"])) if _usable_token(t) and t.casefold() not in b.casefold()]
    hides = [t for t in dict.fromkeys(_lines(b, other["_name"])) if _usable_token(t) and t.casefold() not in a.casefold()]
    mine[f"{where}_shows"] = (mine.get(f"{where}_shows") or []) + shows[:3]
    mine[f"{where}_hides"] = (mine.get(f"{where}_hides") or []) + hides[:3]


def _creations(page, cand, screen: Screen, elements, list_url: str, rec: dict, dialog, ledger, load, report, warn,
               deadline: float) -> list[dict]:
    """Add one record per variant, note what its row (and details page) shows, and delete it."""
    out = []
    delete = rec["delete"]
    for variant in _create_variants(cand, screen):
        if time.monotonic() > deadline:
            warn.append(f"Test-environment mode: time budget reached; {len(out)} create variant(s) tried on "
                        f"{screen.path}.")
            break
        name = new_name()
        result = {**variant, "_name": name, "row_shows": [], "row_hides": [], "details_shows": [],
                  "details_hides": []}
        report(f"Test environment: adding '{name}' on {screen.path} ({variant['kind']})")
        on_list = False  # the page shows list_url, loaded after the last change
        try:
            load(screen.url, page)
            _fill_form(page, cand, elements, name, variant["overrides"])
            locators.resolve(page, cand["submit"].locator).click()
            _settle(page)
            load(list_url, page)
            on_list = True
            if not _shows(page, name):
                result["outcome"] = "not_listed"
                warn.append(f"Test-environment mode: adding a record on {screen.path} ({variant['kind']}) did not "
                            f"list {name} on {rec['list_path']}. If the application saved it somewhere else, "
                            "please delete it by hand.")
                out.append(result)
                continue
            row, _ctl = own_row(page, name, delete["role"], delete["name"])
            result["_row_text"] = row.inner_text()
            values = [(v.replace("{name}", name), v) for k, v in variant["overrides"].items()
                      if elements[k].kind != "checkbox"]
            result["row_shows"] = [t for typed, t in values if typed in result["_row_text"]]
            if rec.get("details"):
                label = name if rec["details"]["name"] == "{name}" else rec["details"]["name"]
                on_list = False
                row.get_by_role("link", name=label, exact=True).first.click()
                _settle(page)
                if _shows(page, name):
                    result["_details_text"] = "\n".join(page.evaluate(_TEXTS_JS))
                    result["details_shows"] = [t for typed, t in values if typed in result["_details_text"]]
            result["outcome"] = "listed"
        except PlaywrightError as exc:
            result["outcome"] = "error"
            result["error"] = str(exc).splitlines()[0][:150]
        finally:
            _remove_own(page, name, list_url, dialog, ledger, load, tries=2, loaded=on_list)
            try:
                if _shows(page, name):
                    result["outcome"] = "left_behind"
                    warn.append(f"Test-environment mode: AutoTest could not delete its own test record {name} on "
                                f"{list_url}; please delete it by hand.")
            except PlaywrightError:
                pass
        out.append(result)
    # a checkbox: what the row/page shows ticked and not unticked, and the other way round
    by_field: dict[str, dict[str, dict]] = {}
    for r in out:
        if r["kind"] == "checkbox" and r.get("outcome") == "listed":
            by_field.setdefault(r["field_id"], {})[r["overrides"][r["field_id"]]] = r
    for pair in by_field.values():
        if "check" in pair and "uncheck" in pair:
            for where in ("row", "details"):
                _contrast(pair["check"], pair["uncheck"], where)
                _contrast(pair["uncheck"], pair["check"], where)
    for r in out:
        for k in [k for k in r if k.startswith("_")]:
            del r[k]
    return out


# ---- invalid saves -------------------------------------------------------------
_TEXTS_JS = """() => (document.body ? document.body.innerText : '').split('\\n').map(t => t.trim()).filter(Boolean)"""
_VALID_JS = "b => !b.form || b.form.checkValidity()"
_TEXTUAL = {None, "", "text", "search", "email", "url", "tel"}


def _variants(cand: dict, screen: Screen) -> list[dict]:
    """The invalid saves to try on this form, most telling first; values use {name} for the marker name."""
    name_id = cand["fills"][0]["element_id"]
    fields = [e for e in screen.elements if e.form_action == cand["action"] and not e.disabled and not e.sensitive
              and (e.kind == "textarea" or (e.kind == "input" and (e.input_type or "") in _TEXTUAL))]
    name = next((e for e in fields if e.id == name_id), None)
    out: list[dict] = [{"kind": "duplicate", "field_id": name_id, "value": "{name}"}]
    if name and name.max_length is None:
        out.append({"kind": "too_long", "field_id": name_id, "value": "{name}-" + "x" * LONG_INPUT})
    for f in fields:
        if f.id == name_id:
            continue
        for what, (pattern, bad) in _FORMAT.items():
            if (f.input_type or "") in (None, "", "text") and pattern.search(f.label or ""):
                out.append({"kind": "bad_format", "field_id": f.id, "value": bad, "format": what})
                break
        if not f.required:  # a required attribute is the browser's own check, covered by ordinary cases
            out.append({"kind": "empty", "field_id": f.id, "value": ""})
        if (f.input_type or "") in (None, "", "text", "search") or f.kind == "textarea":
            out.append({"kind": "special", "field_id": f.id, "value": SPECIAL})
        if f.max_length is None and (f.input_type or "") in (None, "", "text", "search") or \
                (f.kind == "textarea" and f.max_length is None):
            out.append({"kind": "too_long", "field_id": f.id,
                        "value": "x" * (LONG_TEXTAREA if f.kind == "textarea" else LONG_INPUT)})
    for i, v in enumerate(out[:MAX_VARIANTS], 1):
        v["id"] = f"v{i}"
    return out[:MAX_VARIANTS]


def _fill_form(page, cand, elements, name: str, overrides: dict | None = None) -> None:
    """Fill the add form as the create stage does; `overrides` ({field id: value}) replace or add values.
    A checkbox takes "check" or "uncheck"; a select takes the option's label."""
    fills = {f["element_id"]: f["value"] for f in cand["fills"]}
    fills.update(overrides or {})
    for element_id, template in fills.items():
        el = elements[element_id]
        loc = locators.resolve(page, el.locator)
        value = template.replace("{name}", name)
        if el.kind == "select":
            loc.select_option(label=value)
        elif el.kind == "checkbox":
            loc.uncheck() if value == "uncheck" else loc.check()
        else:
            loc.fill(value)


def _message(before: list[str], after: list[str], name: str, typed: list[str]) -> str | None:
    """A message that appeared after the save: new, short, worded like validation. The record name in it becomes
    ``{name}`` (each run uses a new name); a message echoing other typed data is skipped (it may be that data)."""
    seen = set(before)
    for text in after:
        if text in seen or not 3 <= len(text) <= 200 or not MESSAGE.search(text):
            continue
        templated = text.replace(name, "{name}")
        if any(t and len(t) >= 3 and t in templated for t in typed) or templated.strip() == "{name}":
            continue
        return templated
    return None


def _validation(page, cand, screen: Screen, elements, list_url: str, dialog, ledger, load, report, warn,
                deadline: float) -> list[dict]:
    out = []
    submit = cand["submit"]
    for variant in _variants(cand, screen):
        if time.monotonic() > deadline:
            warn.append(f"Test-environment mode: time budget reached; {len(out)} invalid save(s) tried on "
                        f"{screen.path}.")
            break
        name = new_name()
        report(f"Test environment: invalid save on {screen.path} ({variant['kind']}, "
               f"{elements[variant['field_id']].label or variant['field_id']})")
        result = dict(variant)
        on_list = False  # the page shows list_url, loaded after the last change
        try:
            if variant["kind"] == "duplicate":  # the first record must exist before the same name is saved again
                load(screen.url, page)
                _fill_form(page, cand, elements, name)
                locators.resolve(page, submit.locator).click()
                _settle(page)
                load(list_url, page)
                first = page.get_by_text(name).count()
                if not first:
                    on_list = True
                    result["outcome"] = "unclear"
                    out.append(result)
                    continue
                result["shown"] = first
            load(screen.url, page)
            _fill_form(page, cand, elements, name, {variant["field_id"]: variant["value"]})
            button = locators.resolve(page, submit.locator)
            if not button.evaluate(_VALID_JS):
                result["outcome"] = "browser"
                out.append(result)
                continue
            before = page.evaluate(_TEXTS_JS)
            button.click()
            _settle(page)
            typed = [v for v in (variant["value"].replace("{name}", name),) if name not in v]
            result["message"] = _message(before, page.evaluate(_TEXTS_JS), name, typed)
            load(list_url, page)
            on_list = True
            count = page.get_by_text(name).count()
            added = count > result.get("shown", 0)
            result["outcome"] = "accepted" if added else "rejected" if result["message"] else "unclear"
        except PlaywrightError as exc:
            result["outcome"] = "unclear"
            result["error"] = str(exc).splitlines()[0][:150]
        finally:  # remove whatever this variant created (two records for an accepted duplicate)
            _remove_own(page, name, list_url, dialog, ledger, load, tries=3, loaded=on_list)
            try:
                if _shows(page, name):
                    warn.append(f"Test-environment mode: AutoTest could not delete its own test record {name} on "
                                f"{list_url}; please delete it by hand.")
                elif result.get("outcome") == "unclear":
                    warn.append(f"Test-environment mode: an invalid save ({variant['kind']}) on {screen.path} showed "
                                f"no message and {name} is not listed on {list_url}. If the application saved it "
                                "somewhere else, please delete it by hand.")
            except PlaywrightError:
                pass
        out.append(result)
    return out


# ---- cases -------------------------------------------------------------------
def _thing(screen: Screen) -> str:
    base = (screen.headings[0] if screen.headings else screen.name or screen.path).strip()
    return base[:40] or screen.path


def cases(screens: list[Screen]) -> list[tuple[str, TestCaseDraft, str]]:
    """(screen_id, draft, 'lifecycle') for every observed lifecycle that ends with a delete."""
    from . import panelflow  # single-page apps: list + details panel (recorded with kind 'panel')
    panel_cases = [c for s in screens if (s.lifecycle or {}).get("kind") == "panel" for c in panelflow.cases(s)]
    screens = [s for s in screens if (s.lifecycle or {}).get("kind") != "panel"]
    out = []
    for screen in screens:
        rec = screen.lifecycle
        if not rec or not rec.get("created") or not rec.get("delete"):
            continue
        submit = next((e for e in screen.elements if e.id == rec["submit_id"]), None)
        label = submit.label if submit else "submit"
        thing, where = _thing(screen), rec["list_path"]
        evidence = (f"Observed in test-environment mode: '{label}' added a record named autotest-…, which then "
                    f"appeared on {where}" + (f"; '{rec['edit']['name']}' renamed it" if rec.get("edit") else "")
                    + f"; '{rec['delete']['name']}' in its row removed it.")
        pre = ["Test-environment write mode (per run).",
               "Only the record this test creates (autotest-…) is edited or deleted."]
        go = TestStep(action="goto", screen_id=screen.id)
        step = lambda stage: TestStep(action="lifecycle", screen_id=screen.id, value=stage)  # noqa: E731
        out.append((screen.id, TestCaseDraft(
            title=f"{thing}: '{label}' adds a record and '{rec['delete']['name']}' removes it",
            category="functional", priority="P", functionality=thing, severity="major",
            steps=[go, step("create"), step("delete")],
            expected_result=f"A new record named autotest-… appears on {where} after '{label}', and is no longer "
                            f"shown there after '{rec['delete']['name']}' in its row.",
            evidence=evidence, preconditions=pre, test_data=["autotest-xxxxxxxx (generated per test run)"]),
            "lifecycle"))
        if rec.get("edit"):
            out.append((screen.id, TestCaseDraft(
                title=f"{thing}: a new record can be renamed with '{rec['edit']['name']}'",
                category="state_transition", priority="P", functionality=thing, severity="major",
                steps=[go, step("create"), step("edit"), step("delete")],
                expected_result=f"After '{rec['edit']['name']}' and '{rec['edit']['save']}', {where} shows the new "
                                "name autotest-edited-… and no longer the old one; the record is then deleted.",
                evidence=evidence, preconditions=pre,
                test_data=["autotest-xxxxxxxx", "autotest-edited-xxxxxxxx (generated per test run)"]),
                "lifecycle"))
        by_id = {e.id: e for e in screen.elements}
        if rec.get("details"):
            renamed = bool(rec.get("edit"))
            out.append((screen.id, TestCaseDraft(
                title=f"{thing}: a {'renamed' if renamed else 'new'} record's page, opened from its row, shows its "
                      f"{'new ' if renamed else ''}name",
                category="navigation", priority="P", functionality=thing, severity="minor",
                steps=[go, step("create")] + ([step("edit")] if renamed else []) + [step("details"), step("delete")],
                expected_result=f"The link in the record's row on {where} opens a page that shows "
                                + ("the new name autotest-edited-… and not the old one." if renamed
                                   else "the record's name autotest-…."),
                evidence=evidence + " Its row link opened a page showing its "
                         + ("new name." if renamed else "name."),
                preconditions=pre, test_data=["autotest-xxxxxxxx (generated per test run)"]), "lifecycle"))
        for c in creations(rec):
            what = _creation_text(c, by_id)
            use_details = bool(rec.get("details") and (c["details_shows"] or c["details_hides"]))
            checks = _creation_checks(c, use_details)
            out.append((screen.id, TestCaseDraft(
                title=f"{thing}: '{label}' saves {what}", category="positive", priority="P", functionality=thing,
                severity="major" if c["kind"] == "optional" else "minor",
                steps=[go, step(f"create:{c['id']}")] + ([step("details")] if use_details else []) + [step("delete")],
                expected_result=f"After '{label}' with {what}, a new record autotest-… appears on {where}; "
                                + "; ".join(checks) + ". The record is then deleted.",
                evidence=f"Observed in test-environment mode: '{label}' with {what} added a record; "
                         + "; ".join(checks) + ".",
                preconditions=pre, test_data=_creation_data(c, by_id)), "lifecycle"))
        for v in rejected(rec):
            field = by_id.get(v["field_id"])
            fname = (field.label if field and field.label else v["field_id"])[:40]
            message = v["message"].replace("{name}", "autotest-…")
            what = _VARIANT_TEXT[v["kind"]].format(field=fname, format=v.get("format", ""))
            out.append((screen.id, TestCaseDraft(
                title=f"{thing}: '{label}' refuses {what}",
                category=_VARIANT_CATEGORY[v["kind"]], priority="P", functionality=thing,
                severity="major" if v["kind"] in ("duplicate", "bad_format") else "minor",
                steps=[go, step(f"reject:{v['id']}")],
                expected_result=f"After '{label}' with {what}, the page shows '{message}' and "
                                + ("the list still shows the first record only once." if v["kind"] == "duplicate"
                                   else f"no record is added to {where}."),
                evidence=f"Observed in test-environment mode: '{label}' with {what} showed '{message}' and added "
                         f"no record to {where}.",
                preconditions=pre + (["The test first adds its own record, then saves the same name again."]
                                     if v["kind"] == "duplicate" else []),
                test_data=_variant_data(v, fname)), "lifecycle"))
    return panel_cases + out


_VARIANT_CATEGORY = {"duplicate": "validation", "too_long": "boundary", "bad_format": "invalid_input",
                     "empty": "empty_input", "special": "invalid_input"}
_VARIANT_TEXT = {
    "duplicate": "a second record with the same {field}",
    "too_long": "a {field} that is too long",
    "bad_format": "a {field} that is not a valid {format}",
    "empty": "an empty {field}",
    "special": "a {field} of special characters only",
}


def _variant_data(v: dict, field: str) -> list[str]:
    value = v["value"]
    shown = (value.replace("{name}", "autotest-xxxxxxxx")[:40] + f"… ({len(value.replace('{name}', 'x' * 17))} "
             "characters)") if v["kind"] == "too_long" else value.replace("{name}", "autotest-xxxxxxxx")
    return [f"{field}: {shown!r}" if value else f"{field}: (empty)", "autotest-xxxxxxxx (generated per test run)"]


def creations(rec: dict | None) -> list[dict]:
    """Create variants that were listed and showed something a test can check (each becomes a test case)."""
    return [c for c in (rec or {}).get("creations") or [] if c.get("outcome") == "listed"
            and (c.get("row_shows") or c.get("row_hides")
                 or ((rec or {}).get("details") and (c.get("details_shows") or c.get("details_hides"))))]


def _creation(rec: dict | None, stage: str) -> dict | None:
    if not stage.startswith("create:"):
        return None
    return next((c for c in creations(rec) if c.get("id") == stage[len("create:"):]), None)


def _label(by_id: dict, field_id: str) -> str:
    el = by_id.get(field_id)
    return (el.label if el and el.label else field_id)[:40]


def _creation_text(c: dict, by_id: dict) -> str:
    if c["kind"] == "optional":
        return "the optional fields filled (" + ", ".join(_label(by_id, k) for k in c["overrides"]) + ")"
    field = _label(by_id, c["field_id"])
    if c["kind"] == "option":
        return f"{field} '{c['overrides'][c['field_id']]}'"
    return f"{field} {'ticked' if c['overrides'][c['field_id']] == 'check' else 'not ticked'}"


def _shown(text: str) -> str:
    return text.replace("{name}", "autotest-…")


def _creation_checks(c: dict, details: bool) -> list[str]:
    out = [f"its row shows '{_shown(t)}'" for t in c["row_shows"]]
    out += [f"its row does not show '{_shown(t)}'" for t in c["row_hides"]]
    if details:
        out += [f"its page shows '{_shown(t)}'" for t in c["details_shows"]]
        out += [f"its page does not show '{_shown(t)}'" for t in c["details_hides"]]
    return out


def _creation_data(c: dict, by_id: dict) -> list[str]:
    data = []
    for k, v in c["overrides"].items():
        el = by_id.get(k)
        if el and el.kind == "checkbox":
            data.append(f"{_label(by_id, k)}: {'ticked' if v == 'check' else 'not ticked'}")
        else:
            data.append(f"{_label(by_id, k)}: {_shown(v)!r}")
    return data + ["autotest-xxxxxxxx (generated per test run)"]


def rejected(rec: dict | None) -> list[dict]:
    """Invalid saves the application was observed to refuse with a message (each becomes a test case)."""
    return [v for v in (rec or {}).get("validation") or [] if v.get("outcome") == "rejected" and v.get("message")]


def accepted_defects(rec: dict | None) -> list[dict]:
    """Invalid saves the application accepted where refusing was expected: possible defects for a person."""
    return [v for v in (rec or {}).get("validation") or []
            if v.get("outcome") == "accepted" and v["kind"] in ("duplicate", "bad_format")]


def _variant(rec: dict | None, stage: str) -> dict | None:
    if not stage.startswith("reject:"):
        return None
    return next((v for v in rejected(rec) if v.get("id") == stage[len("reject:"):]), None)


def validate(case, screens_by_id: dict[str, Screen]) -> list[str]:
    """A lifecycle case must replay stages that were observed, in order, and end by deleting its record."""
    if any(str(s.value or "").startswith("panel:") for s in case.steps if s.action == "lifecycle"):
        from . import panelflow
        return panelflow.validate(case, screens_by_id)
    steps = case.steps
    if not steps or steps[0].action != "goto":
        return ["First step must be 'goto'."]
    screen = screens_by_id.get(steps[0].screen_id or "")
    rec = screen.lifecycle if screen else None
    if not rec:
        return ["No add/edit/delete lifecycle was observed on this screen (test-environment mode only)."]
    stages = []
    for n, st in enumerate(steps[1:], 2):
        if st.action != "lifecycle":
            return [f"Step {n} ({st.action}): a lifecycle case contains only its observed stages."]
        if st.screen_id != screen.id:
            return [f"Step {n}: the stage must belong to the lifecycle observed on {screen.id}."]
        stages.append(st.value)
    if len(stages) == 1 and stages[0].startswith("reject:"):
        if not _variant(rec, stages[0]):
            return ["That invalid save was not observed to be refused with a message on this screen."]
        if not rec.get("created") or not rec.get("delete"):
            return ["Creating and deleting the record were not both observed on this screen."]
        return []
    first, middle, last = (stages or [""])[0], stages[1:-1], (stages[-1:] or [""])[0]
    variant = _creation(rec, first)
    if (first != "create" and not variant) or len(stages) < 2 or last != "delete":
        return ["A lifecycle case is create (or an observed create variant), (edit), (details), delete: it must "
                "remove the record it creates."]
    if middle not in ([], ["details"]) + ((["edit"], ["edit", "details"]) if first == "create" else ()):
        return ["A lifecycle case is create (or an observed create variant), (edit), (details), delete: it must "
                "remove the record it creates."]
    if "edit" in middle and not rec.get("edit"):
        return ["Renaming the record was never observed on this screen (unsupported assumption)."]
    if "details" in middle and not rec.get("details"):
        return ["Opening the record's page from its row was never observed on this screen."]
    if variant and not (variant["row_shows"] or variant["row_hides"]) and \
            not ("details" in middle and (variant["details_shows"] or variant["details_hides"])):
        return ["This create variant checks nothing that was observed: it would only repeat the create case."]
    if not rec.get("created") or not rec.get("delete"):
        return ["Creating and deleting the record were not both observed on this screen."]
    return []


def describe(stage: str, screen: Screen | None) -> str:
    if str(stage or "").startswith("panel:"):
        from . import panelflow
        return panelflow.describe(stage, screen)
    where = (screen.lifecycle or {}).get("list_path", "the list") if screen else "the list"
    c = _creation(screen.lifecycle if screen else None, stage)
    if c:
        by_id = {e.id: e for e in screen.elements}
        return (f"a new autotest-… record saved with {_creation_text(c, by_id)} appears on {where}"
                + "".join(f", {x}" for x in _creation_checks(c, False)))
    v = _variant(screen.lifecycle if screen else None, stage)
    if v:
        message = v["message"].replace("{name}", "autotest-…")
        return (f"the save is refused with '{message}' and "
                + ("the first record is still shown only once" if v["kind"] == "duplicate"
                   else f"no record is added to {where}"))
    return {"create": f"a new autotest-… record appears on {where}",
            "edit": f"after renaming, {where} shows autotest-edited-… and not the old name",
            "delete": f"after Delete in its row, the record is no longer shown on {where}",
            "details": "the link in the record's row opens a page that shows its current name"}.get(stage, stage)


# ---- code generation -----------------------------------------------------------
def _literal(text: str) -> str:
    """repr(), with long runs of one character written as 'x' * 5001 so the test stays readable."""
    if len(text) > 40 and len(set(text)) == 1:
        return f"{text[0]!r} * {len(text)}"
    if len(text) > 40 and len(set(text[1:])) == 1:  # e.g. "-xxxx…" after the record name
        return f"{text[0]!r} + {text[1]!r} * {len(text) - 1}"
    return repr(text)


def _name_expr(template: str) -> str:
    """Python source for a text that contains the record's name as {name}."""
    if "{name}" not in template:
        return _literal(template)
    before, _, after = template.partition("{name}")
    return " + ".join(x for x in (_literal(before) if before else "", 'record["name"]',
                                    _name_expr(after) if after else "") if x)


def _fill_lines(rec: dict, elements: dict[str, Element], overrides: dict | None, tag: str) -> list[str]:
    fills = {f["element_id"]: f["value"] for f in rec["fills"]}
    fills.update(overrides or {})
    out = []
    for element_id, value in fills.items():
        el = elements[element_id]
        loc = locators.render(el.locator)
        if el.kind == "select":
            out.append(f"{loc}.select_option(label={value!r}){tag}")
        elif el.kind == "checkbox":
            out.append(f"{loc}.{'uncheck' if value == 'uncheck' else 'check'}(){tag}")
        else:
            out.append(f"{loc}.fill({_name_expr(value)}){tag}")
    return out


def render(case, screen: Screen, elements: dict[str, Element]) -> list[str]:
    """Body lines of a lifecycle test (indented by the caller). Literals are repr()'d."""
    if any(str(s.value or "").startswith("panel:") for s in case.steps if s.action == "lifecycle"):
        from . import panelflow
        return panelflow.render(case, screen, elements)
    rec = screen.lifecycle
    stages = [s.value for s in case.steps[1:]]
    delete = rec["delete"]
    lines = ["record = new_record()  # autotest-xxxxxxxx, new for every test run", "try:"]
    body = [f"goto(page, {screen.path!r})  # step 1"]
    submit = locators.render(elements[rec["submit_id"]].locator)
    row_args = f'{delete["role"]!r}, {delete["name"]!r}'
    previous = None
    for n, stage in enumerate(stages, 2):
        tag = f"  # step {n} ({stage})"
        variant = _variant(rec, stage)
        creation = _creation(rec, stage)
        if creation:
            body += _fill_lines(rec, elements, creation["overrides"], tag)
            body += [f"{submit}.click(){tag}", f'record["created"] = True{tag}', f"settle(page){tag}",
                     f"goto(page, {rec['list_path']!r}){tag}", f'expect_text(page, record["name"]){tag}']
            body += [f'expect_in_row(page, record["current"], {row_args}, {_name_expr(t)}){tag}'
                     for t in creation["row_shows"]]
            body += [f'expect_not_in_row(page, record["current"], {row_args}, {_name_expr(t)}){tag}'
                     for t in creation["row_hides"]]
        if stage == "create" or (variant and variant["kind"] == "duplicate"):
            body += _fill_lines(rec, elements, None, tag)
            body += [f"{submit}.click(){tag}", f'record["created"] = True{tag}', f"settle(page){tag}",
                     f"goto(page, {rec['list_path']!r}){tag}", f'expect_text(page, record["name"]){tag}']
        if variant:
            if variant["kind"] == "duplicate":
                body += [f'shown = page.get_by_text(record["name"]).count(){tag}',
                         f"goto(page, {screen.path!r}){tag}"]
            body += _fill_lines(rec, elements, {variant["field_id"]: variant["value"]}, tag)
            body += [f"{submit}.click(){tag}",
                     f'record["created"] = True  # if the save was accepted after all, clean_up removes it{tag}',
                     f"settle(page){tag}", f"expect_text(page, {_name_expr(variant['message'])}){tag}",
                     f"goto(page, {rec['list_path']!r}){tag}",
                     (f'expect(page.get_by_text(record["name"])).to_have_count(shown){tag}'
                      if variant["kind"] == "duplicate" else f'expect_no_text(page, record["name"]){tag}')]
        elif stage == "edit":
            e = rec["edit"]
            body += [f'own_control(page, record["name"], {e["role"]!r}, {e["name"]!r}).click(){tag}',
                     f"settle(page){tag}",
                     f'rename_record(page, record["name"], record["edited"], {e["save"]!r}){tag}',
                     f'record["current"] = record["edited"]{tag}', f"settle(page){tag}",
                     f"goto(page, {rec['list_path']!r}){tag}", f'expect_text(page, record["edited"]){tag}',
                     f'expect_no_text(page, record["name"]){tag}']
        elif stage == "details":
            d = rec["details"]
            link = 'record["current"]' if d["name"] == "{name}" else repr(d["name"])
            body += [f'own_control(page, record["current"], {d["role"]!r}, {link}).click(){tag}',
                     f"settle(page){tag}", f'expect_text(page, record["current"]){tag}']
            if previous == "edit":
                body.append(f'expect_no_text(page, record["name"]){tag}')
            made = _creation(rec, previous or "")
            if made:
                body += [f"expect_text(page, {_name_expr(t)}){tag}" for t in made["details_shows"]]
                body += [f"expect_no_text(page, {_name_expr(t)}){tag}" for t in made["details_hides"]]
            body.append(f"goto(page, {rec['list_path']!r}){tag}")
        elif stage == "delete":
            body += [f'own_control(page, record["current"], {delete["role"]!r}, {delete["name"]!r}, '
                     f'deleting=True).click(){tag}']
            if delete.get("confirm"):
                body.append(f"confirm_in_dialog(page, {delete['confirm']!r}){tag}")
            body += [f"settle(page){tag}", f"goto(page, {rec['list_path']!r}){tag}",
                     f'expect_no_text(page, record["current"]){tag}', f'record["deleted"] = True{tag}']
        previous = stage
    lines += ["    " + b for b in body]
    lines += ["finally:  # remove what this test created, even when it failed half-way",
              f"    clean_up(page, record, {rec['list_path']!r}, {delete['role']!r}, {delete['name']!r}, "
              f"{delete.get('confirm')!r})"]
    return lines
