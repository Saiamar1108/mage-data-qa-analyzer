from app.explorer import explore, screen_key
from app.safety import validate_target


def test_screen_key_groups_numeric_ids():
    assert screen_key("http://h/products/1.html") == screen_key("http://h/products/2.html")
    assert screen_key("http://h/index.html") == "/"
    assert screen_key("http://h/p?id=3&x=1") == "/p?id&x"


def test_explore_demo_site(demo_url, tmp_path):
    target = validate_target(demo_url, authorized=False)
    screens = explore(target.url, target.origin, tmp_path, max_screens=15)
    by_path = {s.path: s for s in screens}

    # product detail pages collapse into one screen; logout and external links are not visited
    assert sum(p.startswith("/products/") for p in by_path) == 1
    assert "/logout.html" not in by_path
    assert all(s.url.startswith(target.origin) for s in screens)
    assert 9 <= len(screens) <= 15

    # planted broken links are recorded as error screens
    assert by_path["/careers.html"].error == "HTTP 404"

    contact = by_path["/contact.html"]
    labels = {e.label: e for e in contact.elements}
    assert labels["Email"].required and labels["Email"].input_type == "email"
    assert labels["Message"].min_length == 10
    assert labels["Send message"].kind == "button"

    login = by_path["/login.html"]
    assert any(e.sensitive for e in login.elements if e.label == "Password")

    destructive = {e.label for s in screens for e in s.elements if e.destructive}
    assert {"Delete account", "Pay now", "Log out"} <= destructive

    nav = [e for e in by_path["/products.html"].elements if e.label == "Contact"][0]
    assert nav.target_screen_id == contact.id
    assert all((tmp_path / s.screenshot).exists() for s in screens)
