"""Element extraction: the interactive controls of a page (or of an open dialog) with a unique, stable locator
for each, plus the helpers that compare two extractions (value changes, reordering) and pick probe triggers.

A control without a unique locator is never guessed: it is either listed for a tester (row actions that write or
delete) or recorded in ``no_locator`` so the run can say it was not covered.
"""

from __future__ import annotations

import hashlib
import os
import re
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from . import dates, locators
from .models import Element, LocatorSpec
from .safety import (
    is_destructive_text, is_hard_blocked_url, is_sensitive_input, is_soft_write_text, is_state_changing_url,
)

MAX_ELEMENTS_PER_SCREEN = 40
# Texts that change by themselves: relative times, clock times, and calendar headings such as "March 2026"
_VOLATILE_TEXT = re.compile(r"(?i)\b(ago|just now|seconds?|minutes?|hours?)\b|\d{1,2}:\d{2}|"
                            r"\b(january|february|march|april|may|june|july|august|september|october|november|december|"
                            r"jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\.?\s+\d{4}\b")
_SIMPLE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_SAFE_ATTR = re.compile(r"^[\w .:/-]{1,60}$")
stable_attr = locators.stable_attr
# ARIA roles whose elements are found by that role rather than by the element kind
_OWN_ROLES = ("tab", "menuitem", "option", "combobox", "menuitemcheckbox", "menuitemradio")

