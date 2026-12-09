"""Test-environment write mode for single-page apps: create -> check -> edit -> delete in a list + details panel.

Many single-page applications (Mage Data's Roles page, most admin consoles) have no HTML form that posts: a list
of records on the left, a "Create New Role" button that opens an empty details panel, a Save button that sends
JSON, and a "Delete Role" button for the record selected in the list. ``app/lifecycle.py`` only recognises POST
forms next to rows with Edit/Delete links, so on these pages nothing was ever created, changed or deleted.

For each "Create/Add/New <thing>" button whose panel exploration observed, AutoTest:

1. **rejected saves** (all writes aborted in the browser): Save on the empty panel, a name of special characters,
   a name that is too long. What the page says is recorded; if the page tried to send the request, nothing is
   concluded (the server's answer was not seen) and no case is made;
2. only when the page also shows a "Delete <thing>" control (so AutoTest can remove what it creates):
   * **create** a record named ``autotestx1a2b3c4d`` (letters and digits only: such apps often refuse "-"),
     filling every field of the panel (selects: "Yes" or the first real option; read-only date fields through
     their date picker: today, and the last later day shown for an end date), then Save;
     the list must show the name after a fresh load, and selecting it must show the values that were saved;
   * **edit**: rename to ``autoteste1a2b3c4d`` and change the description; after a fresh load the new name is
     listed, the old one is not, and the new description is shown;
   * **delete**: with the record selected (its name in the name field), the Delete control; after a fresh load
     the name is gone;
   * **duplicate**: a second record with the same name; refused with a message -> a case; accepted -> a possible
     defect for a person to judge (manual case), and both records are deleted.

Safety, enforced in code: every request goes through ``writeguard.decide``. The ids of AutoTest's records are
learned only from answers that show the marker as the record's own name (``Ledger.learn_record``), so the Delete
control can only ever reach a record AutoTest created; Delete is clicked only after the panel shows AutoTest's
own name. A record that could not be removed is reported by name.
"""

from __future__ import annotations

import re
import secrets
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from . import browserstate, connections, locators, writeguard
from .safety import is_read_post
from .lifecycle import MESSAGE, NAME_LABEL, _NETS, _settle
from .models import Element, Screen, TestCaseDraft, TestStep
from .pagewait import NetTracker, wait_quiet

CREATE_LABEL = re.compile(r"(?i)^\s*\+?\s*(?:create|add|new)\b(?:\s+new\b)?\s*(.*?)\s*$")
SAVE_LABEL = re.compile(r"(?i)^\s*(?:save|create|submit|add|ok|done|apply)\b")
DELETE_LABEL = re.compile(r"(?i)^\s*(?:delete|remove)\s+(.+?)\s*$")
DESC_LABEL = re.compile(r"(?i)desc|comment|note|remark|detail")
END_HINT = re.compile(r"(?i)end|to\b|until|expir|finish")
CONFIRM_LABEL = re.compile(r"(?i)^\s*(?:yes|ok|delete|confirm|remove|proceed)\b")
SUCCESS = re.compile(r"(?i)\b(success|successfully|created|saved|updated|deleted|added|removed)\b")
MAX_PANELS = 4
LONG_NAME = 300
SPECIAL = "!@#$%^&*()"


def new_name() -> str:
    return "autotestx" + secrets.token_hex(4)


def edited_name(name: str) -> str:
    return "autoteste" + name[len("autotestx"):]


def _entity(text: str) -> str:
    words = re.sub(r"[^a-z ]", "", (text or "").casefold()).split()
    return " ".join(w[:-1] if w.endswith("s") and len(w) > 3 else w for w in words)


# ---- candidates --------------------------------------------------------------
FILTER_HINT = re.compile(r"(?i)search|filter|sort|find|query")


def _is_filter(el: Element) -> bool:
    hint = f"{el.label} {el.placeholder or ''} {el.locator.value} {el.input_type or ''}"
    if FILTER_HINT.search(hint):
        return True
    return el.kind == "select" and bool(el.options) and bool(re.match(r"(?i)^\s*(all|any)\b", el.options[0]))



