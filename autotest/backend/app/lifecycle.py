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

from . import connections, locators, writeguard
from .models import Element, Screen, TestCaseDraft, TestStep

MAX_LIFECYCLES = 3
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
             report, warn: list[str], deadline: float, telemetry=None) -> int:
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

        route, learn, on_dialog = _handlers(origin, ledger, blocked, dialog, telemetry)
        context.route("**/*", route)
        context.on("response", learn)
        page = context.new_page()
        page.on("dialog", on_dialog)
        page.set_default_timeout(5000)
        try:
            record = _run_one(page, cand, screen, origin, ledger, dialog, load, report, warn, by_url)
        except PlaywrightError as exc:
            warn.append(f"Test-environment mode: add form on {screen.path} could not be used: "
                        f"{str(exc).splitlines()[0][:150]}")
            record = None
        finally:
            context.close()
        if blocked:
            warn.append(f"Test-environment mode on {screen.path}: the own-data guard blocked "
                        + "; ".join(dict.fromkeys(blocked))[:400])
        if record:
            record["blocked"] = list(dict.fromkeys(blocked))[:10]
            screen.lifecycle = record
            done += 1
    return done


def _settle(page) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=4000)
    except PlaywrightError:
        pass
    page.wait_for_timeout(300)


def _shows(page, text: str) -> bool:
    try:
        return page.get_by_text(text).count() > 0
    except PlaywrightError:
        return False


def _run_one(page, cand, screen: Screen, origin: str, ledger, dialog, load, report, warn, by_url) -> dict | None:
    elements = {e.id: e for e in screen.elements}
    load(screen.url, page)
    if not page.evaluate(_HAS_ROW_CONTROLS_JS, [EDIT_TEXT, DELETE_TEXT]):
        warn.append(f"Test-environment mode: the form posting to {cand['action']} on {screen.path} was not used: "
                    "no list with Edit/Delete controls is shown next to it, so a record it creates could not be "
                    "found or removed.")
        return None
    name = new_name()
    report(f"Test environment: adding '{name}' with '{cand['submit'].label}' on {screen.path}")
    for fill in cand["fills"]:
        el = elements[fill["element_id"]]
        loc = locators.resolve(page, el.locator)
        value = fill["value"].replace("{name}", name)
        if el.kind == "select":
            loc.select_option(label=value)
        elif el.kind == "checkbox":
            loc.check()
        else:
            loc.fill(value)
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
              "edit": None, "delete": None, "left_behind": []}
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

    # delete, inside the record's own row
    spec = page.evaluate(_ROW_CONTROLS_JS, [current, EDIT_TEXT, DELETE_TEXT]) if _shows(page, current) else None
    spec = (spec or {}).get("delete")
    if spec:
        row, ctl = own_row(page, current, spec["role"], spec["name"])
        harvest(ledger, row, ctl)
        dialog["accept"], dialog["seen"] = True, False
        ctl.click()
        page.wait_for_timeout(400)
        confirm = None
        modal = page.locator(writeguard.DIALOG_SELECTOR)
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
        if not _shows(page, current):
            record["delete"] = {"role": spec["role"], "name": spec["name"], "confirm": confirm,
                                "native_dialog": dialog["seen"]}
    if not record["delete"]:
        load(list_url, page)
        record["left_behind"] = [n for n in (name, edited_name(name)) if _shows(page, n)]
        if record["left_behind"]:
            warn.append(f"Test-environment mode: AutoTest could not delete its own test record "
                        f"{', '.join(record['left_behind'])} on {record['list_path']}; please delete it by hand.")
        warn.append(f"Test-environment mode: deleting the record on {screen.path} was not observed, so no "
                    "add/edit/delete case is generated for this form (a case must remove what it creates).")
    return record


# ---- cases -------------------------------------------------------------------
def _thing(screen: Screen) -> str:
    base = (screen.headings[0] if screen.headings else screen.name or screen.path).strip()
    return base[:40] or screen.path


