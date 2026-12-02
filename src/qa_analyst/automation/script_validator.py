"""Strict AST allowlist validator for generated Playwright Python scripts."""

from __future__ import annotations

import ast
import re

from src.qa_analyst.automation.script_models import ScriptValidationIssue, ScriptValidationResult
from src.qa_analyst.automation.runtime_guard import (
    ALLOWED_URL_HELPER_SOURCE,
    NAVIGATION_GUARD_HELPER_SOURCE,
    PERFORM_VALUE_ACTION_HELPER_SOURCE,
    REQUIRED_TEST_DATA_HELPER_SOURCE,
    VALIDATED_DESTINATION_HELPER_SOURCE,
)


MAX_SCRIPT_CHARACTERS = 200_000
MAX_AST_NODES = 10_000
_ENVIRONMENT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LOCATOR_METHODS = frozenset({
    "locator", "get_by_role", "get_by_label", "get_by_placeholder", "get_by_text", "get_by_test_id",
})
_LOCATOR_ACTIONS = frozenset({"click", "check", "uncheck"})
_DATA_PARAMETER_ACTIONS = frozenset({"fill", "select_option"})
_SENSITIVE_LITERAL = re.compile(
    r"(?i)(?:https?://|\bBearer\s+[A-Za-z0-9._~+/=-]{12,}|\bAIza[0-9A-Za-z_-]{20,}|"
    r"(?:password|passwd|api[_-]?key|access[_-]?token|secret)\s*[:=]\s*\S+|"
    r"https?://[^/@:\s]+:[^/@\s]+@)"
)


def _issue(code: str, message: str, node: ast.AST | None = None) -> ScriptValidationIssue:
    return ScriptValidationIssue(code, message, getattr(node, "lineno", None))


def _literal_strings(node: ast.Call) -> bool:
    if not all(isinstance(argument, ast.Constant) and isinstance(argument.value, str)
               for argument in node.args):
        return False
    if any(keyword.arg is None or not isinstance(keyword.value, ast.Constant)
           or not isinstance(keyword.value.value, str) for keyword in node.keywords):
        return False
    method = node.func.attr if isinstance(node.func, ast.Attribute) else ""
    if method == "get_by_role":
        return len(node.args) == 1 and [(item.arg) for item in node.keywords] == ["name"]
    return len(node.args) == 1 and not node.keywords


def _is_locator_expression(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "page"
        and node.func.attr in _LOCATOR_METHODS
        and _literal_strings(node)
    )


def _is_test_data_lookup(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name) and node.value.id == "TEST_DATA_VALUES"
        and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)
        and bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", node.slice.value))
    )


def _is_navigation_call(node: ast.Call) -> bool:
    if not (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "page" and node.func.attr == "goto"):
        return False
    return (
        len(node.args) == 1 and not node.keywords
        and isinstance(node.args[0], ast.Name) and node.args[0].id == "_destination"
    )


def _safe_route(value: object) -> bool:
    return (
        isinstance(value, str) and value.startswith("/") and not value.startswith("//")
        and "?" not in value and "#" not in value and "\\" not in value
        and not any(part == ".." for part in value.split("/"))
        and not any(character.isspace() or ord(character) < 32 for character in value)
    )


def _is_destination_assignment(statement: ast.stmt) -> bool:
    if not (isinstance(statement, ast.Assign) and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name) and statement.targets[0].id == "_destination"):
        return False
    call = statement.value
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            and call.func.id == "_validated_destination" and len(call.args) == 2 and not call.keywords):
        return False
    env = call.args[0]
    env_ok = (
        isinstance(env, ast.Subscript)
        and isinstance(env.value, ast.Attribute)
        and isinstance(env.value.value, ast.Name) and env.value.value.id == "os"
        and env.value.attr == "environ"
        and isinstance(env.slice, ast.Constant) and isinstance(env.slice.value, str)
        and bool(_ENVIRONMENT_NAME.fullmatch(env.slice.value))
    )
    route = call.args[1]
    return env_ok and isinstance(route, ast.Constant) and _safe_route(route.value)


def _is_navigation_guard(statement: ast.stmt) -> bool:
    expression = statement.value if isinstance(statement, ast.Expr) else None
    route_function = expression.func if isinstance(expression, ast.Call) else None
    context_route = (
        isinstance(route_function, ast.Attribute) and route_function.attr == "route"
        and isinstance(route_function.value, ast.Attribute) and route_function.value.attr == "context"
        and isinstance(route_function.value.value, ast.Name) and route_function.value.value.id == "page"
    )
    return bool(
        isinstance(expression, ast.Call)
        and context_route and len(expression.args) == 2 and not expression.keywords
        and isinstance(expression.args[0], ast.Constant) and expression.args[0].value == "**/*"
        and isinstance(expression.args[1], ast.Name) and expression.args[1].id == "_guard_navigation"
    )


def _is_navigation_pair(body: list[ast.stmt], index: int) -> bool:
    return (
        index + 1 < len(body)
        and _is_destination_assignment(body[index])
        and isinstance(body[index + 1], ast.Expr)
        and isinstance(body[index + 1].value, ast.Call)
        and _is_navigation_call(body[index + 1].value)
    )


