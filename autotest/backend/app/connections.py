"""Forms that need connection details, and the saved credentials that fill them.

An application like Mage's asks for many kinds of connection: databases, repositories, mail servers, APIs,
identity providers... Exploration records every form it sees; this module recognises the ones that ask for
connection details by their field labels, whatever the system is, and matches each to a saved credential.

* Nothing here sees a value: matching uses field *names*. Values reach only the generated test process,
  as environment variables, for the credentials a person linked to the run (see ``env_name``).
* A form with no matching credential is listed as "needs details" on the run page, where a person links a
  saved credential or saves new details with the form's own field names. This is the "ask" step: it
  happens after exploration, because read-only exploration never submits a form and so could not use
  the details earlier. Using them during exploration (and seeing what the application answers) needs
  approved write mode.
* Generated cases only check what is grounded: fields with browser checks (type, pattern, range) accept
  the saved values. Whether the connection *works*, or whether a disabled "Test connection" button becomes
  usable, is not guessed: exploration never saw either happen, and the case validator refuses checks of
  things that were not observed.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from pydantic import BaseModel, Field

from .heuristics import _forms, _main_heading, sample_value, screen_name
from .models import Screen, TestCaseDraft, TestStep

# Kinds of connection field, recognised from the label (first match wins).
KINDS: list[tuple[str, re.Pattern]] = [(k, re.compile(p, re.I)) for k, p in [
    ("password", r"pass(word|phrase)?\b|\bpwd\b"),
    ("api_key", r"api.?key|access.?key|secret|token|private.?key"),
    ("client_id", r"client.?id|app(lication)?.?id|consumer.?key"),
    ("port", r"\bport\b"),
    ("url", r"\bur[il]\b|connection.?string|\bjdbc\b|\bdsn\b|webhook"),
    ("host", r"\bhost(.?name)?\b|\bserver\b|\bendpoint\b|\bip\b|\baddress\b"),
    ("database", r"\bdatabase\b|\bdb\b|\bdb.?name\b|\bschema\b|service.?name|\bsid\b|catalog|warehouse"),
    ("repository", r"\brepo(sitory)?\b|\bbranch\b|\bgit\b"),
    ("tenant", r"tenant|\bdomain\b|realm|organi[sz]ation|workspace|\bdirectory\b"),
    ("region", r"region|\bzone\b"),
    ("bucket", r"bucket|container|share|\bpath\b|folder"),
    ("username", r"\buser(.?name)?\b|\blogin\b|\baccount\b|\be-?mail\b"),
]]
# A form is a connection form when at least two fields are connection fields and one of them is a core
# technical field: username + password is a login, and organisation + email + password a sign-up.
CORE = {"api_key", "client_id", "port", "url", "host", "database", "repository"}
_BUTTON = re.compile(r"(?i)\b(test|connect|verify|check|validate|save|add|create|submit|next|apply)\b")
_TEST_BUTTON = re.compile(r"(?i)\b(test|connect|verify|check|validate)\b")


class ConnField(BaseModel):
    element_id: str
    label: str
    kind: str  # "other": a field of the form that is not connection detail (e.g. "Connection name")
    secret: bool = False
    required: bool = False


class ConnectionForm(BaseModel):
    key: str  # stable per run: screen + field labels
    screen_id: str
    screen_name: str
    title: str
    fields: list[ConnField]
    buttons: list[str] = Field(default_factory=list)  # element ids: test / save / submit
    credential_id: str | None = None
    mapping: dict[str, str] = Field(default_factory=dict)  # element id -> credential field name
    linked_by: str | None = None  # "auto" (names matched a saved credential) | "user"
    case_ids: list[str] = Field(default_factory=list)


def field_kind(label: str, input_type: str | None = None) -> str | None:
    if (input_type or "").lower() == "password":
        return "password"
    if re.search(r"(?i)e-?mail", label or ""):
        return "username"  # "Email address" is an account, not a server address
    for kind, rx in KINDS:
        if rx.search(label or ""):
            return kind
    if (input_type or "").lower() == "url":
        return "url"
    return None


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def detect(screens: list[Screen]) -> list[ConnectionForm]:
    """Every distinct form that asks for connection details, on the first screen it appears on."""
    found: list[ConnectionForm] = []
    seen: set[tuple] = set()
    for screen in screens:
        if screen.error:
            continue
        for action, group in _forms(screen).items():
            inputs = [e for e in group if e.kind in ("input", "textarea", "select") and not e.disabled
                      and e.input_type not in ("checkbox", "radio", "hidden", "search")]
            fields = [ConnField(element_id=e.id, label=e.label, kind=k, required=e.required,
                                secret=e.sensitive or k in ("password", "api_key"))
                      for e in inputs if e.label for k in [field_kind(e.label, e.input_type) or "other"]]
            kinded = [f for f in fields if f.kind != "other"]
            # (a GET form is not excluded: a form without a method attribute is GET, and single-page apps
            # submit such forms with JavaScript; a search form has no core connection field anyway)
            if len(kinded) < 2 or not any(f.kind in CORE for f in kinded):
                continue
            ident = (action, tuple(sorted(_norm(f.label) for f in kinded)))
            if ident in seen:
                continue  # the same form again (on the page and in the dialog opened from it, ...)
            seen.add(ident)
            buttons = [e.id for e in screen.elements
                       if e.kind == "button" and not e.global_nav and not e.destructive and _BUTTON.search(e.label or "")
                       and (e.form_action == action or not action)]
            buttons.sort(key=lambda i: not _TEST_BUTTON.search(next(e.label for e in screen.elements if e.id == i)))
            title = screen.trigger_label if screen.kind == "state" and screen.trigger_label else \
                (_main_heading(screen) or screen.name or screen_name(screen))
            key = hashlib.sha1(f"{screen.path}|{ident}".encode()).hexdigest()[:10]
            found.append(ConnectionForm(key=key, screen_id=screen.id, screen_name=screen.name or screen_name(screen),
                                        title=title[:80], fields=fields, buttons=buttons))
    return found


# ---- matching saved credentials -------------------------------------------------------------
def match(form: ConnectionForm, credential: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    """Map form fields to the credential's fields by name, then by kind. Returns (mapping, missing labels)."""
    names = [f["name"] for f in credential["fields"]]
    by_norm = {_norm(n): n for n in names}
    by_kind: dict[str, list[str]] = {}
    for n in names:
        by_kind.setdefault(field_kind(n) or "", []).append(n)
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for f in form.fields:  # exact names first, so "User" does not take "Username"'s place
        n = by_norm.get(_norm(f.label))
        if n and n not in used:
            mapping[f.element_id] = n
            used.add(n)
    for f in form.fields:
        if f.element_id in mapping or f.kind == "other":
            continue
        n = next((c for c in by_kind.get(f.kind, []) if c not in used), None)
        if n:
            mapping[f.element_id] = n
            used.add(n)
    # other fields ("Connection name") are filled with a sample value when the credential has none
    missing = [f.label for f in form.fields if f.element_id not in mapping and f.kind != "other"]
    return mapping, missing


