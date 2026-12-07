import pytest

from app.db import Store
from app.models import LocatorSpec, Element, RunStage, Screen, TestCase, TestStep
from app.safety import (
    UnsafeTargetError, is_destructive_text, is_payment_url, is_sensitive_input, validate_target,
)


@pytest.mark.parametrize("url", [
    "ftp://localhost/", "not a url", "http://user:pw@localhost/", "https://app.prod.example.com/",
    "https://production.example.com/",
])
def test_rejects_unsafe_targets(url):
    with pytest.raises(UnsafeTargetError):
        validate_target(url, authorized=True)


def test_non_local_requires_authorization():
    with pytest.raises(UnsafeTargetError):
        validate_target("https://staging.example.com/", authorized=False)
    assert validate_target("https://staging.example.com/", authorized=True).origin == "https://staging.example.com"


def test_local_target_allowed_without_attestation():
    t = validate_target("http://127.0.0.1:8100/index.html#top", authorized=False)
    assert t.is_local and t.url == "http://127.0.0.1:8100/index.html"


@pytest.mark.parametrize("text", ["Delete account", "Pay now", "Place order", "Log out", "Proceed to Checkout"])
def test_destructive_text(text):
    assert is_destructive_text(text)


@pytest.mark.parametrize("text", ["Save changes", "Send message", "Add to cart", "Sign in", "Apply coupon"])
def test_safe_text(text):
    assert not is_destructive_text(text)


def test_payment_and_sensitive_detection():
    assert is_payment_url("https://js.stripe.com/v3")
    assert not is_payment_url("http://127.0.0.1/cart.html")
    assert is_sensitive_input("password") and not is_sensitive_input("username")


def test_store_roundtrip(tmp_path):
    store = Store(tmp_path / "t.sqlite3")
    run_id = store.create_run("http://localhost/", "heuristic", 10)
    store.set_stage(run_id, RunStage.EXPLORING, "go")
    el = Element(id="S01-E01", kind="button", label="Go", locator=LocatorSpec(strategy="role", role="button", value="Go"))
    store.save_screens(run_id, [Screen(id="S01", url="http://localhost/", path="/", elements=[el])])
    store.save_test_cases(run_id, [TestCase(id="TC-001", screen_id="S01", title="t", category="positive",
                                            steps=[TestStep(action="goto", screen_id="S01")],
                                            expected_result="ok")])
    assert store.get_run(run_id)["stage"] == "exploring"
    assert store.get_screens(run_id)[0].elements[0].id == "S01-E01"
    assert store.get_test_cases(run_id)[0].status == "pending"


def test_runs_in_progress_without_a_job_are_failed(tmp_path):
    store = Store(tmp_path / "t.sqlite3")
    orphan = store.create_run("http://localhost/", "heuristic", 5)
    store.set_stage(orphan, RunStage.GENERATING, "working")
    owned = store.create_run("http://localhost/", "heuristic", 5)
    store.set_stage(owned, RunStage.EXPLORING, "working")
    done = store.create_run("http://localhost/", "heuristic", 5)
    store.set_stage(done, RunStage.AWAITING_REVIEW)
    assert store.fail_orphaned_runs({owned}, older_than_s=60) == []  # just updated: may be about to be enqueued
    assert store.fail_orphaned_runs({owned}, older_than_s=-1) == [orphan]
    assert store.get_run(orphan)["stage"] == "failed"
    assert store.get_run(owned)["stage"] == "exploring"  # a job is processing it
    assert store.get_run(done)["stage"] == "awaiting_review"