def candidates(screens: list[Screen]) -> list[dict]:
    """Create buttons on a page whose observed panel has a name field and a Save button, no passwords."""
    by_id = {s.id: s for s in screens}
    out, seen = [], set()
    for st in screens:
        if st.kind != "state" or st.trigger_action != "click" or not st.entry or st.fills:
            continue
        page = by_id.get(st.parent_id or "")
        if not page or page.kind != "page" or page.error or page.lifecycle:
            continue
        create = next((e for e in page.elements if e.id == st.entry[0]), None)
        m = CREATE_LABEL.match(create.label or "") if create and create.kind == "button" else None
        if not m or create.destructive or create.disabled:
            continue
        thing = m.group(1) or ""
        # The panel's own fields: not the list's search box or filters (which would hide the new record), even
        # when the page already shows a details panel with the same fields (Mage's Roles page does).
        fields = [e for e in st.elements if e.kind in ("input", "textarea", "select") and not e.disabled
                  and not e.global_nav and not _is_filter(e)
                  and not e.locator.value.startswith("tr:has(")]  # a table row's own control, not the panel's
        if any(e.sensitive or (e.input_type or "") in ("password", "file") for e in fields) \
                or any(connections.field_kind(e.label) in connections.CORE for e in fields):
            continue  # passwords, uploads and connection details are never filled with sample values
        name = next((e for e in fields if e.kind == "input" and not e.readonly and (e.input_type or "") in ("", "text")
                     and NAME_LABEL.search(f"{e.label} {e.placeholder or ''} {e.locator.value}")), None)
        save = next((e for e in st.elements if e.kind == "button" and SAVE_LABEL.match(e.label or "")
                     and not e.destructive and not e.disabled and e.id != create.id
                     and (e.label or "").strip() != (create.label or "").strip()), None)
        if not name or not save or (page.id, create.label) in seen:
            continue
        seen.add((page.id, create.label))
        delete = next((e for e in page.elements + st.elements if e.kind == "button" and e.destructive
                       and (dm := DELETE_LABEL.match(e.label or "")) and thing
                       and _entity(dm.group(1)) == _entity(thing)), None)
        out.append({"page": page, "state": st, "create": create, "name": name, "save": save, "delete": delete,
                    "thing": thing or "record", "fields": fields})
    return out[:MAX_PANELS]


# ---- in-browser steps ----------------------------------------------------------
def _texts(page) -> list[str]:
    try:
        raw = page.evaluate("() => document.body ? document.body.innerText : ''")
    except PlaywrightError:
        return []
    return list(dict.fromkeys(t.strip() for t in raw.split("\n") if 0 < len(t.strip()) <= 120))


def _appeared(before: list[str], after: list[str], names: tuple[str, ...]) -> list[str]:
    was = set(before)
    return [t for t in after if t not in was and not any(n in t for n in names)]


def _messages(appeared: list[str]) -> list[str]:
    return [t for t in appeared if MESSAGE.search(t) and len(t) <= 100][:4]


def _successes(appeared: list[str]) -> list[str]:
    return [t for t in appeared if SUCCESS.search(t) and len(t) <= 80][:2]


def _fill(loc, value: str) -> None:
    """Type, then leave the field: many apps take a typed value only on 'change' (when the field loses focus);
    Save straight after typing would otherwise send the old value (Mage's roles did)."""
    loc.fill(value)
    try:
        loc.blur()
    except PlaywrightError:
        pass


WATCH_JS = """() => { window.__autotestSeen = [];
  if (window.__autotestObs) return;
  window.__autotestObs = new MutationObserver(ms => { for (const m of ms) for (const n of (m.type === 'characterData' ? [m.target] : m.addedNodes)) {
    const t = ((n.innerText !== undefined ? n.innerText : n.textContent) || '').trim();
    if (t && t.length <= 120) window.__autotestSeen.push(...t.split('\\n').map(x => x.trim()).filter(Boolean)); } });
  window.__autotestObs.observe(document.body, {childList: true, subtree: true, characterData: true}); }"""


def _watch(page) -> None:
    """Record text the page adds from now on (toasts that disappear before the page settles)."""
    try:
        page.evaluate(WATCH_JS)
    except PlaywrightError:
        pass


def _seen(page) -> list[str]:
    try:
        return list(dict.fromkeys(page.evaluate("() => window.__autotestSeen || []")))
    except PlaywrightError:
        return []


def _loc(page, el: Element):
    return locators.resolve(page, el.locator)


