"""Test-environment write mode: the request-level "own data only" guard.

In test-environment mode AutoTest may create records on the site under test, and edit or delete the records
it created itself, and nothing else. Two layers enforce that, both in code:

* the browser layer (explorer and generated tests) clicks an Edit or Delete control only inside a row that
  shows AutoTest's own marker name (``autotest-xxxxxxxx``);
* this module, which sees every request the browser sends. A request that changes or deletes an existing
  record must name a record AutoTest created in this test. Anything else is aborted and reported as blocked:
  a request it cannot attribute is treated as foreign, never let through on a guess.

What counts as "a record AutoTest created" (the ledger):
* ids in the URLs and data attributes of the row AutoTest is about to change (the row shows the marker);
* ids the server returned for a create request whose body carried the marker (JSON ``id`` fields, the
  ``Location`` header of a redirect).
Ids from URLs are kept with their collection path (``/admin/projects`` + ``42``), so project 42 being AutoTest's
does not make user 42 AutoTest's.

Always blocked in this mode: payment providers, checkout/payment/logout paths, deleting or closing the signed-in
account, and job-style actions (run/execute/start/deploy/restore/migrate/purge ...) that can change data in
bulk, such as starting a masking job against a connected database.

This file is copied verbatim into every generated suite (as ``autotest_writeguard.py``), so exploration and
execution apply the same rules. It must import only the standard library and must not use ``__future__``.
"""

import json
import re
from urllib.parse import parse_qsl, urlsplit

# "autotest-1a2b3c4d" / "autotest-edited-1a2b3c4d"; where an application refuses special characters in names
# (Mage: "Special characters are not allowed") the compact "autotestx1a2b3c4d" / "autoteste1a2b3c4d" is used.
OWN_MARK = re.compile(r"autotest-(?:edited-)?[a-z0-9]{8}|autotest[xe][0-9a-f]{8}(?![0-9a-z])")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS", "QUERY")
PAYMENT_HOSTS = re.compile(r"(?i)(^|\.)(stripe\.com|paypal\.com|braintreegateway\.com|adyen\.com|"
                           r"checkout\.com|razorpay\.com|squareup\.com|klarna\.com|authorize\.net)$")
ALWAYS_BLOCKED_PATH = re.compile(
    r"(?i)/(?:checkouts?|payments?|pay|purchase|log-?out|sign-?out|logoff|"
    r"account/(?:delete|close|deactivate)|users?/me/(?:delete|close|deactivate))(?:[/.?#]|$)")
JOB_SEGMENT = re.compile(r"(?i)^(?:run|runs|execute|start|trigger|launch|deploy|restore|rollback|migrate|truncate|"
                         r"purge|drop|reset|wipe|sync|import|bulk[-_]?delete|mask|masking)$")
MODIFY_SEGMENT = re.compile(r"(?i)^(?:edit|update|modify|delete|destroy|remove|archive|rename|patch|disable|"
                            r"deactivate|move|replace)$")
DELETE_SEGMENT = re.compile(r"(?i)^(?:delete|destroy|remove)$")
ID_SEGMENT = re.compile(r"(?i)^(?:\d{1,20}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{24})$")
NAME_KEY = re.compile(r"(?i)name|title|label|code")  # the field that names a record (roleName, title, label)
TARGET_KEYS = {"id", "_id", "pk", "uuid", "ids"}  # body keys that name the record being changed
PARENT_KEY = re.compile(r"(?i)^(?:\w+_ids?|\w+Ids?)$")  # project_id: a parent reference unless the request modifies
GRAPHQL_MODIFY = re.compile(r"(?i)\b(?:delete|remove|destroy|update|edit|archive|purge|drop|truncate|rename)\w*\s*\(")
_METHOD_OVERRIDE = ("_method", "X-HTTP-Method-Override")


def _segments(path):
    return [s for s in (path or "/").split("/") if s]


def _id_like(value):
    text = str(value).strip()
    return bool(ID_SEGMENT.match(text) or OWN_MARK.search(text))