def _is_allowed_expression(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    if (isinstance(node.func, ast.Attribute) and node.func.attr in _LOCATOR_ACTIONS
            and _is_locator_expression(node.func.value) and not node.args and not node.keywords):
        return True
    if (isinstance(node.func, ast.Name) and node.func.id == "_perform_value_action"
            and len(node.args) == 3 and not node.keywords
            and _is_locator_expression(node.args[0])
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in {"fill", "select", "assert_text", "assert_value"}
            and _is_test_data_lookup(node.args[2])):
        return True
    if (isinstance(node.func, ast.Attribute) and node.func.attr == "to_be_visible"
            and not node.args and not node.keywords and isinstance(node.func.value, ast.Call)
            and isinstance(node.func.value.func, ast.Name) and node.func.value.func.id == "expect"
            and len(node.func.value.args) == 1 and not node.func.value.keywords
            and _is_locator_expression(node.func.value.args[0])):
        return True
    return False


def _test_data_assignment_keys(statement: ast.stmt) -> set[str] | None:
    if not (isinstance(statement, ast.Assign) and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name)
            and statement.targets[0].id == "TEST_DATA_VALUES"
            and isinstance(statement.value, ast.Dict)):
        return None
    seen: set[str] = set()
    for key, value in zip(statement.value.keys, statement.value.values):
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)
                and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", key.value)
                and key.value not in seen):
            return None
        seen.add(key.value)
        if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                and value.func.id == "_required_test_data" and len(value.args) == 1
                and not value.keywords and isinstance(value.args[0], ast.Constant)
                and isinstance(value.args[0].value, str)
                and _ENVIRONMENT_NAME.fullmatch(value.args[0].value)):
            return None
    return seen if len(statement.value.keys) == len(statement.value.values) else None


def _valid_traceability(statement: ast.stmt) -> bool:
    if not (isinstance(statement, ast.Assign) and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name)
            and statement.targets[0].id == "SOURCE_TRACEABILITY"):
        return False
    try:
        value = ast.literal_eval(statement.value)
    except (ValueError, TypeError, SyntaxError):
        return False
    if not isinstance(value, dict) or set(value) != {
        "source_filename", "worksheet_name", "excel_row_number", "test_case_id",
    }:
        return False
    return (
        isinstance(value["source_filename"], str) and bool(value["source_filename"].strip())
        and isinstance(value["worksheet_name"], str) and bool(value["worksheet_name"].strip())
        and isinstance(value["excel_row_number"], int)
        and not isinstance(value["excel_row_number"], bool)
        and (value["test_case_id"] is None or isinstance(value["test_case_id"], str))
    )


def _valid_imports(nodes: list[ast.stmt]) -> bool:
    expected = (
        isinstance(nodes[0], ast.Import)
        and len(nodes[0].names) == 1
        and nodes[0].names[0].name == "os"
        and nodes[0].names[0].asname is None
        and isinstance(nodes[1], ast.ImportFrom)
        and nodes[1].module == "urllib.parse"
        and nodes[1].level == 0
        and [(item.name, item.asname) for item in nodes[1].names] == [("urlsplit", None)]
        and isinstance(nodes[2], ast.ImportFrom)
        and nodes[2].module == "playwright.sync_api"
        and nodes[2].level == 0
        and [(item.name, item.asname) for item in nodes[2].names]
        == [("Page", None), ("Route", None), ("expect", None)]
    )
    return expected


def _valid_runtime_constants(nodes: list[ast.stmt]) -> bool:
    host_assignment, production_assignment = nodes[3], nodes[4]
    if not (isinstance(host_assignment, ast.Assign) and len(host_assignment.targets) == 1
            and isinstance(host_assignment.targets[0], ast.Name)
            and host_assignment.targets[0].id == "ALLOWED_HOSTS"):
        return False
    if not (isinstance(production_assignment, ast.Assign) and len(production_assignment.targets) == 1
            and isinstance(production_assignment.targets[0], ast.Name)
            and production_assignment.targets[0].id == "ALLOW_PRODUCTION"
            and isinstance(production_assignment.value, ast.Constant)
            and production_assignment.value.value is False):
        return False
    try:
        hosts = ast.literal_eval(host_assignment.value)
    except (ValueError, TypeError, SyntaxError):
        return False
    if not isinstance(hosts, tuple) or not hosts:
        return False
    seen: set[tuple[str, int | None]] = set()
    for item in hosts:
        if not isinstance(item, tuple) or len(item) != 2:
            return False
        hostname, port = item
        if (not isinstance(hostname, str) or not hostname or hostname != hostname.casefold().rstrip(".")
                or any(char in hostname for char in "/@?#\\")
                or any(character.isspace() for character in hostname)
                or any(label in {"prod", "production"} for label in hostname.split("."))):
            return False
        if port is not None and (not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535):
            return False
        key = (hostname, port)
        if key in seen:
            return False
        seen.add(key)
    return True