def cases(screens: list[Screen]) -> list[tuple[str, TestCaseDraft, str]]:
    """(screen_id, draft, 'lifecycle') for every observed lifecycle that ends with a delete."""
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
    return out


def validate(case, screens_by_id: dict[str, Screen]) -> list[str]:
    """A lifecycle case must replay stages that were observed, in order, and end by deleting its record."""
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
    if stages not in (["create", "delete"], ["create", "edit", "delete"]):
        return ["A lifecycle case is create, (edit), delete: it must remove the record it creates."]
    if "edit" in stages and not rec.get("edit"):
        return ["Renaming the record was never observed on this screen (unsupported assumption)."]
    if not rec.get("created") or not rec.get("delete"):
        return ["Creating and deleting the record were not both observed on this screen."]
    return []


def describe(stage: str, screen: Screen | None) -> str:
    where = (screen.lifecycle or {}).get("list_path", "the list") if screen else "the list"
    return {"create": f"a new autotest-… record appears on {where}",
            "edit": f"after renaming, {where} shows autotest-edited-… and not the old name",
            "delete": f"after Delete in its row, the record is no longer shown on {where}"}.get(stage, stage)


# ---- code generation -----------------------------------------------------------
def render(case, screen: Screen, elements: dict[str, Element]) -> list[str]:
    """Body lines of a lifecycle test (indented by the caller). Literals are repr()'d."""
    rec = screen.lifecycle
    stages = [s.value for s in case.steps[1:]]
    delete = rec["delete"]
    lines = ["record = new_record()  # autotest-xxxxxxxx, new for every test run", "try:"]
    body = [f"goto(page, {screen.path!r})  # step 1"]
    for n, stage in enumerate(stages, 2):
        tag = f"  # step {n} ({stage})"
        if stage == "create":
            for fill in rec["fills"]:
                el = elements[fill["element_id"]]
                loc = locators.render(el.locator)
                value = fill["value"]
                if el.kind == "select":
                    body.append(f"{loc}.select_option(label={value!r}){tag}")
                elif el.kind == "checkbox":
                    body.append(f"{loc}.check(){tag}")
                elif "{name}" in value:
                    before, _, after = value.partition("{name}")
                    expr = " + ".join(x for x in (repr(before) if before else "", 'record["name"]',
                                                    repr(after) if after else "") if x)
                    body.append(f"{loc}.fill({expr}){tag}")
                else:
                    body.append(f"{loc}.fill({value!r}){tag}")
            body += [f"{locators.render(elements[rec['submit_id']].locator)}.click(){tag}",
                     f'record["created"] = True{tag}', f"settle(page){tag}",
                     f"goto(page, {rec['list_path']!r}){tag}", f'expect_text(page, record["name"]){tag}']
        elif stage == "edit":
            e = rec["edit"]
            body += [f'own_control(page, record["name"], {e["role"]!r}, {e["name"]!r}).click(){tag}',
                     f"settle(page){tag}",
                     f'rename_record(page, record["name"], record["edited"], {e["save"]!r}){tag}',
                     f'record["current"] = record["edited"]{tag}', f"settle(page){tag}",
                     f"goto(page, {rec['list_path']!r}){tag}", f'expect_text(page, record["edited"]){tag}',
                     f'expect_no_text(page, record["name"]){tag}']
        elif stage == "delete":
            body += [f'own_control(page, record["current"], {delete["role"]!r}, {delete["name"]!r}, '
                     f'deleting=True).click(){tag}']
            if delete.get("confirm"):
                body.append(f"confirm_in_dialog(page, {delete['confirm']!r}){tag}")
            body += [f"settle(page){tag}", f"goto(page, {rec['list_path']!r}){tag}",
                     f'expect_no_text(page, record["current"]){tag}', f'record["deleted"] = True{tag}']
    lines += ["    " + b for b in body]
    lines += ["finally:  # remove what this test created, even when it failed half-way",
              f"    clean_up(page, record, {rec['list_path']!r}, {delete['role']!r}, {delete['name']!r}, "
              f"{delete.get('confirm')!r})"]
    return lines
