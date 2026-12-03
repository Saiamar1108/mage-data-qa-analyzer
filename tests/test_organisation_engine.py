"""Screen consolidation, scenario groups, title proposals and duplicate classes."""

from dataclasses import replace
import json

from src.qa_analyst.analysis.organisation_engine import (
    UNCATEGORISED,
    DuplicateKind,
    assist_categories_with_provider,
    build_organisation,
    categorise_case,
    priority_class,
    propose_title,
    suggest_screen_consolidation,
)
from src.qa_analyst.analysis.test_case_analyzer import analyze_test_cases
from src.qa_analyst.models.imported_case import ImportedTestCase, ValidationStatus
from src.qa_analyst.ui.analysis_controller import WORKSPACE_ANALYSIS_CONFIG, organisation_summary


def case(row, scenario, screen="User Management", *, steps=None, expected=None, priority=None):
    original = {"Test Scenarios": scenario, "Screen Name": screen, "Priority": priority}
    if steps is not None:
        original["Test Steps"] = steps
    if expected is not None:
        original["Expected Result"] = expected
    return ImportedTestCase(
        test_case_id=None, test_scenario=scenario, screen_name=screen, module=None, priority=priority,
        test_steps=steps, expected_result=expected, source_filename="Framework.xlsx",
        worksheet_name="Framework", source_row_number=row, validation_status=ValidationStatus.VALID,
        validation_issues=(), original_data=original,
    )


def organise(cases):
    analysis = analyze_test_cases(cases, WORKSPACE_ANALYSIS_CONFIG)
    return analysis, build_organisation(cases, analysis)


def kinds(result):
    return {(d.first.original_row_number, d.second.original_row_number): d.kind for d in result.duplicates}


# ----------------------------------------------------------------- priority

def test_priority_meaning_p_mandatory_blank_optional_other_values_preserved():
    assert [priority_class(v) for v in ("P", " p ", None, "", "  ", "High")] == [
        "Mandatory", "Mandatory", "Optional", "Optional", "Optional", "High",
    ]


# ----------------------------------------------------------------- screens

def test_similar_screen_names_are_suggested_not_merged():
    cases = [case(2, "Create user", "User"), case(3, "Edit user", "Users"),
             case(4, "Delete user", "User Management"), case(5, "Create role", "Role"),
             case(6, "Login", "  user  ")]
    suggestions = suggest_screen_consolidation(cases)
    assert len(suggestions) == 1
    names = {name for name, _ in suggestions[0].variants}
    assert names == {"User", "Users", "User Management"}
    assert suggestions[0].proposed_name == "User"  # most rows (User + '  user  ')
    assert [c.screen_name for c in cases][:3] == ["User", "Users", "User Management"]

    analysis, result = organise(cases)
    unapproved = organisation_summary(analysis, cases, result)
    assert unapproved["screens"] == 4
    approved = organisation_summary(analysis, cases, result, {"screens": {suggestions[0].suggestion_id: True}})
    assert approved["screens"] == 2
    user_rows = [row for _, rows in dict(approved["groups"])["User"] for row in rows]
    assert sorted(row["Screen Name (original)"] for row in user_rows) == ["  user  ", "User", "User Management", "Users"]


# ----------------------------------------------------------------- groups

def test_scenarios_are_grouped_by_objective_with_evidence():
    expected = {
        "Create a new user with roles": "Creation",
        "Edit the user email address": "Editing",
        "Delete an existing user": "Deletion",
        "Assign permissions to a user": "Permissions & Access",
        "Create user without mandatory fields": "Validation & Negative",
        "Login with valid credentials": "Authentication",
    }
    for row, (title, category) in enumerate(expected.items(), start=2):
        assigned = categorise_case(case(row, title))
        assert assigned.category == category, title
        assert assigned.matched_terms and assigned.evidence_field == "Test scenario"


def test_steps_and_expected_results_are_used_when_title_is_silent():
    assigned = categorise_case(case(2, "User scenario one", steps="Click Delete on the user row", expected="Row removed"))
    assert assigned.category == "Deletion"
    assert assigned.evidence_field == "Test steps / expected result"
    assert categorise_case(case(3, "Quarterly ledger reconciliation")).category == UNCATEGORISED


class _Provider:
    def __init__(self, payload):
        self.payload, self.prompts = payload, []

    def generate_structured(self, prompt, response_schema):
        self.prompts.append(prompt)
        return json.dumps(self.payload)


