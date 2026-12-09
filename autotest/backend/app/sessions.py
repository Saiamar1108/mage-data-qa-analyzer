"""Manually authenticated browser sessions.

The user signs in (including OTP/MFA/SSO) in a *visible* Chromium window opened on the machine
running the backend. When they confirm in the dashboard, the browser's storage state (cookies +
localStorage) is captured, encrypted with Fernet and written to disk with 0600 permissions.

Or AutoTest signs in itself with a saved login credential (``credentials.py``): headless, no MFA. Such a
session is signed in again at the start of every exploration and execution, so it does not expire mid-way.

Session contents never leave this module except as a decrypted dict handed directly to Playwright
(exploration) or a short-lived 0600 temp file outside the served data directory (execution).
They are never sent to Gemini, logged, or returned by the API.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from cryptography.fernet import Fernet, InvalidToken

from .migrations import migrate
from .safety import is_payment_url, validate_target

log = logging.getLogger(__name__)

LOGIN_TIMEOUT_S = 15 * 60


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SessionError(ValueError):
    pass


class SessionVault:
    """Encrypt/decrypt storage states. Key: AUTOTEST_SESSION_KEY or a 0600 key file."""

    def __init__(self, directory: Path) -> None:
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        key = os.getenv("AUTOTEST_SESSION_KEY", "").strip().encode()
        if not key:
            key_file = self.dir / ".key"
            if not key_file.exists():
                fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(Fernet.generate_key())
            key = key_file.read_bytes().strip()
        self._fernet = Fernet(key)

    def _path(self, session_id: str) -> Path:
        if not session_id.replace("-", "").isalnum():
            raise SessionError("Invalid session id")
        return self.dir / f"{session_id}.enc"

    def save(self, session_id: str, state: dict[str, Any]) -> None:
        token = self._fernet.encrypt(json.dumps(state).encode())
        path = self._path(session_id)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(token)

    def load(self, session_id: str) -> dict[str, Any]:
        path = self._path(session_id)
        if not path.exists():
            raise SessionError("Session file not found")
        try:
            return json.loads(self._fernet.decrypt(path.read_bytes()))
        except InvalidToken as exc:
            raise SessionError("Session cannot be decrypted (key changed?)") from exc

    def delete(self, session_id: str) -> None:
        self._path(session_id).unlink(missing_ok=True)

    @contextmanager
    def temp_file(self, session_id: str, directory: Path) -> Iterator[Path]:
        """Decrypted copy for a child process; 0600 and always removed afterwards."""
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        path = directory / f"state-{uuid.uuid4().hex}.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.load(session_id), f)
        try:
            yield path
        finally:
            path.unlink(missing_ok=True)


class SessionManager:
    def __init__(self, db_path: Path, vault: SessionVault, headless: bool = False, credentials=None,
                 context_options: dict | None = None) -> None:
        self.db_path = db_path
        self.vault = vault
        self.credentials = credentials  # credentials.CredentialStore, for automatic sign-in
        self.context_options = context_options or {}
        self.headless = headless  # tests only; real logins are always headed
        self._events: dict[str, tuple[threading.Event, threading.Event]] = {}
        self._lock = threading.Lock()
        migrate(db_path)  # auth_sessions is part of the versioned schema

    def recover_interrupted(self) -> int:
        """Call once at server startup: logins left open by a previous server process are dead."""
        with self._lock, self._conn() as db:
            cur = db.execute("UPDATE auth_sessions SET status='cancelled', error='Server restarted during login' "
                             "WHERE status IN ('starting', 'waiting_for_user')")
            return cur.rowcount

    def _conn(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        db.row_factory = sqlite3.Row
        return db

    def _update(self, session_id: str, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._lock, self._conn() as db:
            db.execute(f"UPDATE auth_sessions SET {cols} WHERE id=?", (*fields.values(), session_id))

    def list(self) -> list[dict[str, Any]]:
        with self._conn() as db:
            return [dict(r) for r in db.execute("SELECT * FROM auth_sessions ORDER BY created_at DESC")]

    def get(self, session_id: str) -> dict[str, Any] | None:
        with self._conn() as db:
            row = db.execute("SELECT * FROM auth_sessions WHERE id=?", (session_id,)).fetchone()
        return dict(row) if row else None

    def usable(self, session_id: str, origin: str) -> dict[str, Any]:
        meta = self.get(session_id)
        if not meta or meta["status"] != "saved":
            raise SessionError("Session is not saved or does not exist.")
        if meta["origin"] != origin:
            raise SessionError(f"Session belongs to {meta['origin']}, not {origin}.")
        return meta

    def import_state(self, name: str, login_url: str, state: dict[str, Any]) -> dict[str, Any]:
        """Register a storage state captured by a script (benchmarks/CI on fixture sites only)."""
        target = validate_target(login_url, authorized=False)
        session_id = uuid.uuid4().hex[:12]
        self.vault.save(session_id, state)
        with self._lock, self._conn() as db:
            db.execute("INSERT INTO auth_sessions (id, name, origin, login_url, status, created_at, saved_at,"
                       " cookie_count, origin_count) VALUES (?, ?, ?, ?, 'saved', ?, ?, ?, ?)",
                       (session_id, name, target.origin, target.url, _now(), _now(),
                        len(state.get("cookies", [])), len(state.get("origins", []))))
        return self.get(session_id)

    # ---- automatic sign-in with a saved credential ----------------------------
    def start_auto(self, credential_id: str, name: str | None = None) -> dict[str, Any]:
        cred = self.credentials.get(credential_id) if self.credentials else None
        if not cred or not cred["login_url"]:
            raise SessionError("Credential not found, or it is not a login.")
        session_id = uuid.uuid4().hex[:12]
        with self._lock, self._conn() as db:
            db.execute("INSERT INTO auth_sessions (id, name, origin, login_url, status, created_at, credential_id)"
                       " VALUES (?, ?, ?, ?, 'starting', ?, ?)",
                       (session_id, (name or cred["name"]).strip()[:60], cred["origin"], cred["login_url"], _now(),
                        credential_id))
        threading.Thread(target=self._auto_worker, args=(session_id, credential_id), daemon=True,
                         name=f"signin-{session_id}").start()
        return self.get(session_id)

    def _sign_in(self, session_id: str, credential_id: str) -> None:
        from .credentials import CredentialError

        try:
            state = self.credentials.sign_in(credential_id, self.context_options)
        except (CredentialError, ValueError) as exc:
            raise SessionError(f"Automatic sign-in failed: {exc}") from None
        self.vault.save(session_id, state)
        self._update(session_id, status="saved", saved_at=_now(), error=None,
                     cookie_count=len(state.get("cookies", [])), origin_count=len(state.get("origins", [])))

    def _auto_worker(self, session_id: str, credential_id: str) -> None:
        try:
            self._sign_in(session_id, credential_id)
        except SessionError as exc:
            self._update(session_id, status="failed", error=str(exc)[:300])
        except Exception as exc:  # noqa: BLE001 - never include values in errors
            log.warning("Automatic sign-in %s failed: %s", session_id, type(exc).__name__)
            self._update(session_id, status="failed", error=f"Automatic sign-in failed: {type(exc).__name__}")

    def refresh(self, session_id: str) -> bool:
        """Sign in again with the session's credential before a run uses it. False when the session has no
        credential (a manual login) or the credential was deleted: the saved cookies are used as they are.
        Raises SessionError when signing in fails, so the run stops with the reason instead of exploring
        signed out."""
        meta = self.get(session_id)
        if not meta or not meta.get("credential_id") or not self.credentials:
            return False
        if not self.credentials.get(meta["credential_id"]):
            return False
        try:
            self._sign_in(session_id, meta["credential_id"])
        except SessionError as exc:
            self._update(session_id, error=str(exc)[:300])
            raise
        return True

    # ---- manual login --------------------------------------------------------
    def start(self, name: str, login_url: str, authorized: bool) -> dict[str, Any]:
        target = validate_target(login_url, authorized)
        session_id = uuid.uuid4().hex[:12]
        with self._lock, self._conn() as db:
            db.execute("INSERT INTO auth_sessions (id, name, origin, login_url, status, created_at)"
                       " VALUES (?, ?, ?, ?, 'starting', ?)",
                       (session_id, name.strip()[:60] or target.host, target.origin, target.url, _now()))
        done, cancel = threading.Event(), threading.Event()
        self._events[session_id] = (done, cancel)
        threading.Thread(target=self._worker, args=(session_id, target.url, done, cancel),
                         daemon=True, name=f"login-{session_id}").start()
        return self.get(session_id)

    def finish(self, session_id: str) -> None:
        self._signal(session_id, 0)

    def cancel(self, session_id: str) -> None:
        self._signal(session_id, 1)

    def _signal(self, session_id: str, which: int) -> None:
        events = self._events.get(session_id)
        if not events:
            raise SessionError("No login browser is open for this session.")
        events[which].set()

    def delete(self, session_id: str) -> None:
        if session_id in self._events:
            self._events[session_id][1].set()
        self.vault.delete(session_id)
        with self._lock, self._conn() as db:
            db.execute("DELETE FROM auth_sessions WHERE id=?", (session_id,))

    def _worker(self, session_id: str, url: str, done: threading.Event, cancel: threading.Event) -> None:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright

        try:
            with sync_playwright() as pw:
                from . import tlspin

                browser = pw.chromium.launch(headless=self.headless, args=tlspin.launch_args(url))
                context = browser.new_context(viewport={"width": 1200, "height": 850})
                # The human drives this window (SSO, OTP ...); only payment providers are blocked.
                context.route("**/*", lambda r: r.abort() if is_payment_url(r.request.url) else r.continue_())
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded")
                self._update(session_id, status="waiting_for_user")
                deadline = time.monotonic() + LOGIN_TIMEOUT_S
                while not done.is_set():
                    if cancel.is_set() or time.monotonic() > deadline:
                        self._update(session_id, status="cancelled",
                                     error="Cancelled" if cancel.is_set() else "Timed out waiting for login")
                        browser.close()
                        return
                    if not browser.is_connected() or not context.pages:
                        self._update(session_id, status="cancelled", error="Login window was closed")
                        return
                    try:  # waiting through Playwright also lets it process browser events
                        context.pages[0].wait_for_timeout(500)
                    except PlaywrightError:
                        continue  # a tab was closed; re-check on the next loop
                from . import browserstate

                state = browserstate.capture(context)  # cookies, local storage and each tab's session storage
                self.vault.save(session_id, state)
                self._update(session_id, status="saved", saved_at=_now(), error=None,
                             cookie_count=len(state.get("cookies", [])),
                             origin_count=len(state.get("origins", [])))
                browser.close()
        except Exception as exc:  # never include state contents in errors
            log.warning("Login session %s failed: %s", session_id, type(exc).__name__)
            self._update(session_id, status="failed", error=f"{type(exc).__name__}: {str(exc).splitlines()[0][:150]}")
        finally:
            self._events.pop(session_id, None)