class Ledger:
    """Records AutoTest created in the current test (or exploration step)."""

    def __init__(self):
        self.scoped = set()  # (collection path, id)
        self.unscoped = set()  # ids seen without a path (data attributes, JSON bodies)

    def clear(self):
        self.scoped.clear()
        self.unscoped.clear()

    def add_url(self, url):
        """Ids in a URL path: '/admin/projects/42/edit' -> ('/admin/projects', '42')."""
        segs = _segments(urlsplit(url or "").path)
        for i, seg in enumerate(segs):
            if ID_SEGMENT.match(seg):
                self.scoped.add(("/" + "/".join(segs[:i]), seg.lower()))

    def add_id(self, value, collection=None):
        text = str(value).strip().lower()
        if not ID_SEGMENT.match(text):
            return
        if collection:
            self.scoped.add((collection.rstrip("/") or "/", text))
        else:
            self.unscoped.add(text)

    def harvest(self, tokens):
        """Values from the row being changed: URLs (href/action) and bare ids (data-id, hidden inputs)."""
        for token in tokens or []:
            token = str(token or "").strip()
            if "/" in token:
                self.add_url(token)
                for _k, v in parse_qsl(urlsplit(token).query):
                    self.add_id(v)
            else:
                self.add_id(token)
                for part in re.split(r"[^A-Za-z0-9-]+", token):
                    for piece in (part, part.rsplit("-", 1)[-1]):  # "project-42" -> "42"
                        self.add_id(piece)

    def learn_response(self, request_url, location, body_text):
        """A create request that carried the marker: remember the ids the server returned for it."""
        collection = urlsplit(request_url or "").path.rstrip("/") or "/"
        if location:
            self.add_url(location)
        try:
            data = json.loads(body_text) if body_text else None
        except ValueError:
            data = None
        for value in _json_ids(data, 0):
            self.add_id(value, collection)

    def learn_record(self, request_url, body_text):
        """A read of one record (GET .../roles/146) whose answer shows AutoTest's marker as that record's own name
        (the same JSON object holds the marker and the id 146): the record is AutoTest's."""
        segs = _segments(urlsplit(request_url or "").path)
        if not segs or not ID_SEGMENT.match(segs[-1]) or not body_text or not OWN_MARK.search(body_text.lower()):
            return False
        try:
            data = json.loads(body_text)
        except ValueError:
            return False
        rid = segs[-1].lower()
        if _record_with(data, rid, 0):
            self.scoped.add(("/" + "/".join(segs[:-1]), rid))
            return True
        return False

    def owns(self, collection, value):
        text = str(value).strip().lower()
        if OWN_MARK.search(text):
            return True
        if (collection, text) in self.scoped or text in self.unscoped:
            return True
        # .../roles/SelectedRole/146 is ours: so are .../roles/SelectedRole/update/146 and .../delete/146
        base = _base(collection)
        return any(v == text and _base(c) == base for c, v in self.scoped)

    def owns_anywhere(self, value):
        text = str(value).strip().lower()
        return bool(OWN_MARK.search(text)) or text in self.unscoped or any(v == text for _c, v in self.scoped)


def _base(collection):
    """The collection without trailing verbs: '/api/roles/delete' -> '/api/roles'."""
    segs = _segments(collection or "/")
    while segs and MODIFY_SEGMENT.match(segs[-1]):
        segs.pop()
    return "/" + "/".join(segs)


def _record_with(data, rid, depth):
    """A JSON object that holds both the marker (as a whole string value) and the id `rid`."""
    if depth > 4:
        return False
    if isinstance(data, dict):
        values = [v for v in data.values() if not isinstance(v, (dict, list))]
        named = any(isinstance(v, str) and NAME_KEY.search(str(k)) and OWN_MARK.fullmatch(v.strip().lower())
                    for k, v in data.items())
        if named and any(not isinstance(v, bool) and str(v).strip().lower() == rid for v in values):
            return True
        return any(_record_with(v, rid, depth + 1) for v in data.values() if isinstance(v, (dict, list)))
    if isinstance(data, list):
        return any(_record_with(v, rid, depth + 1) for v in data[:50])
    return False


def _json_ids(data, depth):
    if depth > 2:
        return []
    out = []
    if isinstance(data, dict):
        for key, value in data.items():
            if key in ("id", "_id", "uuid", "pk") and isinstance(value, (str, int)) and not isinstance(value, bool):
                out.append(value)
            elif isinstance(value, (dict, list)):
                out += _json_ids(value, depth + 1)
    elif isinstance(data, list) and len(data) == 1:
        out += _json_ids(data[0], depth + 1)
    return out


def _body_fields(body):
    """(key, value) pairs of a form or JSON body (top level and one level under data/input/variables)."""
    body = body or ""
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    pairs = []
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, dict) and key in ("data", "input", "variables", "attributes", "record"):
                pairs += [(k, v) for k, v in value.items() if not isinstance(v, (dict, list))]
            elif isinstance(value, list) and key in TARGET_KEYS:
                pairs += [(key, v) for v in value if not isinstance(v, (dict, list))]
            elif not isinstance(value, (dict, list)):
                pairs.append((key, value))
    elif data is None and "=" in body:
        pairs = parse_qsl(body, keep_blank_values=True)
    return pairs