def pick_date(page, field, which: str) -> str | None:
    """Open the field's date picker and click a day; the value the field then holds, or None."""
    field.click()
    page.wait_for_timeout(300)
    label = page.evaluate(writeguard.DATE_CELL_JS, which)
    if not label and which == "end":
        nxt = page.get_by_role("button", name=re.compile(writeguard.NEXT_MONTH))
        if nxt.count():
            nxt.first.click()
            page.wait_for_timeout(300)
            label = page.evaluate(writeguard.DATE_CELL_JS, which)
    if not label:
        page.keyboard.press("Escape")
        return None
    page.locator("[data-autotest-pick]").first.click()
    page.wait_for_timeout(200)
    value = field.input_value()
    return value or None


def _choose(el: Element) -> str | None:
    real = [o for o in el.options if o.strip() and not re.match(r"(?i)^\s*(choose|select|--|please|all)\b", o)]
    return next((o for o in real if o.strip().casefold() == "yes"), real[0] if real else None)


def fill_panel(page, cand: dict, name: str, overrides: dict | None = None) -> list[dict]:
    """Fill every field of the panel; what each field holds afterwards ({id, kind, value})."""
    overrides = overrides or {}
    filled = []
    dates_ = [e.id for e in cand["fields"] if e.readonly and e.kind == "input"]
    for el in cand["fields"]:
        loc = _loc(page, el)
        if el.id == cand["name"].id:
            value = overrides.get(el.id, name)
            _fill(loc, value)
            filled.append({"id": el.id, "kind": "text", "value": value})
        elif el.id in overrides:
            _fill(loc, overrides[el.id])
            filled.append({"id": el.id, "kind": "text", "value": overrides[el.id]})
        elif el.kind == "select":
            option = _choose(el)
            if option is None:
                continue
            loc.select_option(label=option)
            filled.append({"id": el.id, "kind": "select", "value": loc.input_value(), "text": option})
        elif el.readonly:  # a date shown by a picker
            which = "end" if END_HINT.search(f"{el.label} {el.placeholder or ''} {el.locator.value}") \
                or (len(dates_) > 1 and el.id == dates_[-1]) else "start"
            value = pick_date(page, loc, which)
            if value:
                filled.append({"id": el.id, "kind": "date", "value": value, "which": which})
        elif el.kind in ("input", "textarea"):
            t = (el.input_type or "").lower()
            if t in ("checkbox", "radio", "range", "color", "search"):
                continue
            value = {"email": f"{name}@example.test", "number": "1", "url": "https://example.test",
                     "tel": "5550100"}.get(t) or ("Created by AutoTest" if DESC_LABEL.search(el.label or "")
                                                   else "AutoTest sample")
            _fill(loc, value)
            filled.append({"id": el.id, "kind": "text", "value": value})
    return filled


def _select(page, cand: dict, name: str) -> bool:
    """Click the record `name` in the list; True when the panel then shows it in the name field. Some apps
    select their first record by themselves once the list has loaded, overriding an early click: tried again."""
    for _ in range(3):
        _settle(page)
        page.get_by_text(name, exact=True).first.click()
        _settle(page)
        try:
            if _loc(page, cand["name"]).input_value() == name:
                _ready(page)
                if _loc(page, cand["name"]).input_value() == name:
                    return True
        except PlaywrightError:
            pass
        page.wait_for_timeout(800)
    return False


def _ready(page) -> None:
    """A selected record's panel loads in rounds (Mage fetched a role's details twice, 1.4 s apart, and an edit
    typed in between was lost): wait for 1.5 s without a request and 0.8 s without a change."""
    net = _NETS.get(id(page))
    if net is None:
        page.wait_for_timeout(2000)
        return
    wait_quiet(page, net, net_ms=1500, dom_ms=800, net_max_ms=8000, dom_max_ms=5000, text=True)


def _shown(page, name: str) -> int:
    try:
        return page.get_by_text(name, exact=True).count()
    except PlaywrightError:
        return 0


def _delete(page, cand: dict, name: str, dialog: dict, load) -> dict | None:
    """Delete AutoTest's record `name` from the panel; {confirm, message} or None if it is still listed."""
    assert writeguard.OWN_MARK.fullmatch(name)
    url = cand["page"].url
    load(url, page)
    if not _shown(page, name) or not _select(page, cand, name):
        return None
    before = _texts(page)
    _watch(page)
    dialog["accept"] = True
    _loc(page, cand["delete"]).click()
    page.wait_for_timeout(400)
    confirm = None
    box = page.locator(writeguard.DIALOG_SELECTOR)
    if box.count():
        button = box.last.get_by_role("button", name=CONFIRM_LABEL)
        if button.count():
            confirm = (button.first.inner_text() or "").strip()
            button.first.click()
    _settle(page)
    dialog["accept"] = False
    message = _successes(_appeared(before, _seen(page) + _texts(page), (name,)))
    load(url, page)
    if _shown(page, name):
        return None
    return {"confirm": confirm, "message": message[0] if message else None}


