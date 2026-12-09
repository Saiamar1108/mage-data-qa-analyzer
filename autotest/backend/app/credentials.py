"""Saved credentials, and signing in with them.

A credential is a named set of fields. It can be a login (username + password for one site), or any
connection the application under test asks for: a database, a repository, an SMTP server, an API, a
single sign-on tenant... The fields are whatever that form needs ("Host", "Port", "API key", ...).

* Values are encrypted with the vault's Fernet key into a 0600 file; SQLite keeps only the name, purpose
  and field names.
* A field whose name looks sensitive (password, key, token, secret ...) is always secret. Secret values
  are never returned by the API, sent to Gemini, logged, or written into generated scripts. Non-secret
  values (a username, a host, a port) are shown so people can see which account or server it points at.
* ``sign_in`` types a login credential into the login page in a headless browser and returns the storage
  state. It types only on the credential's own origin (never on a page that moved to another host),
  and stops at one-time codes: AutoTest does not get past MFA by itself.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .migrations import migrate
from .safety import SENSITIVE_INPUT_PATTERN, is_payment_url, redact, validate_target

FIELD_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9 _.\-]{0,39}$")
MAX_FIELDS = 20
MAX_VALUE = 4000
_ALSO_SECRET = re.compile(r"(?i)(key\b|credential|passphrase|private|auth)")
SIGN_IN_TIMEOUT_S = 15


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CredentialError(ValueError):
    pass


def secret_name(name: str) -> bool:
    """Field names that always hold a secret, whatever the caller says."""
    return bool(SENSITIVE_INPUT_PATTERN.search(name) or _ALSO_SECRET.search(name))


def _vault_id(credential_id: str) -> str:
    return f"cred-{credential_id}"


class CredentialStore:
    def __init__(self, db_path: Path, vault) -> None:
        self.db_path = db_path
        self.vault = vault  # sessions.SessionVault: same key, same 0600 files
        migrate(db_path)

    def _conn(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        db.row_factory = sqlite3.Row
        return db

    # ---- reading -------------------------------------------------------------
    def _row(self, credential_id: str) -> dict[str, Any] | None:
        with self._conn() as db:
            row = db.execute("SELECT * FROM credentials WHERE id=?", (credential_id,)).fetchone()
        return dict(row) if row else None

    def values(self, credential_id: str) -> dict[str, str]:
        """Decrypted values. Backend use only: never return these from the API."""
        return self.vault.load(_vault_id(credential_id))

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        try:
            values = self.values(row["id"])
        except ValueError:  # vault file missing or key changed
            values = None
        fields = []
        for f in json.loads(row["fields"]):
            entry = {"name": f["name"], "secret": f["secret"], "set": bool(values and values.get(f["name"]))}
            if not f["secret"] and values is not None:
                entry["value"] = values.get(f["name"], "")
            fields.append(entry)
        return {k: row[k] for k in ("id", "name", "purpose", "origin", "login_url", "created_at", "updated_at",
                                    "last_used_at")} | {"fields": fields, "readable": values is not None}

    def get(self, credential_id: str) -> dict[str, Any] | None:
        row = self._row(credential_id)
        return self._public(row) if row else None

    def list(self) -> list[dict[str, Any]]:
        with self._conn() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM credentials ORDER BY lower(name)")]
        return [self._public(r) for r in rows]

    # ---- writing -------------------------------------------------------------
    @staticmethod
    def _clean_fields(fields: list[dict[str, Any]], old: dict[str, str] | None) -> tuple[list[dict], dict[str, str]]:
        if not fields:
            raise CredentialError("Add at least one field.")
        if len(fields) > MAX_FIELDS:
            raise CredentialError(f"At most {MAX_FIELDS} fields.")
        meta, values, seen = [], {}, set()
        for f in fields:
            name = str(f.get("name") or "").strip()
            if not FIELD_NAME.match(name):
                raise CredentialError(f"Field name {name[:40]!r} must start with a letter and use letters, digits, "
                                      "spaces, '_', '.' or '-' (up to 40 characters).")
            if name.lower() in seen:
                raise CredentialError(f"Field {name!r} appears twice.")
            seen.add(name.lower())
            value = f.get("value")
            if value is None:  # keep the stored value (change a username without retyping the password)
                if old is None or name not in old:
                    raise CredentialError(f"Field {name!r} needs a value.")
                value = old[name]
            value = str(value)
            if len(value) > MAX_VALUE or "\x00" in value:
                raise CredentialError(f"Field {name!r} is too long or contains invalid characters.")
            meta.append({"name": name, "secret": bool(f.get("secret")) or secret_name(name)})
            values[name] = value
        return meta, values

    def create(self, name: str, purpose: str, fields: list[dict[str, Any]], login_url: str | None = None,
               authorized: bool = False) -> dict[str, Any]:
        name, purpose = name.strip()[:60], (purpose or "Login").strip()[:40] or "Login"
        if not name:
            raise CredentialError("Give the credential a name.")
        origin = url = None
        if login_url:
            target = validate_target(login_url, authorized)  # raises UnsafeTargetError
            origin, url = target.origin, target.url
        elif purpose.lower() == "login":
            raise CredentialError("A login needs the login page URL.")
        meta, values = self._clean_fields(fields, None)
        if purpose.lower() == "login":
            login_fields(meta)  # raises if there is no username/password pair
        credential_id = uuid.uuid4().hex[:12]
        try:
            with self._conn() as db:
                db.execute("INSERT INTO credentials (id, name, purpose, origin, login_url, fields, created_at,"
                           " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (credential_id, name, purpose, origin, url, json.dumps(meta), _now(), _now()))
        except sqlite3.IntegrityError:
            raise CredentialError(f"A credential named {name!r} already exists.") from None
        self.vault.save(_vault_id(credential_id), values)
        return self.get(credential_id)

    def update(self, credential_id: str, fields: list[dict[str, Any]], name: str | None = None) -> dict[str, Any]:
        row = self._row(credential_id)
        if not row:
            raise CredentialError("Credential not found.")
        try:
            old = self.values(credential_id)
        except ValueError:
            old = None  # unreadable: every field must be typed again
        meta, values = self._clean_fields(fields, old)
        if row["purpose"].lower() == "login":
            login_fields(meta)
        new_name = (name or row["name"]).strip()[:60] or row["name"]
        try:
            with self._conn() as db:
                db.execute("UPDATE credentials SET name=?, fields=?, updated_at=? WHERE id=?",
                           (new_name, json.dumps(meta), _now(), credential_id))
        except sqlite3.IntegrityError:
            raise CredentialError(f"A credential named {new_name!r} already exists.") from None
        self.vault.save(_vault_id(credential_id), values)
        return self.get(credential_id)

    def delete(self, credential_id: str) -> None:
        self.vault.delete(_vault_id(credential_id))
        with self._conn() as db:
            db.execute("DELETE FROM credentials WHERE id=?", (credential_id,))

    def touch(self, credential_id: str) -> None:
        with self._conn() as db:
            db.execute("UPDATE credentials SET last_used_at=? WHERE id=?", (_now(), credential_id))

    # ---- signing in ----------------------------------------------------------
    def sign_in(self, credential_id: str, context_options: dict | None = None,
                timeout_s: float | None = None) -> dict[str, Any]:
        row = self._row(credential_id)
        if not row or not row["login_url"]:
            raise CredentialError("This credential has no login page.")
        meta = json.loads(row["fields"])
        user_field, password_field = login_fields(meta)
        values = self.values(credential_id)
        state = sign_in(row["login_url"], row["origin"], values.get(user_field, ""), values[password_field],
                        context_options=context_options, timeout_s=timeout_s or SIGN_IN_TIMEOUT_S)
        self.touch(credential_id)
        return state


def login_fields(meta: list[dict[str, Any]]) -> tuple[str | None, str]:
    """(username field name or None, password field name) of a login credential."""
    secrets = [f["name"] for f in meta if f["secret"]]
    plain = [f["name"] for f in meta if not f["secret"]]
    password = next((n for n in secrets if re.search(r"(?i)pass", n)), secrets[0] if secrets else None)
    if not password:
        raise CredentialError("A login needs a secret field for the password (for example 'Password').")
    user = next((n for n in plain if re.search(r"(?i)user|login|e-?mail|account", n)), plain[0] if plain else None)
    return user, password


# ---- the browser part -----------------------------------------------------------------------
# Finds the login form in the page. Returns indexes into document.querySelectorAll('input') / buttons so
# Playwright can address the same elements.
_PROBE_JS = r"""() => {
  const vis = el => { if (el.disabled) return false; const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const label = el => ([...(el.labels || [])].map(l => l.textContent).join(' ') + ' ' + (el.getAttribute('aria-label') || '')
    + ' ' + (el.name || '') + ' ' + (el.id || '') + ' ' + (el.placeholder || '') + ' ' + (el.autocomplete || '')).toLowerCase();
  const OTP = /one-time-code|\botp\b|verification|authenticat|\b2fa\b|\bmfa\b|security code|passcode/;
  const SKIP = ['hidden', 'submit', 'button', 'checkbox', 'radio', 'file', 'image', 'reset', 'password', 'range', 'color'];
  const inputs = [...document.querySelectorAll('input')];
  const pwIdx = inputs.findIndex(el => el.type === 'password' && vis(el));
  const pw = pwIdx >= 0 ? inputs[pwIdx] : null;
  const form = pw ? pw.form : null;
  const texts = inputs.map((el, i) => [el, i]).filter(([el]) => !SKIP.includes(el.type) && vis(el)
    && (!form || el.form === form) && !OTP.test(label(el)));
  let user = null;
  if (pw) {
    const before = texts.filter(([el]) => el.compareDocumentPosition(pw) & Node.DOCUMENT_POSITION_FOLLOWING);
    user = before.length ? before[before.length - 1] : null;
  } else {
    user = texts.find(([el]) => el.type === 'email' || /user|e-?mail|login|account/.test(label(el)))
      || (texts.length === 1 ? texts[0] : null);
  }
  const anchor = pw || (user && user[0]);
  const buttons = [...document.querySelectorAll('button, input[type=submit], [role=button]')];
  const scope = anchor && anchor.form;
  let submit = buttons.findIndex(b => vis(b) && scope && b.form === scope
    && (b.type === 'submit' || (b.tagName === 'BUTTON' && !b.getAttribute('type'))));
  if (submit < 0) submit = buttons.findIndex(b => vis(b)
    && /^(log ?in|sign ?in|continue|next|submit)$/i.test((b.innerText || b.value || '').trim()));
  const otp = inputs.some(el => vis(el) && !['hidden', 'password'].includes(el.type) && OTP.test(label(el)));
  const alert = [...document.querySelectorAll('[role=alert], [aria-live], .error, .alert')]
    .filter(vis).map(e => e.innerText.trim()).filter(Boolean).join(' ').slice(0, 200);
  return {pw: pw ? pwIdx : null, user: user ? user[1] : null, submit: submit >= 0 ? submit : null, otp, alert};
}"""

_BUTTONS = "button, input[type=submit], [role=button]"


def _scrub(text: str, secrets: list[str]) -> str:
    for value in secrets:
        if value and len(value) >= 3:
            text = text.replace(value, "[REDACTED]")
    return redact(text)


def sign_in(login_url: str, origin: str, username: str, password: str, *, context_options: dict | None = None,
            timeout_s: float = SIGN_IN_TIMEOUT_S, launch: Callable | None = None) -> dict[str, Any]:
    """Sign in on ``login_url`` in a headless browser; returns Playwright's storage state.

    Raises CredentialError with a message that never contains the username or password."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    secrets = [password, username]

    def fail(message: str):
        raise CredentialError(_scrub(message, secrets))

    def same_origin(page) -> None:
        here = validate_target(page.url, authorized=True).origin if page.url.startswith("http") else ""
        if here != origin:
            fail(f"The login page moved to {here or page.url[:80]} (single sign-on?). AutoTest types passwords "
                 f"only on {origin}; sign in with a manual login session instead.")

    def settle(page) -> None:
        try:
            page.wait_for_load_state("networkidle", timeout=3000)
        except PlaywrightError:
            pass

    try:
        with sync_playwright() as pw:
            from . import tlspin

            pin = tlspin.launch_args(login_url)
            browser = (launch or pw.chromium.launch)(headless=True, **({"args": pin} if pin else {}))
            try:
                context = browser.new_context(**(context_options or {}))
                # Only payment providers are blocked: signing in is a POST and must go through.
                context.route("**/*", lambda r: r.abort() if is_payment_url(r.request.url) else r.continue_())
                page = context.new_page()
                started = time.monotonic()
                try:
                    page.goto(login_url, wait_until="domcontentloaded")
                except PlaywrightError as exc:
                    if "Timeout" not in str(exc):
                        raise
                    fail(f"The login page did not finish loading in {time.monotonic() - started:.0f} s (a slow or "
                         "interrupted connection to the site?). Nothing was typed. Try again when the site loads "
                         "normally in a browser.")
                settle(page)
                # single-page apps draw the form after their scripts have loaded: give it the sign-in time limit
                deadline = time.monotonic() + timeout_s
                while (found := page.evaluate(_PROBE_JS))["pw"] is None and found["user"] is None \
                        and time.monotonic() < deadline:
                    page.wait_for_timeout(500)
                if found["pw"] is None and found["user"] is None and \
                        page.evaluate("() => document.readyState") != "complete":
                    fail(f"The login page was still loading after {time.monotonic() - started:.0f} s (a slow "
                         "connection to the site?), so its form never appeared. Nothing was typed. Try again when the "
                         "site loads normally in a browser.")
                if found["pw"] is None and found["user"] is not None and username:
                    # two-step login: username first, the password field appears on the next step
                    same_origin(page)
                    page.locator("input").nth(found["user"]).fill(username)
                    _submit(page, found)
                    deadline = time.monotonic() + timeout_s
                    while (found := page.evaluate(_PROBE_JS))["pw"] is None and time.monotonic() < deadline:
                        if found["otp"]:
                            break
                        page.wait_for_timeout(250)
                if found["otp"] and found["pw"] is None:
                    fail("The login page asks for a one-time code (MFA). AutoTest does not get past MFA by itself; "
                         "use a manual login session instead.")
                if found["pw"] is None:
                    fail("No password field found on the login page. Check the login URL.")
                same_origin(page)
                if username and found["user"] is not None:
                    page.locator("input").nth(found["user"]).fill(username)
                page.locator("input").nth(found["pw"]).fill(password)
                _submit(page, found)
                _wait_signed_in(page, timeout_s, fail)
                settle(page)
                from . import browserstate

                return browserstate.capture(context)  # cookies, local storage and the tab's session storage
            finally:
                browser.close()
    except CredentialError:
        raise
    except Exception as exc:  # noqa: BLE001 - never let a value reach the message
        first = (str(exc).splitlines() or [""])[0][:150]
        raise CredentialError(_scrub(f"Sign-in failed: {type(exc).__name__}: {first}", secrets)) from None


def _submit(page, found: dict) -> None:
    if found["submit"] is not None:
        page.locator(_BUTTONS).nth(found["submit"]).click()
    else:
        target = found["pw"] if found["pw"] is not None else found["user"]
        page.locator("input").nth(target).press("Enter")


def _wait_signed_in(page, timeout_s: float, fail) -> None:
    """Signed in = the password field has gone (checked twice, 400 ms apart) and no one-time code is asked."""
    deadline = time.monotonic() + timeout_s
    gone_once = False
    alert = ""
    while time.monotonic() < deadline:
        try:
            found = page.evaluate(_PROBE_JS)
        except Exception:  # noqa: BLE001 - the page is navigating; look again
            page.wait_for_timeout(250)
            continue
        alert = found["alert"] or alert
        if found["otp"]:
            fail("The account needs a one-time code (MFA) after the password. AutoTest does not get past MFA by "
                 "itself; use a manual login session instead.")
        if found["pw"] is None:
            if gone_once:
                return
            gone_once = True
            page.wait_for_timeout(400)
            continue
        gone_once = False
        page.wait_for_timeout(250)
    fail("Still on the login page after signing in: the username or password may be wrong"
         + (f'. The page says: "{alert}"' if alert else "."))
