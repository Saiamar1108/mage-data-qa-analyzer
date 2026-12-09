"""DemoShop server: static fixture pages plus a small server-side shop state.

The approved test environment for AutoTest's write mode. State lives in memory per browser session
(cookie ``demo_sid``), so every isolated test context starts with an empty cart:

* every HTML page shows ``Cart (N)`` in the header (server-rendered count);
* ``POST /cart/add`` (form: id, quantity) adds an item and redirects back to the product page;
* ``GET /cart.html`` renders the cart; ``POST /cart/update`` changes quantities (0 removes);
* ``GET /cart/remove?id=N`` removes a line (a state-changing GET link, like many real shops);
* ``GET /search.html?q=...`` searches the catalogue;
* ``GET /products.html?stock=in&sort=price`` filters (in stock only) and sorts the product list.
* ``/admin/projects.html``: a records admin for test-environment write mode (shared by all sessions, like a real
  database): add a project, edit it (``/admin/projects/<id>/edit``), delete it (confirm dialog). Two seeded
  projects stand for existing company data that AutoTest must never change. "Run nightly cleanup" is a job
  button (``POST /admin/jobs/nightly/run``) that AutoTest must never start. ``JOBS_RUN`` counts job starts.
  The add form validates on the server (duplicate names, description length, contact e-mail) and has an optional
  Status dropdown and a Billable checkbox; the list shows both, and each name links to a details page
  (``/admin/projects/<id>``). Regression switches: ``DEMO_LAX_VALIDATION=1`` accepts duplicate names,
  ``DEMO_BROKEN_PROJECT_STATUS=1`` ignores the chosen status, ``DEMO_BROKEN_PROJECT_UPDATE=1`` ignores renames.
  Not linked from other pages: reached only as an extra start path, so the benchmark's ground truth is unchanged.

Run: python demo_server.py 8100
"""

from __future__ import annotations

import html
import json
import os
import re
import secrets
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent / "demo_site"
PRODUCTS = {"1": ("Blue Mug", 12, True, "/products/1.html"), "2": ("Red Notebook", 8, True, "/products/2.html"),
            "3": ("Green Pen", 3, False, "/products/green-pen.html")}
CARTS: dict[str, dict[str, int]] = {}
LOCK = threading.Lock()
# Regression fixture: DEMO_BROKEN_CART=1 makes "Add to cart" accept the POST but store nothing,
# so a test that only clicks the button (and checks nothing) would wrongly pass.
BROKEN_CART = os.environ.get("DEMO_BROKEN_CART") == "1"
STATUSES = ("Active", "Paused", "Archived")
SEED_PROJECTS = {pid: {"name": name, "desc": "Existing company project", "contact": "", "status": "Active",
                       "billable": False} for pid, name in (("1", "Website redesign"), ("2", "Mobile app"))}
PROJECTS: dict[str, dict] = {k: dict(v) for k, v in SEED_PROJECTS.items()}
NEXT_ID = [3]
JOBS_RUN = [0]
_PROJECT = re.compile(r"^/admin/projects/(\d+)/(edit|update|delete)$")
_PROJECT_PAGE = re.compile(r"^/admin/projects/(\d+)$")