def _same_ast(actual: ast.AST, source: str) -> bool:
    expected = ast.parse(source, mode="exec").body[0]
    return ast.dump(actual, include_attributes=False) == ast.dump(expected, include_attributes=False)


def _valid_runtime_helpers(nodes: list[ast.stmt]) -> bool:
    return (
        _same_ast(nodes[6], ALLOWED_URL_HELPER_SOURCE)
        and _same_ast(nodes[7], VALIDATED_DESTINATION_HELPER_SOURCE)
        and _same_ast(nodes[8], NAVIGATION_GUARD_HELPER_SOURCE)
        and _same_ast(nodes[9], REQUIRED_TEST_DATA_HELPER_SOURCE)
        and _same_ast(nodes[10], PERFORM_VALUE_ACTION_HELPER_SOURCE)
    )


def _valid_test_function(node: ast.stmt, available_data_ids: set[str]) -> bool:
    if not isinstance(node, ast.FunctionDef):
        return False
    if not re.fullmatch(r"test_case_[1-9][0-9]*_[0-9a-f]{8}", node.name):
        return False
    if (node.decorator_list or node.args.posonlyargs or node.args.kwonlyargs or node.args.vararg
            or node.args.kwarg or node.args.defaults or node.args.kw_defaults or len(node.args.args) != 1):
        return False
    argument = node.args.args[0]
    if not (argument.arg == "page" and isinstance(argument.annotation, ast.Name)
            and argument.annotation.id == "Page"):
        return False
    if not (isinstance(node.returns, ast.Constant) and node.returns.value is None):
        return False
    if not node.body or not _is_navigation_guard(node.body[0]):
        return False
    used_data_ids = {
        item.slice.value for item in ast.walk(node)
        if isinstance(item, ast.Subscript) and isinstance(item.value, ast.Name)
        and item.value.id == "TEST_DATA_VALUES" and isinstance(item.slice, ast.Constant)
        and isinstance(item.slice.value, str)
    }
    if not used_data_ids.issubset(available_data_ids) or used_data_ids != available_data_ids:
        return False
    index = 1
    while index < len(node.body):
        if _is_navigation_pair(node.body, index):
            index += 2
            continue
        statement = node.body[index]
        if not (isinstance(statement, ast.Expr) and _is_allowed_expression(statement.value)):
            return False
        index += 1
    return True


def validate_playwright_script(source: str) -> ScriptValidationResult:
    """Parse and allowlist generated source without executing it.

    The accepted subset includes fixed runtime URL/redirect guards, a literal
    host/port allowlist, disabled production targeting, traceability, and one
    test function with guarded navigation and approved locator operations.
    """
    if not isinstance(source, str) or not source.strip():
        return ScriptValidationResult(False, (_issue("empty_script", "Script source must be a non-empty string."),))
    if len(source) > MAX_SCRIPT_CHARACTERS:
        return ScriptValidationResult(False, (_issue("script_too_large", "Script exceeds the supported size limit."),))
    try:
        tree = ast.parse(source, mode="exec")
    except (SyntaxError, ValueError, TypeError):
        return ScriptValidationResult(False, (_issue("invalid_python", "Script is not valid Python syntax."),))
    if sum(1 for _ in ast.walk(tree)) > MAX_AST_NODES:
        return ScriptValidationResult(False, (_issue("script_too_complex", "Script exceeds the supported AST size."),))

    nodes = tree.body
    if len(nodes) != 13:
        return ScriptValidationResult(False, (_issue("unsupported_structure", "Script contains statements outside the generated format."),))
    issues: list[ScriptValidationIssue] = []
    if not _valid_imports(nodes):
        issues.append(_issue("import_not_allowed", "Only the generated os and Playwright sync API imports are permitted.", nodes[0]))
    if not _valid_runtime_constants(nodes):
        issues.append(_issue("runtime_policy_invalid", "Runtime host/port policy must be literal and production targeting must be disabled.", nodes[3]))
    if not _valid_traceability(nodes[5]):
        issues.append(_issue("traceability_required", "A literal source-row traceability record is required.", nodes[5]))
    if not _valid_runtime_helpers(nodes):
        issues.append(_issue("runtime_guard_invalid", "Runtime URL and redirect guards do not match the restricted implementation.", nodes[6]))
    data_keys = _test_data_assignment_keys(nodes[11])
    if data_keys is None:
        issues.append(_issue("test_data_resolution_invalid", "Runtime data must resolve only through approved environment-variable references.", nodes[11]))
        data_keys = set()
    if not _valid_test_function(nodes[12], data_keys):
        issues.append(_issue("api_not_allowed", "Only guarded navigation and allowlisted Playwright operations in one generated test function are permitted.", nodes[12]))
    if any(isinstance(node, ast.Constant) and isinstance(node.value, str)
           and _SENSITIVE_LITERAL.search(node.value) for node in ast.walk(tree)):
        issues.append(_issue("sensitive_literal", "Script contains a URL or credential-like literal that is not allowed."))
    return ScriptValidationResult(not issues, tuple(issues))