def _save(page, cand: dict, names: tuple[str, ...]) -> list[str]:
    """Click Save; the lines the page showed afterwards that it did not show before (toasts included)."""
    before = _texts(page)
    _watch(page)
    _loc(page, cand["save"]).click()
    _settle(page)
    return list(dict.fromkeys(_appeared(before, _seen(page) + _texts(page), names)))


def _create(page, cand: dict, name: str, load, overrides: dict | None = None) -> tuple[list[dict], list[str]]:
    load(cand["page"].url, page)
    _loc(page, cand["create"]).click()
    _settle(page)
    filled = fill_panel(page, cand, name, overrides)
    return filled, _save(page, cand, (name,))


# ---- exploration -------------------------------------------------------------
def _handlers(origin: str, ledger, blocked: list, attempted: list, strict: dict, dialog: dict, telemetry):
    """Request guard, response learner and dialog handler for one panel context (Playwright passes a route
    handler its request as a second argument, so nothing here may take extra parameters)."""
    host = urlsplit(origin).netloc

    def route(rt) -> None:
        req = rt.request
        same = urlsplit(req.url).netloc == host
        if strict["on"] and same and req.method.upper() not in writeguard.SAFE_METHODS \
                and not is_read_post(req.method, req.url, origin):
            attempted.append(f"{req.method} {urlsplit(req.url).path}")
            return rt.abort()
        try:
            body = req.post_data
        except Exception:  # binary bodies
            body = None
        reason = writeguard.decide(req.method, req.url, req.resource_type, body, origin, ledger, telemetry)
        if reason:
            if req.method.upper() not in writeguard.SAFE_METHODS or req.resource_type == "document":
                blocked.append(f"{req.method} {urlsplit(req.url).path}: {reason}")
            return rt.abort()
        return rt.continue_()

    def learn(resp) -> None:
        req = resp.request
        if req.method.upper() == "GET" and urlsplit(req.url).netloc == host \
                and "json" in (resp.headers.get("content-type") or ""):
            try:
                ledger.learn_record(req.url, resp.text())
            except PlaywrightError:
                pass

    def on_dialog(d) -> None:
        dialog["seen"] = True
        accept, dialog["accept"] = dialog["accept"], False
        d.accept() if accept else d.dismiss()

    return route, learn, on_dialog


def discover(browser, screens: list[Screen], origin: str, *, context_options: dict, storage_state, load, report,
             warn: list[str], deadline: float, telemetry=None) -> int:
    done = 0
    for cand in candidates(screens):
        if time.monotonic() > deadline:
            warn.append("Test-environment mode: time budget reached before every create panel was tried.")
            break
        page_screen: Screen = cand["page"]
        ledger, blocked, attempted = writeguard.Ledger(), [], []
        dialog = {"accept": False, "seen": False}
        strict = {"on": False}
        context = browser.new_context(**context_options, storage_state=storage_state)
        browserstate.apply(context, storage_state)

        route, learn, on_dialog = _handlers(origin, ledger, blocked, attempted, strict, dialog, telemetry)
        context.route("**/*", route)
        context.on("response", learn)
        page = context.new_page()
        page.on("dialog", on_dialog)
        page.set_default_timeout(8000)
        page.set_default_navigation_timeout(90000)  # slow links (VPN): loading a page is not the thing under test
        _NETS[id(page)] = NetTracker().attach(page)
        record = {"kind": "panel", "thing": cand["thing"], "create_id": cand["create"].id,
                  "state_id": cand["state"].id, "name_id": cand["name"].id, "save_id": cand["save"].id,
                  "delete_id": cand["delete"].id if cand["delete"] else None,
                  "field_ids": [e.id for e in cand["fields"]], "rejects": [], "created": None, "edit": None,
                  "delete": None, "duplicate": None, "left_behind": [], "roundtrip_mismatch": []}
        try:
            report(f"Test environment: trying '{cand['create'].label}' on {page_screen.path}")
            _rejects(page, cand, record, strict, attempted, load)
            if cand["delete"]:
                _full(page, cand, record, dialog, load, report, warn)
            else:
                warn.append(f"Test-environment mode: '{cand['create'].label}' on {page_screen.path} was not used to "
                            f"save anything: no 'Delete {cand['thing']}' control was seen, so a record it created "
                            "could not be removed again. Only its rejected saves are tested.")
        except (PlaywrightError, AssertionError) as exc:
            warn.append(f"Test-environment mode: '{cand['create'].label}' on {page_screen.path} stopped: "
                        f"{str(exc).splitlines()[0][:150] if str(exc) else type(exc).__name__}")
        finally:
            strict["on"] = False
            try:
                _sweep(page, cand, record, dialog, load, warn)
            except PlaywrightError:
                pass
            _NETS.pop(id(page), None)
            context.close()
        if blocked:
            warn.append(f"Test-environment mode on {page_screen.path}: the own-data guard blocked "
                        + "; ".join(dict.fromkeys(blocked))[:400])
        if record["rejects"] or record["created"]:
            page_screen.lifecycle = page_screen.lifecycle or {"kind": "panel", "panels": []}
            page_screen.lifecycle.setdefault("panels", []).append(record)
            done += 1
    return done


