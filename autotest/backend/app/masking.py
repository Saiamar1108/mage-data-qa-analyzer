"""Keep secrets out of screenshots, saved page HTML and logs (standard library + Playwright page objects only).

This file is copied verbatim into every generated suite as ``autotest_masking.py``, so it imports nothing
from AutoTest and does not use ``__future__`` (the suite's import allowlist refuses it).

What is masked
* Screenshots: every password field; every field whose name, id, label, placeholder or autocomplete looks
  sensitive (password, token, secret, API key, ...); every field holding a value the test typed with
  ``secret()``; and the smallest element whose text shows such a value. Masked areas are painted over by
  Playwright before the image is written.
* Saved page HTML (failed tests): the same fields lose their ``value`` attribute and the same elements lose
  their text; then every typed secret value is replaced, also in its URL-encoded and JSON-escaped forms.
* Logs (console text, failed request URLs, error messages): typed secret values are replaced the same way.

Not masked (stated, not hidden): secrets the application shows in places other than form fields or plain
text (canvas, images, inside closed shadow roots); values shorter than 3 characters (they would match
ordinary text everywhere); encodings other than the three above (for example base64 inside a header).
Playwright traces are not scrubbed at all: a test that typed a secret keeps no trace (see the conftest).
"""

import json
import re
from urllib.parse import quote, quote_plus

# Field names that always hold a secret. Must cover app.safety.SENSITIVE_INPUT_PATTERN and the names
# app.credentials.secret_name() forces secret (tests/test_m22_server.py checks both).
SENSITIVE_FIELD = (r"password|passwd|passcode|otp|one.?time|pin\b|cvv|cvc|card.?number|ssn|secret|token|"
                   r"api.?key|key\b|credential|passphrase|private|auth")
SENSITIVE_FIELD_RE = re.compile(SENSITIVE_FIELD, re.I)
MASK_ATTR = "data-autotest-mask"
MIN_SECRET = 3
REDACTED = "[REDACTED]"

# Marks what must be hidden. Returns how many elements were marked.
MARK_JS = r"""([pattern, attr, values]) => {
  const sensitive = new RegExp(pattern, 'i');
  const shown = (v) => v && values.some((s) => v.includes(s));
  let marked = 0;
  const mark = (el) => { if (!el.hasAttribute(attr)) { el.setAttribute(attr, ''); marked++; } };
  for (const el of document.querySelectorAll('input, textarea, select, [contenteditable=""], [contenteditable="true"]')) {
    const type = (el.getAttribute('type') || '').toLowerCase();
    const labels = el.labels ? Array.from(el.labels).map((l) => l.textContent || '').join(' ') : '';
    const names = [el.name, el.id, el.getAttribute('aria-label'), el.getAttribute('placeholder'),
                   el.getAttribute('autocomplete'), labels].filter(Boolean).join(' ');
    if (type === 'password' || sensitive.test(names) || shown(el.value) || shown(el.textContent)) mark(el);
  }
  if (values.length) {
    const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if (shown(n.textContent) && n.parentElement) mark(n.parentElement);
    }
  }
  return marked;
}"""

# The page HTML with marked fields emptied and marked text replaced, without changing the live page.
MASKED_HTML_JS = r"""(attr) => {
  const copy = document.documentElement.cloneNode(true);
  for (const el of copy.querySelectorAll('[' + attr + ']')) {
    if (el.matches('input, textarea, select')) { el.removeAttribute('value'); el.textContent = ''; }
    else el.textContent = '[MASKED]';
    el.removeAttribute(attr);
  }
  return '<!doctype html>\n' + copy.outerHTML;
}"""


def usable(values) -> list[str]:
    """Secret values worth matching, longest first (so a value containing another is replaced whole)."""
    return sorted({v for v in values if isinstance(v, str) and len(v) >= MIN_SECRET}, key=len, reverse=True)


def variants(value: str) -> list[str]:
    """The forms a typed value takes in URLs, form bodies and JSON."""
    forms = {value, quote(value, safe=""), quote_plus(value), json.dumps(value)[1:-1]}
    return sorted(forms, key=len, reverse=True)


def scrub(text, values):
    """Replace every secret value (and its encoded forms) in text."""
    if not text:
        return text
    for value in usable(values):
        for form in variants(value):
            text = text.replace(form, REDACTED)
    return text


def mark(page, values=()) -> list:
    """Mark sensitive elements in every frame; returns the locators to pass as ``mask=`` to screenshot()."""
    secrets = usable(values)
    found = []
    for frame in page.frames:
        try:
            if frame.evaluate(MARK_JS, [SENSITIVE_FIELD, MASK_ATTR, secrets]):
                found.append(frame.locator(f"[{MASK_ATTR}]"))
        except Exception:  # a frame that navigated away or is cross-origin and gone: nothing to mark there
            continue
    return found


UNMARK_JS = "(attr) => { for (const el of document.querySelectorAll('[' + attr + ']')) el.removeAttribute(attr); }"


def unmark(page) -> None:
    """Remove the marks again, so exploration goes on with the page exactly as the site left it."""
    for frame in page.frames:
        try:
            frame.evaluate(UNMARK_JS, MASK_ATTR)
        except Exception:
            continue


def screenshot(page, path=None, values=(), **kwargs):
    """page.screenshot with sensitive fields and shown secret values painted over (returns the PNG bytes)."""
    try:
        return page.screenshot(path=str(path) if path else None, mask=mark(page, values), **kwargs)
    finally:
        unmark(page)


def masked_html(page, values=()) -> str:
    """The page HTML for diagnosis, with sensitive fields emptied and secret values replaced."""
    mark(page, values)
    try:
        html = page.evaluate(MASKED_HTML_JS, MASK_ATTR)
    except Exception:
        html = page.content()
    finally:
        unmark(page)
    return scrub(html, values)