def test_gemini_assistance_only_uses_fixed_categories_and_known_rows():
    cases = [case(2, "Quarterly ledger reconciliation"), case(3, "Monthly audit trail review"), case(4, "Create user")]
    categories = tuple(categorise_case(c) for c in cases)
    provider = _Provider({"assignments": [
        {"row": 2, "category": "Viewing & Display"},
        {"row": 3, "category": "Invented Category"},
        {"row": 99, "category": "Deletion"},
        {"row": 4, "category": "Deletion"},
    ]})
    updated, accepted = assist_categories_with_provider(cases, categories, provider)
    assert accepted == 1
    assert [item.category for item in updated] == ["Viewing & Display", UNCATEGORISED, "Creation"]
    assert updated[0].source.startswith("Gemini")
    assert "Quarterly ledger" in provider.prompts[0] and "Create user" not in provider.prompts[0]


def test_gemini_failure_keeps_rule_results():
    class Failing:
        def generate_structured(self, prompt, schema):
            raise RuntimeError("quota")
    categories = (categorise_case(case(2, "Quarterly ledger reconciliation")),)
    assert assist_categories_with_provider([case(2, "Quarterly ledger reconciliation")], categories, Failing()) == (categories, 0)


# ----------------------------------------------------------------- titles

def test_title_proposals_are_formatting_only_and_keep_original():
    assert propose_title("  3)  user creation  without roles ,") == (
        "User creation without roles",
        ("normalised whitespace", "removed list numbering/bullet", "normalised punctuation and separators",
         "capitalised first letter"),
    )
    assert propose_title("xii) Invalid license key")[0] == "Invalid license key"
    assert propose_title("Add Repository->Source tab")[0] == "Add Repository -> Source tab"
    assert propose_title("Login to Mage UI")[1] == ()
    cases = [case(2, "  1.create user"), case(3, "Create user")]
    _, result = organise(cases)
    assert [(s.original_title, s.proposed_title) for s in result.title_suggestions] == [("  1.create user", "Create user")]
    assert cases[0].test_scenario == "  1.create user"


# ----------------------------------------------------------------- duplicates

def test_exact_near_semantic_and_related_pairs_are_distinguished():
    cases = [
        case(2, "Create user with valid details", steps="Open form\nSave", expected="User saved"),
        case(3, "create user with valid details!", steps="Open form\nSave", expected="User saved"),
        case(4, "Create user with valid details", steps="Import users from CSV", expected="Import summary shown"),
        case(5, "Verify Wizard Translator screen should open", "Translator"),
        case(6, "Wizard Translator screen opens", "Translator"),
        case(7, "Creation of new users", "Accounts"),
        case(8, "Create new user", "Accounts"),
        case(9, "Testing login to Mage UI - Valid details", "Login"),
        case(10, "Testing login to Mage UI - Invalid details", "Login"),
        case(11, "Create role for the auditor", "Role"),
        case(12, "Update role for the auditor", "Role"),
    ]
    _, result = organise(cases)
    found = kinds(result)
    assert found[(2, 3)] is DuplicateKind.EXACT
    assert found[(2, 4)] is DuplicateKind.RELATED  # same title, different steps/results
    assert found[(5, 6)] is DuplicateKind.NEAR
    assert found[(7, 8)] is DuplicateKind.SEMANTIC
    assert found[(9, 10)] is DuplicateKind.RELATED
    assert found[(11, 12)] is DuplicateKind.RELATED
    reasons = {key: d.reason for key, d in zip(found, result.duplicates)}
    assert "invalid" in reasons[(9, 10)] and "Not a duplicate" in reasons[(9, 10)]
    assert all(d.first.source_filename == "Framework.xlsx" for d in result.duplicates)
    exact = next(d for d in result.duplicates if d.kind is DuplicateKind.EXACT)
    assert exact.steps_score == 1.0 and exact.expected_score == 1.0


def test_data_variants_are_neither_duplicates_nor_related():
    cases = [
        case(2, "Create Repository with combination Manual + Main + Same + Case", "Repository"),
        case(3, "Create Repository with combination File + Main + Same + Case", "Repository"),
        case(4, "Create Repository with combination Table + Main + Yes", "Repository"),
        case(5, "Create Repository with combination Table + Main + No", "Repository"),
    ]
    _, result = organise(cases)
    assert result.duplicates == ()


def test_unique_count_ignores_related_pairs_and_decisions_do_not_change_rows():
    cases = [case(2, "Testing login - Valid details", "Login"), case(3, "Testing login - Invalid details", "Login")]
    analysis, result = organise(cases)
    pair = result.duplicates[0]
    summary = organisation_summary(analysis, cases, result, {"duplicates": {pair.finding_id: "Not a duplicate"}})
    assert summary["unique"] == 2 and summary["related_pairs"] == 1
    assert summary["duplicates"][0]["Decision"] == "Not a duplicate"
    assert [c.test_scenario for c in cases] == ["Testing login - Valid details", "Testing login - Invalid details"]
    assert replace(cases[0]) == cases[0]
