"""Session storage in saved login sessions.

Playwright's saved state holds cookies and local storage, not ``sessionStorage``: that lives in one browser tab and
is gone in every new tab. Many single-page apps keep part of their sign-in there (the Mage Data app's login guard
checks ``sessionStorage.roles`` before it asks the server), so a saved session opened in a new context looked signed
out. AutoTest therefore also saves each origin's session storage with the login (under ``KEY``, encrypted in the
session vault like the cookies) and puts it back in every page it opens, before the page's own scripts run.

Values are restored only where the tab has none yet, so changes the app makes during a test survive a reload.
"""

from __future__ import annotations

import json
from typing import Any

KEY = "autotest_session_storage"  # Playwright ignores keys it does not know in a storage state

_READ_JS = "() => Object.fromEntries(Object.keys(sessionStorage).map(k => [k, sessionStorage.getItem(k)]))"

# Runs before any page script, in every frame; only for the origin the values were saved for.
_RESTORE_JS = """(saved => {
  try {
    const items = saved[location.origin];
    if (!items) return;
    for (const [k, v] of Object.entries(items)) {
      if (sessionStorage.getItem(k) === null) sessionStorage.setItem(k, v);
    }
  } catch (e) { /* storage disabled: nothing to restore */ }
})(%s);"""


def capture(context) -> dict[str, Any]:
    """The context's storage state plus every open page's session storage, by origin."""
    state = context.storage_state()
    saved: dict[str, dict[str, str]] = {}
    for page in context.pages:
        try:
            origin = page.evaluate("() => location.origin")
            items = page.evaluate(_READ_JS)
        except Exception:  # noqa: BLE001 - a closed or crashed tab has nothing to add
            continue
        if origin and origin != "null" and items:
            saved.setdefault(origin, {}).update(items)
    if saved:
        state[KEY] = saved
    return state


def restore_script(state: dict[str, Any] | None) -> str | None:
    saved = (state or {}).get(KEY)
    return _RESTORE_JS % json.dumps(saved) if saved else None


def apply(context, state: dict[str, Any] | str | None) -> None:
    """Put the saved session storage back in every page of `context` (a state dict or a state file path)."""
    if isinstance(state, str):
        try:
            with open(state, encoding="utf-8") as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            return
    script = restore_script(state)
    if script:
        context.add_init_script(script)


def summary(state: dict[str, Any] | None) -> int:
    """How many session storage entries a saved state carries (for the sessions list; never the values)."""
    return sum(len(v) for v in ((state or {}).get(KEY) or {}).values())