# Returns interactive elements inside `root` (an open modal dialog if any, else the document).
_EXTRACT_JS = """
(opts) => {
  const modalOnly = opts.modalOnly, full = opts.full;
  // drag-to-reorder items: HTML5 draggable, ARIA, react-beautiful-dnd / hello-pangea, Angular CDK
  const DRAG_SEL = ', [draggable="true"], [aria-roledescription*="draggable" i], [aria-roledescription*="sortable" i]'
    + ', [data-rbd-draggable-id], [data-rfd-draggable-id], .cdk-drag';
  const dialogs = Array.from(document.querySelectorAll('dialog[open], [role="dialog"], [aria-modal="true"]'))
    .filter(d => d.getClientRects().length && getComputedStyle(d).visibility !== 'hidden');
  const root = modalOnly && dialogs.length ? dialogs[dialogs.length - 1] : document;
  const abs = (u) => { try { return new URL(u, location.href).href; } catch (e) { return null; } };
  const out = [];
  const sel = 'a[href], button, input, select, textarea, [role="button"], [role="tab"], [role="menuitem"]'
    + ', [role="radio"], [role="checkbox"], [role="switch"], [role="combobox"], [role="option"]'
    + ', [role="menuitemcheckbox"], [role="menuitemradio"]'
    + (full ? ', [role="slider"], a:not([href])' + DRAG_SEL : '');
  // Open shadow roots (web components) are searched too; Playwright's locators pierce them the same way.
  // Closed shadow roots cannot be seen from the page and are not reported.
  const collect = (r, acc) => {
    for (const el of r.querySelectorAll(sel)) acc.push(el);
    for (const host of r.querySelectorAll('*')) if (host.shadowRoot) collect(host.shadowRoot, acc);
    return acc;
  };
  const nodes = collect(root, []);
  const dragParents = new Map();
  const quoteOk = (t) => t && t.length <= 60 && !/["\\\\]/.test(t);
  // The table row / list item a control sits in, and the first cell that names it (not a bare serial number):
  // a control repeated in every row is found as "the select in the row whose cell says 'Auditor'".
  const rowOf = (el) => {
    const r = el.parentElement && el.parentElement.closest('tr, [role="row"], li');
    if (!r) return null;
    const cells = r.querySelectorAll(r.tagName === 'TR' ? ':scope > td, :scope > th' : '[role="cell"], [role="gridcell"], span, div');
    for (const c of cells) {
      if (c.contains(el)) continue;
      const t = ((c.innerText || '').trim().split('\\n')[0] || '').trim();
      if (quoteOk(t) && !/^\\d{1,4}\\.?$/.test(t)) return {tag: r.tagName === 'TR' ? 'tr' : (r.getAttribute('role') === 'row' ? '[role="row"]' : 'li'),
                                                      cell: r.tagName === 'TR' ? 'td' : '*', text: t};
    }
    return null;
  };
  const NOISE_CLASS = /^(ng-|active|selected|focus|hover|show|collapsed|disabled|open|is-|has-|cursor-|m[trblxy]?-|p[trblxy]?-|float-|d-|col|row|text-|font-|fa-(?:solid|regular|light|lg|sm|xs|fw|\\dx)|fas|far|fab|fal)/;
  const hintOf = (el) => {
    const cls = (el.getAttribute('class') || '').split(/\\s+/).filter(c => c && /^[A-Za-z][\\w-]*$/.test(c) && !NOISE_CLASS.test(c) && !/\\d{3,}/.test(c));
    const icon = cls.filter(c => /^(fa|bi|icon|glyphicon|mdi|ti)-/.test(c));
    return el.tagName.toLowerCase() + (icon.length ? icon : cls).slice(0, 2).map(c => '.' + c).join('');
  };
  const innerOf = (el, text) => {
    const tag = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'select' || tag === 'textarea') return tag;
    if (tag === 'input') return type ? `input[type="${type}"]` : 'input';
    if (text && quoteOk(text)) return `${tag}:text-is("${text}")`;
    return hintOf(el);
  };
  for (const el of nodes) {
    if (el.tagName === 'A' && !el.hasAttribute('href') && el.getAttribute('role') !== 'button'
        && getComputedStyle(el).cursor !== 'pointer') continue;  // an anchor with no href that is not clickable
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (el.tagName === 'INPUT' && type === 'hidden') continue;
    if (el.tagName !== 'INPUT' && el.getAttribute('role') && el.closest('select')) continue;
    const rects = el.getClientRects();
    // file inputs are often hidden behind a styled label or drop zone: still usable through set_input_files
    const fileInput = el.tagName === 'INPUT' && type === 'file';
    if (!fileInput && (!rects.length || getComputedStyle(el).visibility === 'hidden')) continue;
    const labels = el.labels ? Array.from(el.labels).map(l => l.innerText.trim()).filter(Boolean) : [];
    const rawHref = el.tagName === 'A' ? (el.getAttribute('href') || '') : '';
    const form = el.form || null;
    out.push({
      tag: el.tagName.toLowerCase(), type, roleAttr: el.getAttribute('role') || '',
      text: (el.innerText || (['submit','button','reset'].includes(type) ? el.value : '') || '').trim().replace(/\\s+/g, ' ').slice(0, 80),
      firstLine: ((el.innerText || '').trim().split('\\n')[0] || '').trim().slice(0, 80),
      ariaLabel: el.getAttribute('aria-label') || '', placeholder: el.getAttribute('placeholder') || '',
      id: el.id || '', name: el.getAttribute('name') || '', testId: el.getAttribute('data-testid') || '',
      dataTest: el.getAttribute('data-test') || el.getAttribute('data-cy') || el.getAttribute('data-qa') || '',
      dataAttr: el.hasAttribute('data-test') ? 'data-test' : (el.hasAttribute('data-cy') ? 'data-cy' : 'data-qa'),
      label: labels[0] || '', href: el.tagName === 'A' ? el.href : null,
      inPageHref: rawHref === '#' || rawHref.startsWith('javascript:'),
      isSubmit: (el.tagName === 'BUTTON' || el.tagName === 'INPUT') && el.type === 'submit' && !!form,
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      readonly: (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && el.readOnly === true,
      formAction: form ? abs(form.getAttribute('action') || location.href) : null,
      formMethod: form ? (form.getAttribute('method') || 'get').toLowerCase() : null,
      required: !!el.required, minLength: el.minLength > 0 ? el.minLength : null,
      maxLength: el.maxLength > 0 ? el.maxLength : null, pattern: el.getAttribute('pattern'),
      minValue: el.tagName === 'INPUT' && el.min !== '' && !isNaN(Number(el.min)) ? Number(el.min) : null,
      maxValue: el.tagName === 'INPUT' && el.max !== '' && !isNaN(Number(el.max)) ? Number(el.max) : null,
      options: el.tagName === 'SELECT' ? Array.from(el.options).map(o => o.text.trim()) : [],
      noHref: el.tagName === 'A' && !el.hasAttribute('href'),
      ariaChecked: el.getAttribute('aria-checked'), multiple: !!el.multiple, accept: el.getAttribute('accept') || '',
      inShadow: el.getRootNode() !== document,
      dragGroup: full && el.matches(DRAG_SEL.slice(2)) && !el.matches('a[href], button, input, select, textarea')
        ? (dragParents.has(el.parentElement) ? dragParents.get(el.parentElement)
           : (dragParents.set(el.parentElement, dragParents.size), dragParents.size - 1)) : null,
      row: rowOf(el), inner: innerOf(el, (el.innerText || '').trim()),
      value: (['INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName) && type !== 'password')
        ? (el.tagName === 'SELECT' ? (el.selectedOptions[0] ? el.selectedOptions[0].text.trim() : '') : el.value)
        : (el.getAttribute('role') === 'slider' ? (el.getAttribute('aria-valuenow') || '') : null),
    });
  }
  // Full coverage: elements that are clicked like buttons (pointer cursor) but are not buttons or links:
  // icon-only <i>/<span> actions, clickable rows and list items. The outermost pointer element counts (the
  // cursor is inherited by its children); containers of real controls and labels of form fields are skipped.
  if (full) {
    const ICON = {trash: 'Delete', 'trash-alt': 'Delete', 'trash-can': 'Delete', 'times-circle': 'Close', times: 'Close',
      xmark: 'Close', close: 'Close', edit: 'Edit', pen: 'Edit', pencil: 'Edit', 'pen-to-square': 'Edit', 'pencil-alt': 'Edit',
      plus: 'Add', 'plus-circle': 'Add', 'plus-square': 'Add', sort: 'Sort', 'sort-up': 'Sort', 'sort-down': 'Sort',
      'sort-alpha-down': 'Sort', eye: 'View', download: 'Download', upload: 'Upload', copy: 'Copy', clone: 'Copy',
      search: 'Search', sync: 'Refresh', 'sync-alt': 'Refresh', redo: 'Refresh', 'chevron-down': 'Expand',
      'chevron-right': 'Expand', 'chevron-up': 'Collapse', 'caret-down': 'Expand', 'caret-right': 'Expand',
      'info-circle': 'Info', cog: 'Settings', cogs: 'Settings', filter: 'Filter', play: 'Run', stop: 'Stop',
      'external-link-alt': 'Open', history: 'History', save: 'Save', check: 'Confirm', ban: 'Disable', key: 'Key'};
    const iconOf = (el) => {
      for (const n of [el, ...el.querySelectorAll('i, span, svg, mat-icon')].slice(0, 4)) {
        if (n.tagName === 'MAT-ICON' || /material-icons/.test(n.getAttribute('class') || '')) return (n.innerText || '').trim();
        for (const c of (n.getAttribute('class') || '').split(/\\s+/)) {
          const m = c.match(/^(?:fa|bi|icon|glyphicon|mdi|ti)-([a-z][\\w-]*)$/);
          if (m && !/^(solid|regular|light|lg|sm|xs|fw|\\dx|spin|pulse|border|pull-|rotate-|flip-)/.test(m[1])) return m[1];
        }
      }
      return '';
    };
    const CONTROL = 'a[href], button, input, select, textarea, label, [role="button"], [role="link"], [role="tab"]'
      + ', [role="menuitem"], [role="option"], [role="checkbox"], [role="radio"], [role="switch"], [role="combobox"]';
    const area = innerWidth * innerHeight;
    let pseudo = 0;
    const lists = new Map();  // parent element -> list number: sibling items of one list
    for (const el of root.querySelectorAll('div, span, i, li, td, tr, img, svg, p, h1, h2, h3, h4, h5, h6, em, strong, small')) {
      if (pseudo >= 150) break;
      if (el.closest(CONTROL) || el.querySelector(CONTROL)) continue;
      const cs = getComputedStyle(el);
      if (cs.cursor !== 'pointer' || cs.visibility === 'hidden') continue;
      if (el.parentElement && getComputedStyle(el.parentElement).cursor === 'pointer') continue;
      const rect = el.getBoundingClientRect();
      if (!rect.width || !rect.height || rect.width * rect.height > area * 0.4) continue;
      const own = ((el.getAttribute('aria-label') || el.getAttribute('title') || el.innerText || el.getAttribute('alt') || '')
                   .trim().split('\\n')[0] || '').trim().slice(0, 80);
      const icon = own ? '' : iconOf(el);
      if (!own && !icon) continue;
      const header = el.closest('th, [role="columnheader"]');
      const where = header ? ((header.innerText || '').trim().split('\\n')[0] || '').trim().slice(0, 40) : '';
      const label = own || ((ICON[icon] || icon.replace(/-/g, ' ')) + ' (icon)' + (where ? ` in '${where}'` : ''));
      pseudo += 1;
      out.push({tag: el.tagName.toLowerCase(), type: '', roleAttr: '', pseudo: true, icon: !own,
        text: own, firstLine: own, ariaLabel: '', placeholder: '', id: el.id || '', name: '', testId: el.getAttribute('data-testid') || '',
        dataTest: '', dataAttr: 'data-test', label, href: null, inPageHref: true, isSubmit: false, disabled: false,
        readonly: false, formAction: null, formMethod: null, required: false, minLength: null, maxLength: null, pattern: null,
        minValue: null, maxValue: null, options: [], noHref: false, ariaChecked: null, multiple: false, accept: '',
        inShadow: false, dragGroup: null, value: null, hint: hintOf(el),
        header: header && quoteOk(where) ? where : '', row: rowOf(el),
        list: own ? (lists.has(el.parentElement) ? lists.get(el.parentElement) : (lists.set(el.parentElement, lists.size), lists.size - 1)) : null, inner: own && quoteOk(own) ? `${el.tagName.toLowerCase()}:text-is("${own}")` : hintOf(el)});
    }
  }
  // GET forms expanded into result URLs: search boxes (one text field) and filter forms (selects only)
  const getForms = [];
  for (const f of root.querySelectorAll('form')) {
    if ((f.getAttribute('method') || 'get').toLowerCase() !== 'get') continue;
    // only search-like forms: exactly one visible field, and it is a search box
    const visible = Array.from(f.elements).filter(e => ['INPUT', 'SELECT', 'TEXTAREA'].includes(e.tagName)
      && !['hidden', 'submit', 'button', 'reset', 'image'].includes((e.type || '').toLowerCase()) && e.getClientRects().length);
    const hidden = Array.from(f.elements).filter(e => e.type === 'hidden' && e.name).map(e => [e.name, e.value]);
    // filter/sort forms: only selects, with a submit button (a select that reloads on change is not submitted)
    const selects = visible.filter(e => e.tagName === 'SELECT' && e.name && !e.multiple);
    if (selects.length && selects.length === visible.length && selects.length <= 3
        && f.querySelector('button[type="submit"], button:not([type]), input[type="submit"]')) {
      getForms.push({kind: 'filter', action: abs(f.getAttribute('action') || location.href), hidden,
        selects: selects.map(s => ({name: s.name,
          label: (s.labels && s.labels[0] ? s.labels[0].innerText.trim() : '') || s.getAttribute('aria-label') || s.name,
          options: Array.from(s.options).map(o => ({value: o.value, text: o.text.trim(), selected: o.selected}))}))});
      continue;
    }
    const fields = visible.filter(e => e.tagName === 'INPUT' && e.name && ['text', 'search'].includes(e.type));
    if (visible.length !== 1 || fields.length !== 1) continue;
    const hint = [fields[0].type, fields[0].name, fields[0].getAttribute('placeholder'), fields[0].getAttribute('aria-label'),
                  f.getAttribute('role'), f.getAttribute('action'), f.id].join(' ').toLowerCase();
    if (!/search|\bq\b|query|keyword|find/.test(hint) && fields[0].type !== 'search') continue;
    getForms.push({kind: 'search', action: abs(f.getAttribute('action') || location.href), field: fields[0].name, hidden,
                   fieldLabel: fields[0].getAttribute('placeholder') || fields[0].getAttribute('aria-label') || fields[0].name});
  }
  const canonical = document.querySelector('link[rel="canonical"]');
  return {items: out, modal: dialogs.length > 0, getForms, canonical: canonical ? canonical.href : null,
          headings: Array.from(root.querySelectorAll('h1, h2, h3')).filter(h => h.getClientRects().length)
                         .map(h => h.innerText.trim()).filter(Boolean).slice(0, 10)};
}
"""


