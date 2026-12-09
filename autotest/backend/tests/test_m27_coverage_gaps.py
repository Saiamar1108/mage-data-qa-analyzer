"""Phase 8a: exploring says what it did not reach (limits, safety skips, template repeats) instead of staying silent."""
from __future__ import annotations

import http.server
import socket
import socketserver
import threading

import pytest

from app import reporter
from app.explorer import MAX_DEPTH, MAX_ELEMENTS_PER_SCREEN, explore
from app.safety import validate_target


def _page(title: str, body: str) -> bytes:
    return f"<html><head><title>{title}</title></head><body><h1>{title}</h1>{body}</body></html>".encode()


PAGES = {
    "/": _page("Home", "".join(f'<a href="/p{i}">Page {i}</a>' for i in range(1, 7))
               + '<a href="/logout">Log out</a><a href="/chain1">Chain</a><a href="/many">Many</a><a href="/dupes">Dupes</a>'
               + "".join(f'<a href="/products/{x}">Product {x}</a>' for x in "abc")),
    **{f"/p{i}": _page(f"Page {i}", f"<p>Content {i}</p>") for i in range(1, 7)},
    **{f"/chain{i}": _page(f"Chain {i}", f'<a href="/chain{i + 1}">Next {i + 1}</a>') for i in range(1, 8)},
    "/many": _page("Many", "".join(f"<button>Button {i}</button>" for i in range(MAX_ELEMENTS_PER_SCREEN + 5))),
    **{f"/products/{x}": _page(f"Product {x}", "<p>Same layout</p>") for x in "abc"},
    "/dupes": _page("Dupes", "<button>Details</button><button>Details</button>"),
}


@pytest.fixture(scope="module")
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = PAGES.get(self.path.split("?")[0])
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body or b"<h1>Not found</h1>")

        def log_message(self, *a):
            pass

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = socketserver.ThreadingTCPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield validate_target(f"http://127.0.0.1:{port}/", authorized=False)
    server.shutdown()


def _items(gaps, key):
    return gaps[key]["items"]


def test_a_complete_run_still_lists_what_it_left_out_on_purpose(site, tmp_path):
    gaps: dict = {}
    screens = explore(site.url, site.origin, tmp_path, max_screens=40, interact=False, gaps=gaps)
    explored = {s.path for s in screens}
    assert gaps["stopped_by"] is None
    assert gaps["unvisited_pages"]["total"] == 0
    # depth: / is 0, so /chain{MAX_DEPTH} is the deepest page opened and its link is noted, not followed
    assert f"/chain{MAX_DEPTH}" in explored and f"/chain{MAX_DEPTH + 1}" not in explored
    assert _items(gaps, "too_deep") == [f"/chain{MAX_DEPTH + 1}"]
    assert {"path": "/logout", "label": "Log out"} in _items(gaps, "unsafe_links")
    [group] = _items(gaps, "template_skipped")
    assert group["template"] == "/products" and group["skipped"] == 2
    assert {"path": "/many", "limit": MAX_ELEMENTS_PER_SCREEN} in _items(gaps, "element_capped")
    assert {"path": "/dupes", "controls": 2, "examples": ["button 'Details'", "button 'Details'"]} \
        in _items(gaps, "no_locator")


def test_controls_that_differ_only_by_a_number_are_kept(site, tmp_path):
    """'Page 1'...'Page 6' share one counter-tolerant pattern; before, none had a unique locator and all six
    pages were silently never explored."""
    screens = explore(site.url, site.origin, tmp_path, max_screens=40, interact=False)
    home = screens[0]
    links = {e.label: e for e in home.elements if e.kind == "link"}
    assert {f"Page {i}" for i in range(1, 7)} <= set(links)
    assert links["Page 1"].locator.strategy == "role" and links["Page 1"].locator.name_pattern is None
    assert {f"/p{i}" for i in range(1, 7)} <= {s.path for s in screens}


def test_hitting_the_screen_limit_lists_every_page_left_unopened(site, tmp_path):
    gaps: dict = {}
    warnings: list[str] = []
    screens = explore(site.url, site.origin, tmp_path, max_screens=3, interact=False, gaps=gaps, warnings=warnings)
    explored = {s.path for s in screens}
    assert len(screens) == 3 and gaps["stopped_by"] == "screen_limit"
    unvisited = _items(gaps, "unvisited_pages")
    assert gaps["unvisited_pages"]["total"] == len(unvisited) > 0
    assert not explored & set(unvisited)
    assert set(unvisited) | explored >= {f"/p{i}" for i in range(1, 7)}
    assert any(w.startswith("Screen limit (3) reached") and "have no tests" in w for w in warnings)


def test_hitting_the_time_limit_is_recorded_as_the_reason(site, tmp_path):
    gaps: dict = {}
    screens = explore(site.url, site.origin, tmp_path, max_screens=10, interact=False, gaps=gaps, time_budget_s=0)
    assert screens == [] and gaps["stopped_by"] == "time_limit"
    assert "/" in _items(gaps, "unvisited_pages")


def test_the_report_has_a_not_explored_section():
    gaps = {"stopped_by": "screen_limit", "limits": {"max_screens": 3, "max_depth": 3, "time_budget_s": 240},
            "unvisited_pages": {"total": 120, "items": ["/a", "/b<script>"]},
            "unsafe_links": {"total": 1, "items": [{"path": "/logout", "label": "Log out"}]},
            "too_deep": {"total": 0, "items": []}}
    html = reporter.gaps_html(gaps)
    assert "the screen limit was reached" in html and "<td>120</td>" in html
    assert "/b&lt;script&gt;" in html and "<script>" not in html
    assert "/logout (Log out)" in html and "depth limit" not in html
    assert "no generated tests" in html
    assert "Not recorded" in reporter.gaps_html({})
    assert "Nothing was left out" in reporter.gaps_html({"stopped_by": None})
