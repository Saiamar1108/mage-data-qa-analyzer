"""Waiting until a page is quiet: no API request in flight and no DOM change, both for a while at the same time.
Shared by exploration and the test-environment lifecycle discovery."""

from __future__ import annotations

import time

from playwright.sync_api import Error as PlaywrightError

# ---- waiting until a page is quiet ---------------------------------------------------------------------
# One observer per document records when the page last changed: elements added or removed (text-only updates such
# as clocks are ignored), or with `text` also any text change. Starting a wait resets the time, so the page must stay
# unchanged for the whole window measured from the start of the wait, as the old one-shot observer required.
_QUIET_START_JS = """(text) => {
  let q = window.__autotestQuiet;
  if (!q) {
    q = window.__autotestQuiet = {at: performance.now(), text: false};
    const el = n => n.nodeType === 1;
    new MutationObserver(muts => {
      if (q.text || muts.some(m => [...m.addedNodes].some(el) || [...m.removedNodes].some(el))) q.at = performance.now();
    }).observe(document.documentElement, {subtree: true, childList: true, characterData: true});
  }
  q.text = !!text; q.at = performance.now(); return true; }"""
_QUIET_AGE_JS = "() => window.__autotestQuiet ? performance.now() - window.__autotestQuiet.at : null"


class NetTracker:
    """Requests of one page or context that have started and not finished. `kinds` limits it to resource types
    (None: every request, like Playwright's networkidle)."""

    def __init__(self, kinds: tuple[str, ...] | None = None) -> None:
        self.kinds, self.inflight, self.last = kinds, set(), time.monotonic()

    def attach(self, target) -> "NetTracker":
        target.on("request", self.start)
        target.on("requestfinished", self.end)
        target.on("requestfailed", self.end)
        return self

    def start(self, req) -> None:
        if self.kinds is None or req.resource_type in self.kinds:
            self.inflight.add(req)
            self.last = time.monotonic()

    def end(self, req) -> None:
        if req in self.inflight:
            self.inflight.discard(req)
            self.last = time.monotonic()

    def reset(self) -> None:
        """Quiet is measured from now, not from an earlier page."""
        self.inflight.clear()
        self.last = time.monotonic()

    def idle_s(self) -> float:
        return 0.0 if self.inflight else time.monotonic() - self.last


def wait_quiet(page, net: NetTracker | None, net_ms: int, dom_ms: int, net_max_ms: int, dom_max_ms: int,
               text: bool = False) -> None:
    """Return once the network has been idle for `net_ms` AND the page has not changed for `dom_ms`, both at the
    same moment. Both windows run at once instead of one after the other, so a quiet page is recognised after the
    longer window rather than after their sum. Neither condition is latched: a response that renders something
    after the page looked quiet restarts the wait. Each gives up after its own limit, as before."""
    wait_quiet_many([(page, net)], net_ms, dom_ms, net_max_ms, dom_max_ms, text)


def wait_quiet_many(items: list, net_ms: int, dom_ms: int, net_max_ms: int, dom_max_ms: int,
                    text: bool = False) -> None:
    """`wait_quiet` for several (page, NetTracker or None) pairs at once: their windows run at the same time and
    each page must meet both conditions on its own."""
    started = time.monotonic()
    for page, _net in items:
        try:
            page.evaluate(_QUIET_START_JS, text)
        except PlaywrightError:
            pass
    waiting = list(items)
    while waiting:
        elapsed_ms = (time.monotonic() - started) * 1000
        still = []
        for page, net in waiting:
            net_ok = net is None or net.idle_s() * 1000 >= net_ms or elapsed_ms >= net_max_ms
            try:
                age = page.evaluate(_QUIET_AGE_JS)
            except PlaywrightError:
                if page.is_closed():
                    continue
                age = None
            if age is None:  # a new document since the wait started: watch it from now
                try:
                    page.evaluate(_QUIET_START_JS, text)
                except PlaywrightError:
                    pass
            dom_ok = (age is not None and age >= dom_ms) or elapsed_ms >= dom_max_ms
            if not (net_ok and dom_ok):
                still.append((page, net))
        waiting = still
        if waiting:
            waiting[0][0].wait_for_timeout(50)


_LOADING_GONE_JS = """() => {
  const shown = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0
                       && getComputedStyle(e).visibility !== 'hidden'; };
  if ([...document.querySelectorAll(
        '[aria-busy=true], [class*=skeleton], [class*=shimmer], [class*=placeholder], [class*=spinner], [class*=loading]')]
      .some(shown)) return false;
  // an overlay that only says "Loading..." and has no class to recognise it by
  const walk = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    const t = (n.nodeValue || '').trim();
    if (t.length < 20 && /^(loading|please wait)[.…]*$/i.test(t) && n.parentElement && shown(n.parentElement)
        && (!n.parentElement.checkVisibility || n.parentElement.checkVisibility({opacityProperty: true, visibilityProperty: true})))
      return false;
  }
  return true;
}"""

_SETTLE_JS = """(o) => new Promise(resolve => {
  let timer = null, done = false;
  const finish = () => { if (!done) { done = true; observer.disconnect(); resolve(true); } };
  const observer = new MutationObserver(muts => {
    // elements added or removed (a grid, results); text-only updates such as clocks and live counters are ignored
    const el = n => n.nodeType === 1;
    if (muts.some(m => [...m.addedNodes].some(el) || [...m.removedNodes].some(el))) {
      clearTimeout(timer); timer = setTimeout(finish, o.quiet);
    }
  });
  observer.observe(document.documentElement, {subtree: true, childList: true});
  timer = setTimeout(finish, o.quiet);
  setTimeout(finish, o.max);
})"""


# Visible texts of the page, open shadow roots included (Playwright's text locators pierce them too, so a test can
# check them). Iframes are left out: a page-level text check would not see them.
_TEXTS_JS = """() => {
  const out = [], seen = new Set(), roots = [document.body];
  for (let i = 0; i < roots.length && out.length < 1500; i++) {
    const walker = document.createTreeWalker(roots[i], NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    while (walker.nextNode() && out.length < 1500) {
      const node = walker.currentNode;
      if (node.nodeType === 1) { if (node.shadowRoot) roots.push(node.shadowRoot); continue; }
      const t = node.textContent.replace(/\\s+/g, ' ').trim();
      if (t.length < 2 || t.length > 80 || seen.has(t)) continue;
      const el = node.parentElement;
      if (!el || !el.getClientRects().length || ['SCRIPT', 'STYLE', 'OPTION', 'NOSCRIPT'].includes(el.tagName)) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === 'hidden' || cs.display === 'none' || Number(cs.opacity) === 0) continue;
      seen.add(t);
      out.push(t);
    }
  }
  return out;
}"""