# ---- element extraction ------------------------------------------------------------
def _kind(c: dict) -> str | None:
    tag, typ, role = c["tag"], c["type"], c["roleAttr"]
    if c.get("pseudo"):
        return "button"  # clicked like a button, though the page does not say it is one
    if c.get("dragGroup") is not None:
        return "draggable"
    if role == "slider":
        return "slider"
    if tag not in ("input", "select", "textarea"):  # ARIA widgets built from divs and spans
        if role in ("radio", "menuitemradio"):
            return "radio"
        if role in ("checkbox", "switch", "menuitemcheckbox"):
            return "checkbox"
        if role in ("combobox", "option"):  # a custom dropdown opens on click; an option is picked by a click
            return "button"
    if role in ("tab", "menuitem", "button") or c.get("noHref"):
        return "button"
    if tag == "a":
        return "link"
    if tag == "button" or typ in ("submit", "button", "reset", "image"):
        return "button"
    if tag in ("select", "textarea"):
        return tag
    if tag == "input":
        if typ == "checkbox":
            return "checkbox"
        if typ == "radio":
            return "radio"
        if typ == "file":
            return "file"
        return "input"
    return None


def _candidates(c: dict, kind: str) -> list[LocatorSpec]:
    name = c["ariaLabel"] or c["text"]
    role = c["roleAttr"] if c["roleAttr"] in _OWN_ROLES else kind
    no_role = c.get("noHref") and c["roleAttr"] != "button"  # <a> without href has no link/button role
    out: list[LocatorSpec] = []
    if c["testId"] and stable_attr(c["testId"]):
        out.append(LocatorSpec(strategy="test_id", value=c["testId"]))
    if c.get("dataTest") and _SAFE_ATTR.match(c["dataTest"]) and stable_attr(c["dataTest"]):
        out.append(LocatorSpec(strategy="css", value=f'[{c["dataAttr"]}="{c["dataTest"]}"]'))
    if kind == "slider" and name:
        out.append(LocatorSpec(strategy="role", role="slider", value=name))
    if kind in ("radio", "checkbox") and c["tag"] not in ("input",) and c["roleAttr"] and name:
        out.append(LocatorSpec(strategy="role", role=c["roleAttr"], value=name))
    if kind in ("link", "button") and name and not no_role:
        # counters such as "Cart (0)" change after an action: match any number
        pattern = locators.counter_pattern(name)
        out.append(LocatorSpec(strategy="role", role=role, value=name, name_pattern=pattern))
        if pattern:  # siblings differing only by a number ("Page 1", "Page 2"): the number is the identity
            out.append(LocatorSpec(strategy="role", role=role, value=name))
        first = c.get("firstLine") or ""
        if kind == "link" and not c["ariaLabel"] and first and first != name and len(first) >= 3:
            # Cards: the accessible name also holds image alt text and nested buttons ("Compare"), so it
            # differs from the visible text. Anchor on the first visible line (the product name) instead.
            out.append(LocatorSpec(strategy="role", role="link", value=first,
                                   name_pattern="^" + re.escape(first) + r"(\s|$)"))
    if kind not in ("link", "button") and (c["label"] or c["ariaLabel"]):
        out.append(LocatorSpec(strategy="label", value=c["label"] or c["ariaLabel"]))
    if c["placeholder"]:
        out.append(LocatorSpec(strategy="placeholder", value=c["placeholder"]))
    if c["id"] and _SIMPLE_ID.match(c["id"]) and stable_attr(c["id"]):
        out.append(LocatorSpec(strategy="css", value=f"#{c['id']}"))
    if c["name"] and _SIMPLE_ID.match(c["name"]):
        out.append(LocatorSpec(strategy="css", value=f'{c["tag"]}[name="{c["name"]}"]'))
    if c["roleAttr"] in _OWN_ROLES + ("radio", "checkbox", "switch") and c["tag"] not in ("input", "select", "textarea") \
            and c["text"] and _SAFE_ATTR.match(c["text"]) and '"' not in c["text"]:
        # a combobox takes its accessible name only from aria-label; its visible text still identifies it
        out.append(LocatorSpec(strategy="css", value=f'[role="{c["roleAttr"]}"]:text-is("{c["text"]}")'))
    if kind == "draggable":
        for text in (c["text"], c.get("firstLine") or ""):
            if text and _SAFE_ATTR.match(text) and '"' not in text:
                out.append(LocatorSpec(strategy="css", value=f'{c["tag"]}:text-is("{text}")'))
                out.append(LocatorSpec(strategy="css", value=f'{c["tag"]}:has-text("{text}")'))
    if no_role and c["text"] and _SAFE_ATTR.match(c["text"]):
        out.append(LocatorSpec(strategy="css", value=f'a:not([href]):text-is("{c["text"]}")'))
    if c.get("pseudo"):
        out = [o for o in out if o.strategy != "role"]  # it has no role: never found by one
        text, hint = c["text"], c.get("hint") or c["tag"]
        if text and _SAFE_ATTR.match(text) and '"' not in text:
            out += [LocatorSpec(strategy="css", value=f'{hint}:text-is("{text}")'),
                    LocatorSpec(strategy="css", value=f'{c["tag"]}:text-is("{text}")')]
        if c.get("icon"):
            out.append(LocatorSpec(strategy="css", value=hint))
            if c.get("header"):
                out.append(LocatorSpec(strategy="css", value=f'th:has-text("{c["header"]}") {hint}'))
    row = c.get("row")
    if row and c.get("inner"):
        out.append(LocatorSpec(strategy="css", value=f'{row["tag"]}:has(> {row["cell"]}:text-is("{row["text"]}")) {c["inner"]}'
                               if row["cell"] == "td" else f'{row["tag"]}:has(:text-is("{row["text"]}")) {c["inner"]}'))
    return out