def _rejects(page, cand: dict, record: dict, strict: dict, attempted: list, load) -> None:
    """Saves the page must refuse, with every write aborted: what the page says, and that nothing was sent."""
    variants = [("empty", {cand["name"].id: ""}, True), ("special", {cand["name"].id: SPECIAL}, False),
                ("too_long", {cand["name"].id: "autotestx" + "a" * (LONG_NAME - 9)}, False)]
    strict["on"] = True
    try:
        for kind, values, empty_form in variants:
            attempted.clear()
            load(cand["page"].url, page)
            _loc(page, cand["create"]).click()
            _settle(page)
            if not empty_form:
                fills = fill_panel(page, cand, "autotestx00000000", values)
                record.setdefault("reject_fills", [f for f in fills if f["id"] not in values])
            attempted.clear()  # only what Save itself sends counts
            messages = _messages(_save(page, cand, ("autotestx00000000",)))
            if attempted:  # the page sent it: only the server could say whether it is refused
                continue
            if messages:
                record["rejects"].append({"id": kind, "messages": messages, "values": values, "empty": empty_form})
    finally:
        strict["on"] = False


def _full(page, cand: dict, record: dict, dialog: dict, load, report, warn: list[str]) -> None:
    by_id = {e.id: e for e in cand["fields"]}
    where = cand["page"].path
    name = new_name()
    record["names"] = [name]
    report(f"Test environment: creating '{name}' with '{cand['create'].label}' on {where}")
    filled, appeared = _create(page, cand, name, load)
    load(cand["page"].url, page)
    if not _shown(page, name):
        problems = _messages(appeared)
        warn.append(f"Test-environment mode: '{cand['save'].label}' after '{cand['create'].label}' on {where} did not "
                    f"add '{name}' to the list" + (f" (the page said: {'; '.join(problems)})" if problems else "")
                    + "; no create/edit/delete case is generated.")
        return
    selected = _select(page, cand, name)
    same, differ = [], []
    for f in filled:
        if f["id"] == cand["name"].id:
            continue
        try:
            now = _loc(page, by_id[f["id"]]).input_value()
        except PlaywrightError:
            continue
        (same if now == f["value"] else differ).append({**f, "shown": now})
    record["created"] = {"message": (_successes(appeared) or [None])[0], "selected": selected,
                         "fills": filled, "roundtrip": [f["id"] for f in same]}
    for f in differ:
        record["roundtrip_mismatch"].append({"field_id": f["id"], "saved": f["value"], "shown": f["shown"]})

    # edit: new name and description
    current = name
    if selected:
        new = edited_name(name)
        desc = next((e for e in cand["fields"] if e.id != cand["name"].id and e.kind in ("input", "textarea")
                     and not e.readonly and DESC_LABEL.search(e.label or "")), None)
        _fill(_loc(page, cand["name"]), new)
        if desc:
            _fill(_loc(page, desc), "Edited by AutoTest")
        appeared = _save(page, cand, (name, new))
        load(cand["page"].url, page)
        if _shown(page, new) and not _shown(page, name):
            current = new
            record["names"].append(new)
            desc_ok = bool(desc) and _select(page, cand, new) and _loc(page, desc).input_value() == "Edited by AutoTest"
            record["edit"] = {"message": (_successes(appeared) or [None])[0],
                              "desc_id": desc.id if desc_ok else None}
        else:
            problems = _messages(appeared)
            warn.append(f"Test-environment mode: renaming '{name}' on {where} was not shown in the list after a "
                        "fresh load" + (f" (the page said: {'; '.join(problems)})" if problems else "")
                        + "; no edit case is generated.")

    # delete
    deleted = _delete(page, cand, current, dialog, load)
    if not deleted:
        warn.append(f"Test-environment mode: deleting AutoTest's own '{current}' on {where} did not remove it.")
        return
    record["delete"] = deleted

    # duplicate name
    second = new_name()
    record["names"].append(second)
    _create(page, cand, second, load)
    load(cand["page"].url, page)
    if _shown(page, second) == 1:
        _, appeared = _create(page, cand, second, load)
        load(cand["page"].url, page)
        count = _shown(page, second)
        messages = _messages(appeared)
        if count == 1 and messages:
            record["duplicate"] = {"accepted": False, "messages": messages}
        elif count >= 2:
            record["duplicate"] = {"accepted": True, "messages": _successes(appeared)}
            warn.append(f"Test-environment mode: '{cand['create'].label}' on {where} saved a second record with "
                        f"the same name '{second}' (possible defect; listed for a tester).")
        for _ in range(3):
            if not _delete(page, cand, second, dialog, load):
                break