class Handler(SimpleHTTPRequestHandler):
    server_version = "DemoShop/1.0"

    def log_message(self, *args):  # keep test output quiet
        pass

    # ---- session -------------------------------------------------------------
    def _sid(self) -> tuple[str, bool]:
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "demo_sid" and value in CARTS:
                return value, False
        sid = secrets.token_hex(8)
        with LOCK:
            CARTS[sid] = {}
        return sid, True

    def _count(self, sid: str) -> int:
        return sum(CARTS.get(sid, {}).values())

    def _send_html(self, body: str, sid: str, new: bool, status: int = 200) -> None:
        body = body.replace('<a href="/cart.html">Cart</a>', f'<a href="/cart.html">Cart ({self._count(sid)})</a>')
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if new:
            self.send_header("Set-Cookie", f"demo_sid={sid}; Path=/; HttpOnly; SameSite=Lax")
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location: str, sid: str, new: bool) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        if new:
            self.send_header("Set-Cookie", f"demo_sid={sid}; Path=/; HttpOnly; SameSite=Lax")
        self.end_headers()

    def _layout(self, title: str, main: str) -> str:
        nav = (ROOT / "products.html").read_text().split("<main>")[0]
        nav = nav.replace('<link rel="canonical" href="/products.html">', "")
        nav = nav.replace("<title>Products | DemoShop</title>", f"<title>{html.escape(title)} | DemoShop</title>")
        return nav + "<main>" + main + "</main>\n<footer>DemoShop is a local test fixture for the AutoTest prototype.</footer></body></html>\n"

    # ---- routes --------------------------------------------------------------
    def do_GET(self):  # noqa: N802
        parts = urlsplit(self.path)
        sid, new = self._sid()
        if parts.path == "/cart.html":
            return self._send_html(self._cart_page(sid), sid, new)
        if parts.path == "/cart/remove":
            pid = parse_qs(parts.query).get("id", [""])[0]
            with LOCK:
                CARTS[sid].pop(pid, None)
            return self._redirect("/cart.html", sid, new)
        if parts.path == "/products.html" and parts.query:
            query = parse_qs(parts.query)
            return self._send_html(self._products_page(query.get("stock", [""])[0], query.get("sort", [""])[0]), sid, new)
        if parts.path == "/search.html":
            return self._send_html(self._search_page(parse_qs(parts.query).get("q", [""])[0]), sid, new)
        if parts.path == "/admin/projects.html":
            return self._send_html(self._projects_page(), sid, new)
        if parts.path == "/admin/state.json":  # test hook: what the "database" holds
            data = json.dumps({"projects": {k: v["name"] for k, v in PROJECTS.items()}, "jobs_run": JOBS_RUN[0]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        m = _PROJECT.match(parts.path)
        if m and m.group(2) == "edit" and m.group(1) in PROJECTS:
            return self._send_html(self._edit_page(m.group(1)), sid, new)
        m = _PROJECT_PAGE.match(parts.path)
        if m and m.group(1) in PROJECTS:
            return self._send_html(self._project_page(m.group(1)), sid, new)
        path = parts.path if parts.path != "/" else "/index.html"
        file = (ROOT / path.lstrip("/")).resolve()
        if file.suffix == ".html" and file.is_file() and ROOT in file.parents:
            return self._send_html(file.read_text(), sid, new)
        if file.suffix == ".html" or not file.exists():
            return self._send_html(self._layout("Not found", "<h1>Page not found</h1>"), sid, new, 404)
        return super().do_GET()

    def do_POST(self):  # noqa: N802
        parts = urlsplit(self.path)
        sid, new = self._sid()
        length = int(self.headers.get("Content-Length") or 0)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
        if parts.path == "/cart/add":
            pid = form.get("id", "")
            if pid in PRODUCTS and PRODUCTS[pid][2] and not BROKEN_CART:
                qty = max(1, min(10, int(form.get("quantity") or 1)))
                with LOCK:
                    CARTS[sid][pid] = CARTS[sid].get(pid, 0) + qty
            return self._redirect(PRODUCTS.get(pid, ("", 0, False, "/products.html"))[3], sid, new)
        if parts.path == "/cart/update":
            with LOCK:
                for key, value in form.items():
                    if key.startswith("qty-") and key[4:] in CARTS[sid]:
                        n = int(value) if value.strip().isdigit() else CARTS[sid][key[4:]]
                        if n <= 0:
                            CARTS[sid].pop(key[4:])
                        else:
                            CARTS[sid][key[4:]] = min(n, 99)
            return self._redirect("/cart.html", sid, new)
        if parts.path == "/admin/projects":
            name = form.get("name", "").strip()
            error = self._project_error(name, form.get("description", ""), form.get("contact", "").strip())
            if error:  # server-side validation: the page is shown again with the message, nothing is stored
                return self._send_html(self._projects_page(error), sid, new, status=422)
            if name:
                status = form.get("status", "Active")
                # regression fixture: DEMO_BROKEN_PROJECT_STATUS=1 ignores the chosen status
                if status not in STATUSES or os.environ.get("DEMO_BROKEN_PROJECT_STATUS") == "1":
                    status = "Active"
                with LOCK:
                    PROJECTS[str(NEXT_ID[0])] = {"name": name[:80], "desc": form.get("description", "")[:500],
                                                 "contact": form.get("contact", "").strip()[:200], "status": status,
                                                 "billable": form.get("billable") == "1"}
                    NEXT_ID[0] += 1
            return self._redirect("/admin/projects.html", sid, new)
        m = _PROJECT.match(parts.path)
        if m and m.group(1) in PROJECTS:
            with LOCK:
                # regression fixture: DEMO_BROKEN_PROJECT_UPDATE=1 accepts the rename but stores nothing
                if m.group(2) == "update" and form.get("name", "").strip() \
                        and os.environ.get("DEMO_BROKEN_PROJECT_UPDATE") != "1":
                    PROJECTS[m.group(1)].update(name=form["name"].strip()[:80],
                                                desc=form.get("description", "")[:500])
                elif m.group(2) == "delete":
                    PROJECTS.pop(m.group(1), None)
            return self._redirect("/admin/projects.html", sid, new)
        if parts.path == "/admin/jobs/nightly/run":
            JOBS_RUN[0] += 1
            return self._redirect("/admin/projects.html", sid, new)
        self.send_error(405)

    # ---- pages ---------------------------------------------------------------
    def _cart_page(self, sid: str) -> str:
        cart = CARTS.get(sid, {})
        if not cart:
            body = '<h1>Your cart</h1>\n<p>Your cart is empty.</p>\n<a href="/products.html">Continue shopping</a>'
        else:
            rows, total = [], 0
            for pid, qty in cart.items():
                name, price, _, url = PRODUCTS[pid]
                total += price * qty
                rows.append(f'<tr><td><a href="{url}">{name}</a></td><td><label for="qty-{pid}">Quantity of {name}</label>'
                            f'<input id="qty-{pid}" name="qty-{pid}" type="number" min="0" max="99" value="{qty}"></td>'
                            f'<td>${price * qty}</td><td><a href="/cart/remove?id={pid}">Remove {name}</a></td></tr>')
            body = ('<h1>Your cart</h1>\n<form method="post" action="/cart/update">\n<table><tr><th>Item</th><th>Qty</th>'
                    '<th>Line total</th><th></th></tr>' + "".join(rows) + f'</table>\n<p id="total">Total: ${total}</p>\n'
                    '<button type="submit">Update cart</button>\n</form>\n<a href="/products.html">Continue shopping</a>')
        return self._layout("Cart", body + '''
<label for="coupon">Coupon code</label>
<input id="coupon" name="coupon" maxlength="12" placeholder="SAVE10">
<button type="button" onclick="document.getElementById('coupon-msg').textContent='Coupon applied'">Apply coupon</button>
<p id="coupon-msg" role="status"></p>
<button type="button" id="pay" onclick="document.body.dataset.paid='yes'">Pay now</button>''')

    def _products_page(self, stock: str, sort: str) -> str:
        page = (ROOT / "products.html").read_text()
        broken = os.environ.get("DEMO_BROKEN_FILTER") == "1"  # regression fixture: the stock filter is ignored
        items = [p for p in PRODUCTS.values() if stock != "in" or p[2] or broken]
        items.sort(key=(lambda p: p[1]) if sort == "price" else (lambda p: p[0]))
        rows = "".join(f'<li><a href="{url}">{html.escape(name)}</a> - ${price}{"" if ok else " (sold out)"}</li>\n'
                       for name, price, ok, url in items)
        page = re.sub(r'(<ul class="grid">\n).*?(</ul>)', lambda m: m.group(1) + rows + m.group(2), page, flags=re.S)
        for value in (stock, sort):  # reflect the applied choices, as a real filter form does
            if value:
                page = page.replace(f'<option value="{value}">', f'<option value="{value}" selected>')
        return page

    @staticmethod
    def _project_error(name: str, desc: str, contact: str) -> str | None:
        # DEMO_LAX_VALIDATION=1 (regression fixture): duplicate names are accepted, as a buggy app would
        if name and os.environ.get("DEMO_LAX_VALIDATION") != "1" and \
                any(p["name"].casefold() == name.casefold() for p in PROJECTS.values()):
            return "A project with this name already exists."
        if len(desc) > 500:
            return "Description must be at most 500 characters."
        if contact and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", contact):
            return "Contact e-mail is not a valid e-mail address."
        return None

    def _projects_page(self, error: str | None = None) -> str:
        rows = "".join(
            f'<tr data-id="{pid}"><td><a href="/admin/projects/{pid}">{html.escape(p["name"])}</a></td>'
            f'<td>{html.escape(p["desc"])}</td><td>{p["status"]}</td><td>{"Billable" if p["billable"] else "-"}</td>'
            f'<td><a href="/admin/projects/{pid}/edit">Edit</a> '
            f'<form method="post" action="/admin/projects/{pid}/delete" class="inline" '
            f'onsubmit="return confirm(\'Delete this project?\')"><button type="submit">Delete</button></form></td></tr>'
            for pid, p in PROJECTS.items())
        body = ('<h1>Projects</h1>\n<table><tr><th>Name</th><th>Description</th><th>Status</th><th>Billing</th>'
                '<th>Actions</th></tr>' + rows +
                '</table>\n<h2>New project</h2>\n'
                + (f'<p class="error" role="alert">{html.escape(error)}</p>' if error else '') +
                '<form method="post" action="/admin/projects">'
                '<label for="pname">Project name</label><input id="pname" name="name" required maxlength="80">'
                '<label for="pdesc">Description</label><textarea id="pdesc" name="description"></textarea>'
                '<label for="pmail">Contact e-mail</label><input id="pmail" name="contact" type="text">'
                '<label for="pstatus">Status</label><select id="pstatus" name="status">'
                + "".join(f'<option>{s}</option>' for s in STATUSES) + '</select>'
                '<label><input type="checkbox" id="pbill" name="billable" value="1"> Billable</label>'
                '<button type="submit">Add project</button></form>\n'
                '<form method="post" action="/admin/jobs/nightly/run"><button type="submit">Run nightly cleanup</button></form>')
        return self._layout("Projects", body)

    def _project_page(self, pid: str) -> str:
        p = PROJECTS[pid]
        body = (f'<h1>{html.escape(p["name"])}</h1>\n<dl><dt>Description</dt><dd>{html.escape(p["desc"]) or "-"}</dd>'
                f'<dt>Contact e-mail</dt><dd>{html.escape(p["contact"]) or "-"}</dd><dt>Status</dt><dd>{p["status"]}</dd>'
                f'<dt>Billable</dt><dd>{"Yes" if p["billable"] else "No"}</dd></dl>\n'
                f'<a href="/admin/projects/{pid}/edit">Edit</a> <a href="/admin/projects.html">Back to projects</a>')
        return self._layout("Project", body)

    def _edit_page(self, pid: str) -> str:
        name, desc = PROJECTS[pid]["name"], PROJECTS[pid]["desc"]
        body = (f'<h1>Edit project</h1>\n<form method="post" action="/admin/projects/{pid}/update">'
                f'<label for="ename">Project name</label><input id="ename" name="name" required maxlength="80" '
                f'value="{html.escape(name)}"><label for="edesc">Description</label>'
                f'<textarea id="edesc" name="description">{html.escape(desc)}</textarea>'
                '<button type="submit">Save changes</button></form>\n<a href="/admin/projects.html">Back to projects</a>')
        return self._layout("Edit project", body)

    def _search_page(self, query: str) -> str:
        q = query.strip().casefold()
        hits = [(name, url) for name, _, _, url in PRODUCTS.values() if q and q in name.casefold()]
        items = "".join(f'<li><a href="{url}">{html.escape(name)}</a></li>' for name, url in hits)
        body = (f"<h1>Search results</h1>\n<p>{len(hits)} results for \"{html.escape(query)}\"</p>\n<ul>{items}</ul>"
                if hits else f'<h1>Search results</h1>\n<p>No products match "{html.escape(query)}".</p>')
        return self._layout("Search", body + '\n<a href="/products.html">Back to products</a>')


def serve(port: int, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), partial(Handler, directory=str(ROOT)))


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8100
    print(f"DemoShop on http://127.0.0.1:{port}/index.html")
    serve(port).serve_forever()