# Clickable items of one list (lookup types, statements): the first ones stand for the rest
LIST_SAMPLE = max(1, int(os.environ.get("AUTOTEST_LIST_SAMPLE", "5") or 5))
ROW_SCOPED = re.compile(r'^(?:tr|li|\[role="row"\]):has\(')
MAX_ROWS_PER_CONTROL = 3  # a control repeated in every row of a list: the first rows stand for the rest


class _Extracted:
    def __init__(self, elements: list[Element], raw: dict[str, dict], data: dict):
        self.elements, self.raw = elements, raw
        self.modal, self.headings = data["modal"], data["headings"]
        self.get_forms, self.canonical = data.get("getForms", []), data.get("canonical")
        self.unlocated: list[dict] = []  # repeated row controls with no unique locator (listing only)
        self.capped = False  # more controls on the page than the per-page element limit
        self.no_locator: list[str] = []  # controls skipped for want of a unique, stable locator
        self.sampled: list[str] = []  # the same control in further rows / items of one list, not tried
        self.foreign_frames: list[str] = []  # iframes from another origin (payment widgets, embeds): not explored

    def fingerprint(self, key: str) -> str:
        parts = sorted(f"{e.kind}:{e.label}:{e.disabled}" for e in self.elements)
        blob = "|".join([key, str(self.modal), *self.headings[:3], *parts])
        return hashlib.sha1(blob.encode()).hexdigest()[:16]

    def structure(self) -> str:
        """Content-independent shape: form controls, their state and where their forms post."""
        parts = []
        for e in self.elements:
            if e.kind == "link":
                continue
            action = re.sub(r"\d+", "{n}", urlsplit(e.form_action).path) if e.form_action else ""
            multi = "multi" if e.kind == "select" and len(e.options) > 1 else ""
            parts.append(f"{e.kind}:{e.input_type or ''}:{e.disabled}:{e.form_method or ''}:{action}:{multi}")
        return hashlib.sha1("|".join(sorted(parts)).encode()).hexdigest()[:12]