def _sweep(page, cand: dict, record: dict, dialog: dict, load, warn: list[str]) -> None:
    """Whatever AutoTest created and is still listed: delete it, and report what could not be removed."""
    names = record.get("names") or []
    if not names or not cand["delete"]:
        return
    load(cand["page"].url, page)
    for name in names:
        for _ in range(3):
            if not _shown(page, name) or not _delete(page, cand, name, dialog, load):
                break
    load(cand["page"].url, page)
    record["left_behind"] = [n for n in names if _shown(page, n)]
    if record["left_behind"]:
        warn.append(f"Test-environment mode: AutoTest could not delete its own test record(s) "
                    f"{', '.join(record['left_behind'])} on {cand['page'].path}; please delete them by hand.")


# ---- cases -----------------------------------------------------------------------
def panels(screen: Screen | None) -> list[dict]:
    rec = screen.lifecycle if screen else None
    return list(rec.get("panels") or []) if rec and rec.get("kind") == "panel" else []


def _panel(screen: Screen | None, stage: str) -> tuple[dict | None, str]:
    m = re.match(r"^panel:(\d+):(.+)$", stage or "")
    if not m:
        return None, ""
    found = panels(screen)
    i = int(m.group(1))
    return (found[i] if i < len(found) else None), m.group(2)


_REJECT_TEXT = {"empty": "an empty form", "special": "a name of special characters only",
                "too_long": f"a name of {LONG_NAME} characters"}