def auto_link(forms: list[ConnectionForm], credentials: list[dict[str, Any]]) -> None:
    """Link each unlinked form to the one saved credential that covers all its fields (not to a login).
    Two credentials that both fit are ambiguous: a person chooses."""
    for form in forms:
        if form.credential_id:
            continue
        fits = []
        for cred in credentials:
            if cred.get("login_url") or not cred.get("readable", True):
                continue
            mapping, missing = match(form, cred)
            if not missing:
                fits.append((cred, mapping))
        if len(fits) == 1:
            form.credential_id, form.mapping, form.linked_by = fits[0][0]["id"], fits[0][1], "auto"


def suggestions(form: ConnectionForm, credentials: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for cred in credentials:
        if cred.get("login_url"):
            continue
        mapping, missing = match(form, cred)
        if mapping:
            out.append({"credential_id": cred["id"], "name": cred["name"], "matched": len(mapping),
                        "missing": missing})
    return sorted(out, key=lambda s: (len(s["missing"]), s["name"].lower()))


def guess_purpose(form: ConnectionForm) -> str:
    kinds = {f.kind for f in form.fields}
    if "repository" in kinds:
        return "Repository"
    if kinds & {"database"} or ("host" in kinds and "port" in kinds):
        return "Database"
    if kinds & {"api_key", "client_id", "tenant"}:
        return "API"
    if "bucket" in kinds:
        return "Storage"
    return "Connection"


def env_name(credential_id: str, field: str) -> str:
    """The environment variable that carries one credential field into the generated test process."""
    slug = re.sub(r"[^A-Z0-9]+", "_", field.upper()).strip("_")[:22] or "FIELD"
    return f"AUTOTEST_CRED_{credential_id[:8].upper()}_{slug}"


def environment(forms: list[ConnectionForm], values_of) -> dict[str, str]:
    """Values of the credentials linked to this run, for the test process only."""
    env: dict[str, str] = {}
    for cid in {f.credential_id for f in forms if f.credential_id}:
        try:
            values = values_of(cid)
        except ValueError:
            continue  # deleted or unreadable: its tests skip with "Credential ... not provided"
        for name, value in values.items():
            env[env_name(cid, name)] = value
    return env


# ---- cases ----------------------------------------------------------------------------------
def cases(form: ConnectionForm, screens: list[Screen], credential_name: str) -> list[TestCaseDraft]:
    """Grounded checks a saved credential makes possible without submitting the form."""
    if not form.credential_id:
        return []
    screen = next((s for s in screens if s.id == form.screen_id), None)
    if not screen:
        return []
    elements = {e.id: e for e in screen.elements}
    fill = [TestStep(action="goto", screen_id=screen.id)]
    for f in form.fields:
        el = elements.get(f.element_id)
        if not el or el.kind == "select":
            continue
        if f.element_id in form.mapping:
            fill.append(TestStep(action="fill", element_id=f.element_id,
                                 secret_env=env_name(form.credential_id, form.mapping[f.element_id])))
        elif not el.sensitive:
            fill.append(TestStep(action="fill", element_id=f.element_id, value=sample_value(el)))
    data = [f"{form.mapping[f.element_id]} from saved '{credential_name}' (env)" for f in form.fields
            if f.element_id in form.mapping]
    pre = [f"The saved credential '{credential_name}' holds details of a test system."]
    func = f"Connection: {form.title}"
    out: list[TestCaseDraft] = []
    checked = [f for f in form.fields if f.element_id in form.mapping and _has_browser_check(elements[f.element_id])]
    if checked:
        out.append(TestCaseDraft(
            title=f"{form.title}: saved '{credential_name}' details pass the form's checks", category="positive",
            steps=fill + [TestStep(action="expect_valid", element_id=f.element_id) for f in checked],
            expected_result="Every field accepts the saved value: " + ", ".join(f.label for f in checked) + ".",
            functionality=func, preconditions=pre, test_data=data,
            evidence="Browser checks observed on " + ", ".join(
                f"'{f.label}' ({_check_text(elements[f.element_id])})" for f in checked) + "."))
    return out


def _has_browser_check(el) -> bool:
    return bool(el.pattern or el.min_length or el.max_length or el.min_value is not None or el.max_value is not None
                or (el.input_type or "") in ("number", "email", "url"))


def _check_text(el) -> str:
    parts = [f"type={el.input_type}"] if el.input_type in ("number", "email", "url") else []
    parts += [f"pattern={el.pattern}"] if el.pattern else []
    parts += [f"min={el.min_value:g}"] if el.min_value is not None else []
    parts += [f"max={el.max_value:g}"] if el.max_value is not None else []
    parts += [f"maxlength={el.max_length}"] if el.max_length else []
    return ", ".join(parts) or "checked"