def _frame_selector(page, frame) -> str | None:
    """A CSS selector that finds this <iframe> uniquely on the page: id, name, title or src, in that order."""
    try:
        attrs = frame.frame_element().evaluate(
            "e => ({id: e.id, name: e.getAttribute('name') || '', title: e.title || '', src: e.getAttribute('src') || ''})")
    except PlaywrightError:
        return None
    candidates = []
    if attrs["id"] and _SIMPLE_ID.match(attrs["id"]) and stable_attr(attrs["id"]):
        candidates.append(f"iframe#{attrs['id']}")
    for key in ("name", "title", "src"):
        value = attrs[key]
        if value and '"' not in value and "\\" not in value and len(value) <= 200:
            candidates.append(f'iframe[{key}="{value}"]')
    for sel in candidates:
        try:
            if page.locator(sel).count() == 1:
                return sel
        except PlaywrightError:
            continue
    return None


def _same_origin(a: str, b: str) -> bool:
    pa, pb = urlsplit(a), urlsplit(b)
    return (pa.scheme, pa.netloc) == (pb.scheme, pb.netloc)


def _extract(page, screen_id: str, modal_only: bool = False, max_elements: int = MAX_ELEMENTS_PER_SCREEN,
             full: bool = False) -> _Extracted:
    """The page's controls, then those of its same-origin iframes (one level; scoped locators). Iframes from
    another origin are listed in ``foreign_frames`` and never entered."""
    data = page.evaluate(_EXTRACT_JS, {"modalOnly": modal_only, "full": full})
    sources: list[tuple[list[dict], str | None]] = [(data["items"], None)]
    foreign: list[str] = []
    no_locator: list[str] = []  # controls with no unique locator that are not listed for a tester either
    if not modal_only:
        for frame in page.main_frame.child_frames:
            url = frame.url or ""
            if not url or url == "about:blank":
                continue
            if not _same_origin(url, page.url) or url.startswith("chrome-error:"):
                try:  # a frame the egress guard refused shows Chrome's error page: report where it pointed
                    src = frame.frame_element().evaluate("e => e.src") or url
                except PlaywrightError:
                    src = url
                if not _same_origin(src, page.url):
                    foreign.append(urlsplit(src).netloc or src[:60])
                continue
            selector = _frame_selector(page, frame)
            if not selector:
                no_locator.append(f"iframe '{urlsplit(url).path}'")
                continue
            try:
                frame.wait_for_load_state("domcontentloaded", timeout=3000)
                sources.append((frame.evaluate(_EXTRACT_JS, {"modalOnly": False, "full": full})["items"], selector))
            except PlaywrightError:
                no_locator.append(f"iframe '{urlsplit(url).path}'")
    elements: list[Element] = []
    raw: dict[str, dict] = {}
    unlocated: dict[tuple, dict] = {}
    row_groups: dict[tuple, int] = {}
    sampled: list[str] = []  # repeated controls left out because the first ones stand for them
    list_groups: dict[tuple, int] = {}
    capped = False
    for items, frame_sel in sources:
        for c in items:
            kind = _kind(c)
            if not kind:
                continue
            if len(elements) >= max_elements:
                capped = True
                break
            label = c["label"] or c["ariaLabel"] or c["text"] or c["placeholder"] or c["name"] or c["id"]
            input_type = c["type"] or None
            href = None if c["inPageHref"] else c["href"]
            clickable = kind in ("link", "button")
            writes = (
                (c["isSubmit"] and c["formMethod"] == "post")
                or (kind == "link" and is_state_changing_url(href))
                or (kind == "button" and not c["isSubmit"] and is_soft_write_text(label))
            )
            spec = None
            for candidate in _candidates(c, kind):
                candidate.frame = frame_sel
                try:
                    if locators.resolve(page, candidate).count() == 1:
                        spec = candidate
                        break
                except PlaywrightError:
                    continue
            if spec is not None and c.get("pseudo") and c.get("list") is not None:
                key = ("list", c.get("hint") or c["tag"], c["list"])
                list_groups[key] = list_groups.get(key, 0) + 1
                if list_groups[key] > LIST_SAMPLE:
                    continue  # counted below: more items of the same list
            if spec is not None and ROW_SCOPED.match(spec.value or "") and spec.strategy == "css":
                key = (kind, c["inner"], label if c.get("pseudo") else "")
                row_groups[key] = row_groups.get(key, 0) + 1
                if row_groups[key] > MAX_ROWS_PER_CONTROL:
                    continue  # counted below: the same control in further rows
            if spec is None:  # no stable, unique locator: never tested automatically, rather than guessed
                destructive = clickable and (is_destructive_text(label, href) or bool(href and is_hard_blocked_url(href)))
                if clickable and label and (writes or destructive) and not c["disabled"]:
                    # e.g. a Delete button in every row of a list: kept only so it can be listed for a tester
                    item = unlocated.setdefault((kind, label, bool(writes), destructive), {
                        "id": f"{screen_id}-R{len(unlocated) + 1:02d}", "kind": kind, "label": label, "href": href,
                        "form_action": c["formAction"], "form_method": c["formMethod"], "writes": bool(writes),
                        "destructive": destructive, "count": 0})
                    item["count"] += 1
                elif label or kind not in ("link", "button"):
                    no_locator.append(f"{kind} '{label}'" if label else kind)
                continue
            el = Element(
                id=f"{screen_id}-E{len(elements) + 1:02d}",
                kind=kind, label=label, input_type=input_type, locator=spec, href=href,
                required=c["required"], min_length=c["minLength"], max_length=c["maxLength"],
                pattern=c["pattern"], min_value=c["minValue"], max_value=c["maxValue"], options=c["options"],
                disabled=bool(c["disabled"]), readonly=bool(c.get("readonly")),
                destructive=clickable and (is_destructive_text(label, href) or bool(href and is_hard_blocked_url(href))),
                sensitive=input_type == "password" or is_sensitive_input(c["name"], c["id"], label),
                writes=bool(writes), form_action=c["formAction"], form_method=c["formMethod"],
                multiple=bool(c.get("multiple")), accept=c.get("accept") or None,
                placeholder=c.get("placeholder") or None, drag_group=c.get("dragGroup"),
                pseudo=bool(c.get("pseudo")), icon_only=bool(c.get("icon")),
            )
            elements.append(el)
            raw[el.id] = c
        if capped:
            break
    out = _Extracted(elements, raw, data)
    out.unlocated = list(unlocated.values())[:20]
    out.capped = capped
    for (kind, inner, label), n in row_groups.items():
        if n > MAX_ROWS_PER_CONTROL:
            sampled.append(f"{kind} '{label or inner}' repeated in {n - MAX_ROWS_PER_CONTROL} more rows "
                              f"(the same control as in the first {MAX_ROWS_PER_CONTROL} rows, which were tried)")
    for (_l, hint, _n), n in list_groups.items():
        if n > LIST_SAMPLE:
            sampled.append(f"{n - LIST_SAMPLE} more items of the same clickable list ({hint}); the first "
                              f"{LIST_SAMPLE} were tried")
    out.no_locator = no_locator
    out.sampled = sampled
    out.foreign_frames = list(dict.fromkeys(foreign))
    return out


