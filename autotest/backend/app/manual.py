"""Manual cases: what exploration saw on the page but AutoTest will not do.

Exploration finds controls it must never use, or may not use in this run: jobs, deleting or closing existing
data, payment, logout, and forms that save data where no automated case covers the save. Each becomes a case
marked ``automation="manual"`` with the reason, so the list shows the scenario and a tester can run it.

Honesty rules
* A manual case is never executed and never gets a result: it cannot pass, fail or raise the pass rate.
  Reports and the Excel export show it as "Manual (not automated)".
* Every manual case comes from one observed control (its last step clicks it). Its expected result says the
  outcome was not observed; nothing is invented about what the application does.
* The validator only accepts a manual case whose last step is a control AutoTest refuses or did not cover, so
  an ordinary case cannot be turned into a manual one to hide a failure (``automation`` is not editable).
* A possible defect (test-environment mode, ``app/lifecycle.py``): the application accepted a save AutoTest
  expected it to refuse (a wrong e-mail/URL/phone format in a field whose label asks for one, or a second record
  with the same name). AutoTest deleted the record again and lists the scenario for a person to judge; it is
  never reported as a pass or a failure, because whether it is a defect depends on the application's rules.
* Nothing is listed twice: a control an automated case already clicks, or a feature a test-environment case
  already exercises on AutoTest's own record, gets no manual case; the same header/footer control (logout on
  every page) is listed once.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from .models import Element, LocatorSpec, Screen, TestCase, TestCaseDraft, TestStep
from .safety import is_hard_blocked_url, is_payment_url
from .writeguard import ID_SEGMENT, JOB_SEGMENT, MODIFY_SEGMENT

KINDS = ("payment", "account", "logout", "delete", "edit", "job", "save")
_PAYMENT = re.compile(r"(?i)\b(pay|payment|purchase|buy|place\s+order|confirm\s+order|submit\s+order|checkout|"
                      r"check\s+out|transfer|send\s+money|wire|donate)\b")
_ACCOUNT = re.compile(r"(?i)\b(close\s+account|deactivate|terminate|unsubscribe|cancel\s+(?:subscription|order|plan)|"
                      r"remove\s+(?:my\s+)?(?:account|user|profile))\b")
_LOGOUT = re.compile(r"(?i)\b(log\s*-?\s*out|sign\s*-?\s*out|logoff)\b")
_JOB_LABEL = re.compile(r"(?i)^\s*(?:re-?)?(?:run|start|execute|trigger|launch|deploy|restore|rollback|migrate|sync|"
                        r"import|mask|schedule|process|retry)\b")
_FIELDS = ("input", "textarea", "select", "checkbox", "radio", "slider", "file")

REASONS = {
    "payment": "Payment or checkout: AutoTest never pays or places orders.",
    "account": "Closes, cancels or deactivates an account or subscription: AutoTest never does this.",
    "logout": "Ends the session AutoTest is testing with, so it is never clicked.",
    "delete": "Deletes or changes existing data: AutoTest only deletes records it created itself.",
    "edit": "Changes an existing record: AutoTest only edits records it created itself.",
    "job": "Starts a job or bulk action: AutoTest never starts jobs.",
    "save_read_only": "Saves data: read-only runs never submit it.",
    "save": "Saves data, and no automated case covers this form in this run.",
    "possible_defect": "Possible defect: in test-environment mode the application accepted data AutoTest expected "
                       "it to refuse. A person decides whether the application should refuse it.",
}


def _path(url: str | None) -> str:
    return urlsplit(url or "").path or ""


def _shape(path: str) -> str:
    """/admin/projects/7/delete -> /admin/projects/*/delete: one case per control of a list, not one per row."""
    return "/".join("*" if ID_SEGMENT.match(seg) else seg for seg in path.split("/"))


def kind_of(el: Element) -> str | None:
    """Why AutoTest will not use this control by itself, or None when it may."""
    if el.disabled or el.kind in _FIELDS:
        return None
    text = el.label or ""
    href = el.href or ""
    if _PAYMENT.search(text) or (href and (is_payment_url(href) or re.search(r"(?i)/(checkouts?|payments?|pay)\b",
                                                                              _path(href)))):
        return "payment"
    if _ACCOUNT.search(text) or re.search(r"(?i)/account/(delete|close|deactivate)\b", _path(href)):
        return "account"
    if _LOGOUT.search(text) or re.search(r"(?i)/(log-?out|sign-?out|logoff)\b", _path(href)):
        return "logout"
    if el.destructive or (href and is_hard_blocked_url(href)):
        return "delete"
    if el.writes:
        segments = [s for s in _path(el.form_action or el.href).split("/") if s]
        if _JOB_LABEL.search(text) or any(JOB_SEGMENT.match(s) for s in segments):
            return "job"
        if any(MODIFY_SEGMENT.match(s) or ID_SEGMENT.match(s) for s in segments):
            return "edit"  # /projects/7/update, /users/7: the form changes a record that already exists
        return "save"
    return None


def _row_controls(screen: Screen) -> list[Element]:
    """The screen's repeated controls without a unique locator, as elements for classification and listing."""
    out = []
    for u in screen.unlocated or []:
        try:
            out.append(Element(id=u["id"], kind=u["kind"], label=u.get("label") or "", href=u.get("href"),
                               form_action=u.get("form_action"), form_method=u.get("form_method"),
                               writes=bool(u.get("writes")), destructive=bool(u.get("destructive")),
                               locator=LocatorSpec(strategy="css", value="[data-autotest-unlocated]")))
        except (KeyError, ValueError):
            continue
    return out


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]  # "Ends the session AutoTest is..." keeps its own capitals


def _screen_name(screen: Screen) -> str:
    return screen.name or screen.title or screen.path or screen.id


def _form_fields(screen: Screen, el: Element) -> list[Element]:
    if not el.form_action:
        return []
    return [e for e in screen.elements if e.kind in _FIELDS and e.form_action == el.form_action and not e.disabled]


def _title(kind: str, el: Element, where: str) -> str:
    label = (el.label or "the control").strip()[:60]
    return {
        "payment": f"{where}: complete the payment step with '{label}'",
        "account": f"{where}: '{label}' closes or cancels the account",
        "logout": f"Log out with '{label}'",
        "delete": f"{where}: delete an existing record with '{label}'",
        "edit": f"{where}: change an existing record with '{label}'",
        "job": f"{where}: start the job '{label}'",
        "save": f"{where}: save the form with '{label}'",
    }[kind]


def _covered(screens: list[Screen], automated: list[TestCase]) -> tuple[set[str], set[tuple[str, str]]]:
    """Element ids an automated case clicks, and (screen id, label) pairs a test-environment case exercises."""
    ids = {st.element_id for c in automated for st in c.steps if st.element_id and st.action in ("click", "press",
                                                                                                   "select", "check")}
    labels: set[tuple[str, str]] = set()
    lifecycle_screens = {c.screen_id for c in automated if any(st.action == "lifecycle" for st in c.steps)}
    for s in screens:
        rec = s.lifecycle or {}
        if s.id not in lifecycle_screens:
            continue
        if rec.get("submit_id"):
            ids.add(rec["submit_id"])
        for stage in ("delete", "edit"):
            if (rec.get(stage) or {}).get("name"):
                labels.add((s.id, rec[stage]["name"].strip().casefold()))
        if (rec.get("edit") or {}).get("save"):
            labels.add(("*", rec["edit"]["save"].strip().casefold()))  # the save button is on the edit page
    return ids, labels


def cases(screens: list[Screen], automated: list[TestCase], write_mode: str = "read_only",
          start_index: int = 1) -> list[TestCase]:
    """Manual cases for every observed control AutoTest will not use, numbered from start_index."""
    from .quality import trace_ids

    covered_ids, covered_labels = _covered(screens, automated)
    seen: set[tuple] = set()
    out: list[TestCase] = []
    # pages before the control states opened on them, so a control is listed on its page
    for screen in sorted(screens, key=lambda s: (s.kind != "page", s.id)):
        if screen.error:
            continue
        repeated = {u["id"]: u.get("count", 0) for u in screen.unlocated or [] if "id" in u}
        for el in [*screen.elements, *_row_controls(screen)]:
            kind = kind_of(el)
            if not kind or el.id in covered_ids:
                continue
            label = (el.label or "").strip().casefold()
            if (screen.id, label) in covered_labels or ("*", label) in covered_labels:
                continue
            target = _shape(_path(el.form_action or el.href))
            key = (kind, label, target) if el.global_nav or kind == "logout" else \
                (kind, label, target, _shape(screen.path))
            if key in seen:
                continue
            seen.add(key)
            where = _screen_name(screen)
            fields = _form_fields(screen, el) if kind in ("save", "edit", "payment", "job") else []
            files = [f for f in fields if f.kind == "file"]
            typed = [f for f in fields if f.kind != "file"]
            reason = REASONS["save_read_only" if kind == "save" and write_mode == "read_only" else kind]
            steps = [TestStep(action="goto", screen_id=screen.id),
                     *[TestStep(action="fill", element_id=f.id) for f in fields if f.kind in ("input", "textarea")],
                     TestStep(action="click", element_id=el.id)]
            evidence = (f"Seen on {screen.path}: {el.kind} '{el.label or el.id}'"
                        + (f", {repeated[el.id]} times (one per row; no unique locator, so never clicked by a "
                           "generated test)" if el.id in repeated else "")
                        + (f" (form action {el.form_action})" if el.form_action else "")
                        + (f" (link to {_path(el.href)})" if el.href else "") + ". Not used by AutoTest.")
            draft = TestCaseDraft(
                title=_title(kind, el, where), category="session" if kind == "logout" else "functional",
                functionality=where, steps=steps, evidence=evidence,
                expected_result=f"Not observed by AutoTest (not run: {_lower_first(reason.split(':')[0])}). The "
                                f"tester runs it and records what the application shows.",
                preconditions=[reason] + ([f"Fill in {', '.join(f.label or f.id for f in typed)} with valid "
                                           "test data first."] if typed else [])
                + ([f"Attach a suitable test file to {', '.join(f.label or f.id for f in files)}."] if files else []),
                objective=f"A tester checks what '{el.label or el.id}' does on {where}.",
                severity="major" if kind in ("payment", "account", "delete", "edit", "job") else "minor")
            case = TestCase(**draft.model_dump(), id=f"TC-{start_index + len(out):03d}", screen_id=screen.id,
                            source="heuristic", automation="manual", manual_reason=reason,
                            requires_writes=kind != "logout",
                            verification_level="manual", verifies=[], trace=trace_ids(draft))
            out.append(case)
    out += defects(screens, start_index + len(out))
    return out


def defects(screens: list[Screen], start_index: int = 1) -> list[TestCase]:
    """One manual case per invalid save the application accepted where refusing was expected (never a result)."""
    from .lifecycle import accepted_defects
    from .quality import trace_ids

    out: list[TestCase] = []
    for screen in screens:
        rec = screen.lifecycle or {}
        elements = {e.id: e for e in screen.elements}
        submit = elements.get(rec.get("submit_id") or "")
        if not submit or not rec.get("fills"):
            continue
        name_id = rec["fills"][0]["element_id"]
        for v in accepted_defects(rec):
            field = elements.get(v["field_id"])
            if not field:
                continue
            where, fname, label = _screen_name(screen), field.label or field.id, submit.label or "the save button"
            fill_ids = list(dict.fromkeys([name_id, field.id]))
            if v["kind"] == "duplicate":
                title = f"{where}: possible defect: '{label}' accepted a second record with the same {fname}"
                data = [f"{fname}: the same name twice (AutoTest used autotest-xxxxxxxx)"]
                saw = f"after a record named autotest-… was added, '{label}' with the same {fname} added a second one"
                check = f"whether {fname} must be unique"
            else:
                title = f"{where}: possible defect: '{label}' accepted '{v['value']}' as {fname}"
                data = [f"{fname}: {v['value']!r}", f"{elements[name_id].label or name_id}: a new name"]
                saw = f"'{label}' with {fname} '{v['value']}' (not a valid {v.get('format', 'value')}) saved the record"
                check = f"whether {fname} must be a valid {v.get('format', 'value')}"
            reason = REASONS["possible_defect"]
            draft = TestCaseDraft(
                title=title[:200], category="validation", functionality=where, severity="major",
                steps=[TestStep(action="goto", screen_id=screen.id),
                       *[TestStep(action="fill", element_id=i) for i in fill_ids if i in elements],
                       TestStep(action="click", element_id=submit.id)],
                evidence=f"Observed in test-environment mode on {screen.path}: {saw}. AutoTest deleted its record "
                         "again. Not counted as a pass or a failure.",
                expected_result=f"Not decided by AutoTest. A tester checks {check}; if so, the save should be "
                                "refused with a message and this is a defect.",
                preconditions=[reason, "Use a test environment; delete the record afterwards if it is saved."],
                test_data=data, objective=f"A tester decides {check} on {where}.")
            out.append(TestCase(**draft.model_dump(), id=f"TC-{start_index + len(out):03d}", screen_id=screen.id,
                                source="heuristic", automation="manual", manual_reason=reason, requires_writes=True,
                                verification_level="manual", verifies=[], trace=trace_ids(draft)))
    out += _panel_defects(screens, start_index + len(out))
    return out


def _panel_defects(screens: list[Screen], start_index: int) -> list[TestCase]:
    """Single-page create panels (app/panelflow.py): a duplicate name that was saved, or a saved value shown
    differently afterwards. Observations for a tester, never a pass or a failure."""
    from .panelflow import panels
    from .quality import trace_ids

    out: list[TestCase] = []
    reason = REASONS["possible_defect"]
    for screen in screens:
        elements = {e.id: e for e in screen.elements}
        for rec in panels(screen):
            create = elements.get(rec.get("create_id") or "")
            if not create:
                continue
            where, thing = _screen_name(screen), rec.get("thing") or "record"
            found = []
            if (rec.get("duplicate") or {}).get("accepted"):
                found.append((f"{where}: possible defect: a second {thing} with the same name was saved",
                              f"'{create.label}' saved a second {thing} named like the first (autotestx…)",
                              f"whether {thing} names must be unique"))
            by_id = {}
            for screen2 in screens:
                by_id.update({e.id: e for e in screen2.elements})
            for m in rec.get("roundtrip_mismatch") or []:
                label = (by_id.get(m["field_id"]).label if by_id.get(m["field_id"]) else m["field_id"])[:40]
                found.append((f"{where}: possible defect: {thing} field '{label}' shows '{m['shown'][:30]}' after "
                              f"saving '{m['saved'][:30]}'",
                              f"'{create.label}' saved '{m['saved']}' in '{label}'; selecting the {thing} again "
                              f"showed '{m['shown']}'",
                              f"whether '{label}' should show exactly what was saved"))
            for title, saw, check in found:
                draft = TestCaseDraft(
                    title=title[:200], category="validation", functionality=where, severity="major",
                    steps=[TestStep(action="goto", screen_id=screen.id), TestStep(action="click", element_id=create.id)],
                    evidence=f"Observed in test-environment mode on {screen.path}: {saw}. AutoTest deleted its "
                             "records again. Not counted as a pass or a failure.",
                    expected_result=f"Not decided by AutoTest. A tester checks {check}.",
                    preconditions=[reason, "Use a test environment; delete the records afterwards."],
                    objective=f"A tester decides {check} on {where}.")
                out.append(TestCase(**draft.model_dump(), id=f"TC-{start_index + len(out):03d}", screen_id=screen.id,
                                    source="heuristic", automation="manual", manual_reason=reason,
                                    requires_writes=True, verification_level="manual", verifies=[],
                                    trace=trace_ids(draft)))
    return out


def validate(case: TestCaseDraft, screens_by_id: dict[str, Screen]) -> list[str]:
    """A manual case: open a screen, optionally fill its fields, and end on a control AutoTest will not use."""
    issues = [] if case.title.strip() else ["Title is empty."]
    steps = case.steps
    if not steps or steps[0].action != "goto" or steps[0].screen_id not in screens_by_id:
        return issues + ["A manual case starts by opening a discovered screen."]
    screen = screens_by_id[steps[0].screen_id]
    elements = {e.id: e for e in [*screen.elements, *_row_controls(screen)]}
    last = steps[-1]
    if len(steps) < 2 or last.action != "click" or last.element_id not in elements:
        return issues + ["A manual case ends by clicking a control on its screen."]
    if not kind_of(elements[last.element_id]):
        issues.append(f"'{elements[last.element_id].label}' is a control AutoTest can test by itself: make it an "
                      "automated case instead of a manual one.")
    for st in steps[1:-1]:
        if st.action != "fill" or st.element_id not in elements or st.value or st.secret_env:
            issues.append("Between opening the screen and the final click, a manual case only names fields to fill.")
            break
    return issues