def decide(method, url, resource_type, body, origin, ledger, telemetry=None):
    """Why this request must be aborted in test-environment mode, or None to let it through."""
    method = (method or "GET").upper()
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    same = f"{parts.scheme}://{parts.netloc}".lower() == origin
    if PAYMENT_HOSTS.search(host):
        return "payment provider"
    if resource_type == "document" and not same:
        return "off-site navigation"
    write = method not in SAFE_METHODS
    path = parts.path or "/"
    segs = _segments(path)
    if same and ALWAYS_BLOCKED_PATH.search(path) and (resource_type == "document" or write):
        return "destructive-action protection (checkout/payment/logout/account path)"
    deleting_link = resource_type == "document" and any(DELETE_SEGMENT.match(s) for s in segs)
    if not write and not deleting_link:
        return None
    if not same:
        return f"{method} request to another site"
    if telemetry is not None and telemetry.search(url):
        return "telemetry"
    if any(JOB_SEGMENT.match(s) for s in segs):
        return "job or bulk action (never started in test-environment mode)"
    fields = _body_fields(body)
    override = next((str(v).upper() for k, v in fields if k in _METHOD_OVERRIDE), "")
    modify = (method in ("PUT", "PATCH", "DELETE") or override in ("PUT", "PATCH", "DELETE") or deleting_link
              or any(MODIFY_SEGMENT.match(s) for s in segs)
              or ("mutation" in (body or "") and bool(GRAPHQL_MODIFY.search(body or ""))))
    targets = []  # (collection or None, id)
    for i, seg in enumerate(segs):
        last = i == len(segs) - 1
        followed_by_verb = not last and bool(MODIFY_SEGMENT.match(segs[i + 1]))
        if _id_like(seg) and (last or followed_by_verb):
            targets.append(("/" + "/".join(segs[:i]), seg))
    for key, value in fields:
        if not _id_like(value) or key in _METHOD_OVERRIDE:
            continue
        if key in TARGET_KEYS or (modify and PARENT_KEY.match(key)):
            targets.append((None, value))
    if not targets:
        return "change to a record AutoTest cannot identify as its own" if modify else None
    for collection, value in targets:
        own = ledger.owns(collection, value) if collection is not None else ledger.owns_anywhere(value)
        if not own:
            return f"change to data AutoTest did not create (record {str(value)[:40]})"
    return None


# Runs in the page on the row AutoTest is about to change (row.evaluate(ROW_TOKENS_JS, control_handle)):
# the URLs and ids that the row and its control refer to.
ROW_TOKENS_JS = """(row, ctl) => {
  const out = [];
  const take = (e) => {
    if (!e || !e.getAttribute) return;
    for (const a of ['href', 'action', 'formaction', 'id', 'data-id', 'data-key', 'data-uuid', 'data-record-id']) {
      const v = e.getAttribute(a); if (v) out.push(v);
    }
    for (const a of e.getAttributeNames()) if (a.startsWith('data-') && a.endsWith('id')) out.push(e.getAttribute(a));
  };
  take(row); take(ctl);
  const form = ctl && (ctl.form || ctl.closest('form'));
  if (form && row.contains(form)) {
    take(form);
    for (const i of form.querySelectorAll('input[type=hidden]')) if (/(^|_)(id|pk|uuid|key)$/i.test(i.name || '')) out.push(i.value);
  }
  return out.filter(Boolean).slice(0, 40);
}"""

# Index (among all input/textarea elements) of the visible field holding `value`, and its form's submit label.
FIELD_WITH_VALUE_JS = """(value) => {
  const all = [...document.querySelectorAll('input, textarea')];
  const i = all.findIndex(e => e.value === value && e.getClientRects().length);
  if (i < 0) return null;
  const form = all[i].form || all[i].closest('form');
  const label = e => (e.getAttribute('aria-label') || e.innerText || e.value || '').trim();
  const save = form && [...form.querySelectorAll('button:not([type]), button[type=submit], input[type=submit]')]
    .find(b => b.getClientRects().length && !/delete|remove|cancel/i.test(label(b)));
  return {index: i, save: save ? label(save) : null};
}"""
DIALOG_SELECTOR = "[role=dialog], [role=alertdialog], dialog[open], [aria-modal=true]"

# Date pickers (ngb, Material, flatpickr...): the visible day cells carry their full date in aria-label
# ("Thursday, December 10, 2026"). Marks the cell to click with data-autotest-pick and returns its label, or null:
# "start" picks today (or the first later day shown), "end" the last later day shown.
DATE_CELL_JS = r"""(which) => {
  const M = ['january','february','march','april','may','june','july','august','september','october','november','december'];
  const parse = (t) => {
    const m = (t || '').toLowerCase().match(/(january|february|march|april|may|june|july|august|september|october|november|december)\s+(\d{1,2}),?\s+(\d{4})/);
    return m ? new Date(+m[3], M.indexOf(m[1]), +m[2]) : null;
  };
  for (const e of document.querySelectorAll('[data-autotest-pick]')) e.removeAttribute('data-autotest-pick');
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const cells = [...document.querySelectorAll('[aria-label]')]
    .filter(e => e.getClientRects().length && !e.closest('[aria-disabled="true"], .disabled, [disabled]'))
    .map(e => [e, parse(e.getAttribute('aria-label'))]).filter(([e, d]) => d);
  const later = cells.filter(([e, d]) => d > today);
  const pick = which === 'end' ? later[later.length - 1]
    : (cells.find(([e, d]) => +d === +today) || later[0]);
  if (!pick) return null;
  pick[0].setAttribute('data-autotest-pick', '1');
  return pick[0].getAttribute('aria-label');
}"""
NEXT_MONTH = r"(?i)next\s*month|^next$"