def cases(screen: Screen) -> list[tuple[str, TestCaseDraft, str]]:
    out = []
    by_id = {e.id: e for e in screen.elements}
    pre = ["Test-environment write mode (per run).",
           "Only records this test creates (autotestx…) are changed or deleted."]
    for i, rec in enumerate(panels(screen)):
        thing = rec["thing"] or "record"
        create = by_id.get(rec["create_id"])
        label = create.label if create else f"Create {thing}"
        go = TestStep(action="goto", screen_id=screen.id)
        step = lambda stage, i=i: TestStep(action="lifecycle", screen_id=screen.id, value=f"panel:{i}:{stage}")  # noqa
        for r in rec["rejects"]:
            msgs = "; ".join(f"'{m}'" for m in r["messages"])
            out.append((screen.id, TestCaseDraft(
                title=f"{thing}: '{label}' with {_REJECT_TEXT[r['id']]} is refused ({msgs})",
                category={"empty": "empty_input", "special": "invalid_input", "too_long": "boundary"}[r["id"]],
                priority="P", functionality=thing, severity="minor",
                steps=[go, step(f"reject:{r['id']}")],
                expected_result=f"Save with {_REJECT_TEXT[r['id']]} shows {msgs} and sends nothing to the server.",
                evidence=f"Observed in test-environment mode with every write blocked: Save showed {msgs} and the "
                         "page made no request.", preconditions=pre[:1]), "lifecycle"))
        if not (rec.get("created") and rec.get("delete")):
            continue
        evidence = (f"Observed in test-environment mode: '{label}' saved autotestx…, which a fresh load of "
                    f"{screen.path} listed; " + ("renaming it was saved; " if rec.get("edit") else "")
                    + f"'Delete {thing}' with it selected removed it.")
        checks = len(rec["created"]["roundtrip"])
        out.append((screen.id, TestCaseDraft(
            title=f"{thing}: '{label}' saves a new {thing} that is listed"
                  + (f" and shows its {checks} saved value(s)" if checks else ""),
            category="functional", priority="P", functionality=thing, severity="major",
            steps=[go, step("create"), step("delete")],
            expected_result=f"A new {thing} autotestx… appears in the list after a fresh load"
                            + (f"; selecting it shows the {checks} value(s) entered" if checks else "")
                            + f"; 'Delete {thing}' then removes it.",
            evidence=evidence, preconditions=pre, test_data=["autotestx + 8 hex digits (generated per test run)"]),
            "lifecycle"))
        if rec.get("edit"):
            out.append((screen.id, TestCaseDraft(
                title=f"{thing}: a new {thing} can be renamed" + (" and its description changed"
                                                                   if rec["edit"].get("desc_id") else ""),
                category="state_transition", priority="P", functionality=thing, severity="major",
                steps=[go, step("create"), step("edit"), step("delete")],
                expected_result="After Save, a fresh load lists autoteste… and no longer autotestx…"
                                + ("; selecting it shows 'Edited by AutoTest'." if rec["edit"].get("desc_id") else "."),
                evidence=evidence, preconditions=pre), "lifecycle"))
        dup = rec.get("duplicate")
        if dup and not dup["accepted"]:
            msgs = "; ".join(f"'{m}'" for m in dup["messages"])
            out.append((screen.id, TestCaseDraft(
                title=f"{thing}: a second {thing} with the same name is refused ({msgs})",
                category="validation", priority="P", functionality=thing, severity="major",
                steps=[go, step("create"), step("duplicate"), step("delete")],
                expected_result=f"The second Save shows {msgs}; the list still shows the name once.",
                evidence=f"Observed in test-environment mode: saving the same name again showed {msgs} and the "
                         "list kept one record.", preconditions=pre), "lifecycle"))
    return out


def validate(case, screens_by_id: dict[str, Screen]) -> list[str]:
    steps = case.steps
    screen = screens_by_id.get(steps[0].screen_id or "") if steps and steps[0].action == "goto" else None
    stages = [s.value or "" for s in steps[1:] if s.action == "lifecycle"]
    if not screen or len(stages) != len(steps) - 1:
        return ["A panel case is goto followed by its observed stages only."]
    found = [_panel(screen, st) for st in stages]
    if any(rec is None for rec, _ in found) or len({id(rec) for rec, _ in found}) != 1:
        return ["Every stage must belong to one create panel observed on this screen."]
    rec = found[0][0]
    kinds = [k for _, k in found]
    if len(kinds) == 1 and kinds[0].startswith("reject:"):
        return [] if any(r["id"] == kinds[0][7:] for r in rec["rejects"]) else ["That refusal was not observed."]
    if kinds[0] != "create" or kinds[-1] != "delete" or not (rec.get("created") and rec.get("delete")):
        return ["A panel case creates its own record first and deletes it last."]
    middle = kinds[1:-1]
    if middle == ["edit"] and rec.get("edit"):
        return []
    if middle == ["duplicate"] and rec.get("duplicate") and not rec["duplicate"]["accepted"]:
        return []
    return [] if middle == [] else ["That stage was not observed on this panel."]


def describe(stage: str, screen: Screen | None) -> str:
    rec, kind = _panel(screen, stage)
    thing = (rec or {}).get("thing") or "record"
    if kind.startswith("reject:"):
        r = next((x for x in (rec or {}).get("rejects", []) if x["id"] == kind[7:]), None)
        return f"Save with {_REJECT_TEXT.get(kind[7:], kind)} shows " + "; ".join(r["messages"] if r else [])
    return {"create": f"a new {thing} autotestx… is listed after a fresh load and shows its saved values",
            "edit": "after renaming, a fresh load lists autoteste… and not autotestx…",
            "delete": f"with it selected, 'Delete {thing}' removes it from the list",
            "duplicate": "a second record with the same name is refused"}.get(kind, stage)


