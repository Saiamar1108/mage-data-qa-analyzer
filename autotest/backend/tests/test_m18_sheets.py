"""Excel in the QA team's layout, and scoring a run against an official test-case sheet.

The sheets here are made up. The team's real sheet is company data and is never copied into the repository.
"""

import pytest

from app import sheets
from app.models import ReviewStatus, TestCase, TestStep

OFFICIAL = [
    ["Test Scenarios", "Screen Name", "Priority"],
    ["Testing login - valid details", "Login", "P"],
    ["Testing login - invalid password shows error", "", ""],
    ["i) Save license without providing license key", "License", ""],
    ["ii) Close icon closes the license dialog", "", "P"],
    ["Download audit report as PDF", "Reports", ""],
]


def _case(cid, title, func, priority="", category="functional"):
    return TestCase(id=cid, screen_id="S01", title=title, category=category, functionality=func,
                    priority=priority, expected_result="-", steps=[TestStep(action="goto", screen_id="S01")],
                    status=ReviewStatus.APPROVED)


CASES = [_case("TC-001", "Login with valid details opens the dashboard", "Login", "P"),
         _case("TC-002", "Login with an invalid password shows an error", "Login"),
         _case("TC-003", "Close icon closes the license dialog", "License"),
         _case("TC-004", "Footer link 'Privacy' opens Privacy", "Navigation")]


def test_written_workbook_reads_back():
    rows = sheets.read_sheet(sheets.write_xlsx([("S", OFFICIAL, [40, 20, 9])]))
    # empty cells at the end of a row are not written, so short rows read back shorter
    assert rows == [[c for c in row][:max(i + 1 for i, c in enumerate(row) if c)] for row in OFFICIAL]


def test_rows_without_a_screen_belong_to_the_screen_above():
    found = sheets.scenarios(sheets.read_sheet(sheets.write_xlsx([("S", OFFICIAL, [40, 20, 9])])))
    assert [(s.screen, s.priority) for s in found] == [("Login", "P"), ("Login", ""), ("License", ""),
                                                        ("License", "P"), ("Reports", "")]


def test_scoring_finds_likely_matches_misses_and_extras():
    found = sheets.scenarios(sheets.read_sheet(sheets.write_xlsx([("S", OFFICIAL, [40, 20, 9])])))
    result = sheets.score(CASES, found)
    matched = {sc.text: c.id for sc, c, _ in result.matched}
    assert matched["Testing login - valid details"] == "TC-001"
    assert matched["Testing login - invalid password shows error"] == "TC-002"
    assert matched["ii) Close icon closes the license dialog"] == "TC-003"
    assert {sc.text for sc in result.missed} == {"i) Save license without providing license key",
                                                 "Download audit report as PDF"}
    assert [c.id for c in result.extra] == ["TC-004"]
    s = result.summary()
    assert s["scenarios"] == 5 and s["likely_matched"] == 3 and s["coverage_pct"] == 60.0
    assert s["mandatory_scenarios"] == 2 and s["mandatory_likely_matched"] == 2


def test_export_uses_the_team_layout_grouped_by_screen():
    rows = sheets.read_sheet(sheets.export_workbook(CASES))
    assert rows[0][:3] == ["Test Scenarios", "Screen Name", "Priority"]
    login = [r for r in rows[1:] if r[0].startswith("Login")]
    assert login[0][1] == "Login" and login[0][2] == "P"  # screen name on the group's first row, P first
    assert login[1][1] == ""  # the rest of the group leaves it blank, as the team's sheets do


@pytest.mark.parametrize("data,message", [(b"not a zip", "not a readable"), (b"x" * (6 * 1024 * 1024), "5 MB")])
def test_bad_files_are_refused(data, message):
    with pytest.raises(sheets.SheetError, match=message):
        sheets.read_sheet(data)


def test_api_exports_and_scores_without_storing_the_sheet(api):
    client, main = api
    rid = main.store.create_run("http://127.0.0.1:9/", "heuristic", 5)
    for c in CASES:
        main.store.upsert_test_case(rid, c)
    r = client.get(f"/api/runs/{rid}/export.xlsx")
    assert r.status_code == 200 and r.headers["content-type"] == main.XLSX
    assert sheets.read_sheet(r.content)[1][0]
    official = sheets.write_xlsx([("S", OFFICIAL, [40, 20, 9])])
    r = client.post(f"/api/runs/{rid}/score", content=official,
                    headers={"Content-Type": "application/octet-stream", "Origin": "http://localhost:5173"})
    assert r.status_code == 200, r.text
    assert r.json()["summary"]["likely_matched"] == 3
    r = client.post(f"/api/runs/{rid}/score.xlsx", content=official,
                    headers={"Content-Type": "application/octet-stream", "Origin": "http://localhost:5173"})
    assert r.status_code == 200 and sheets.read_sheet(r.content)[0] == ["Measure", "Value"]
    assert not any(p.suffix == ".xlsx" for p in main.RUNS_DIR.rglob("*"))  # nothing written to disk
    r = client.post(f"/api/runs/{rid}/score", content=b"junk",
                    headers={"Content-Type": "application/octet-stream", "Origin": "http://localhost:5173"})
    assert r.status_code == 422


def test_shared_generic_words_alone_are_not_a_match():
    """Regression: 'Add License button functionality' matched "'Add to cart' increases 'Cart' by 1" and
    'Password pattern check (1 valid, 1 invalid)' matched a quantity boundary case through 'add', 'valid'
    and the number 1. An unrelated application must score close to zero."""
    unrelated = [sheets.Scenario(2, "Add License button functionality", "License", ""),
                 sheets.Scenario(3, "Password pattern check for user (1 for valid and 1 for invalid)", "user", ""),
                 sheets.Scenario(4, "3) One test case for all filters", "", "")]
    shop = [_case("TC-010", "'Add to cart' increases 'Cart' by 1", "Cart"),
            _case("TC-011", "Quantity minimum boundary: 1 accepted, 0 rejected", "Product details"),
            _case("TC-012", "Clicking 'Size guide' shows 'One size fits all.'", "Product details")]
    assert sheets.score(shop, unrelated).matched == []