def invalid_sample(el: Element) -> str | None:
    """A value the field's own hints say is wrong (email, phone, date, number, postcode), or None."""
    hint = f"{el.label} {el.input_type or ''} {el.locator.value}".casefold()
    if (el.input_type or "") == "email" or "email" in hint or "e-mail" in hint:
        return "not-an-email"
    if (el.input_type or "") == "tel" or re.search(r"phone|mobile|tel\b", hint):
        return "abc"
    if dates.is_native(el):
        return None  # the browser refuses malformed dates and times itself: nothing to type
    if dates.date_format(el):
        return dates.invalid_sample(el)  # month 13 / day 32 in the field's own format
    if re.search(r"date|birth|dob|yyyy", hint):
        return "31-31-1999"
    if re.search(r"post.?code|zip", hint):
        return "!!"
    if (el.input_type or "") == "number" or re.search(r"quantity|qty|number", hint):
        return "-1"
    if el.max_length:
        return "x" * (el.max_length + 1)
    return None


def order_change(before: list[str], after: list[str], noise: set[str]) -> list[list[str]]:
    """[[first, second]] when the action reversed two items: `second` came before `first` and now comes
    after it (a sort). Only texts that occur exactly once on both pages, are not part of other text and do
    not change on their own are used. Empty when nothing was reordered."""
    def usable(texts: list[str]) -> dict[str, int]:
        blob = "\n".join(texts).casefold()
        return {t: i for i, t in enumerate(texts)
                if len(t) >= 3 and re.search(r"[A-Za-z]", t) and t not in noise and not _VOLATILE_TEXT.search(t)
                and blob.count(t.casefold()) == 1}

    was, now = usable(before), usable(after)
    common = sorted(set(was) & set(now), key=now.get)
    for i, first in enumerate(common):  # earliest item that moved ahead of something
        for second in common[i + 1:]:
            if was[second] < was[first]:
                return [[first, second]]
    return []


def value_changes(page_ex: "_Extracted", state_ex: "_Extracted", probed: Element | None = None) -> dict[str, str]:
    """Fields whose value the page changed (e.g. a quantity stepper), keyed by the state's element id.
    The probed control itself is excluded: "I typed X and the field holds X" verifies nothing. Password
    fields never carry values."""
    def ident(e: Element) -> tuple:
        return e.kind, e.label, e.locator.value

    skip = ident(probed) if probed else None

    before = {ident(e): page_ex.raw[e.id].get("value") for e in page_ex.elements}
    out = {}
    for e in state_ex.elements:
        now = state_ex.raw[e.id].get("value")
        was = before.get(ident(e))
        if ident(e) == skip:
            continue
        if e.kind in ("input", "textarea", "select", "slider") and not e.sensitive and now is not None \
                and was is not None and now != was and len(now) <= 80:
            out[e.id] = now
    return out


def _is_trigger(el: Element, c: dict) -> bool:
    """Safe to click during exploration: non-submit, non-destructive, non-writing, stays in the page."""
    if el.destructive or el.writes or el.disabled:
        return False
    if el.kind != "button" and not (el.kind == "link" and c["inPageHref"]):
        return False
    return not c["isSubmit"]