# ---- generated test code --------------------------------------------------------------
def _spec_lines(screen: Screen, rec: dict, elements: dict[str, Element]) -> list[str]:
    def lam(eid):
        # a Playwright locator is lazy: it finds the element again each time it is used
        return locators.render(elements[eid].locator) if eid in elements else "None"

    fields = []
    created = rec.get("created") or {}
    for f in created.get("fills") or rec.get("reject_fills") or []:
        if f["id"] == rec["name_id"]:
            continue
        el = elements.get(f["id"])
        if el is None:
            continue
        kind = f["kind"]
        value = f.get("which") if kind == "date" else (f.get("text") if kind == "select" else f["value"])
        fields.append(f"        ({lam(f['id'])}, {kind!r}, {value!r}, {f['id'] in (created.get('roundtrip') or [])!r}),")
    return ["SPEC = {",
            f"    'list': {screen.path!r},",
            f"    'create': {lam(rec['create_id'])},",
            f"    'name': {lam(rec['name_id'])},",
            f"    'save': {lam(rec['save_id'])},",
            f"    'delete': {lam(rec['delete_id']) if rec.get('delete_id') else 'None'},",
            f"    'confirm': {(rec.get('delete') or {}).get('confirm')!r},",
            "    'fields': [", *fields, "    ],",
            "}"]


def render(case, screen: Screen, elements: dict[str, Element]) -> list[str]:
    stages = [s.value for s in case.steps if s.action == "lifecycle"]
    rec, _ = _panel(screen, stages[0])
    kinds = [_panel(screen, s)[1] for s in stages]
    lines = _spec_lines(screen, rec, elements)
    if kinds[0].startswith("reject:"):
        r = next(x for x in rec["rejects"] if x["id"] == kinds[0][7:])
        name_value = next(iter(r["values"].values()), "")
        lines += [f"attempted = panel_reject(page, SPEC, {name_value!r}, fill={not r['empty']!r})",
                  *(f"expect(page.get_by_text({m!r}, exact=True).first).to_be_visible()" for m in r["messages"]),
                  "assert not attempted, f'The page sent {attempted} although the save should be refused'"]
        return lines
    created, edit = rec["created"], rec.get("edit") or {}
    lines += ["rec = panel_record()", "try:",
              "    filled = panel_create(page, SPEC, rec)"]
    if created.get("message"):
        lines.append(f"    expect(page.get_by_text({created['message']!r}, exact=True).first).to_be_visible()")
    lines += ["    goto(page, SPEC['list'])",
              "    expect(page.get_by_text(rec['name'], exact=True).first).to_be_visible()",
              "    panel_select(page, SPEC, rec['name'])",
              "    for field, value in filled:",
              "        expect(field).to_have_value(value)  # the saved values come back"]
    if "edit" in kinds:
        lines += ["    panel_rename(page, SPEC, rec, " + (locators.render(elements[edit['desc_id']].locator)
                                                       if edit.get("desc_id") in elements else "None") + ")"]
        if edit.get("message"):
            lines.append(f"    expect(page.get_by_text({edit['message']!r}, exact=True).first).to_be_visible()")
        lines += ["    goto(page, SPEC['list'])",
                  "    expect(page.get_by_text(rec['edited'], exact=True).first).to_be_visible()",
                  "    expect(page.get_by_text(rec['name'], exact=True)).to_have_count(0)"]
        if edit.get("desc_id") in elements:
            lines += ["    panel_select(page, SPEC, rec['edited'])",
                      f"    expect({locators.render(elements[edit['desc_id']].locator)}).to_have_value('Edited by AutoTest')"]
    if "duplicate" in kinds:
        lines += ["    panel_create(page, SPEC, rec, again=True)",
                  *(f"    expect(page.get_by_text({m!r}, exact=True).first).to_be_visible()"
                    for m in rec["duplicate"]["messages"]),
                  "    goto(page, SPEC['list'])",
                  "    expect(page.get_by_text(rec['name'], exact=True)).to_have_count(1)"]
    lines += ["    panel_delete(page, SPEC, rec)",
              "    goto(page, SPEC['list'])",
              "    expect(page.get_by_text(rec['current'], exact=True)).to_have_count(0)",
              "finally:",
              "    panel_clean_up(page, SPEC, rec)"]
    return lines
