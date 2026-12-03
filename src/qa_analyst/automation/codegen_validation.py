"""Conservative static checks for scripts captured by Playwright Codegen.

Codegen output is a draft format and is not interchangeable with Phase 6's
approval-bound generated scripts. This validator accepts only a narrow Python
shape emitted by the Python Codegen target; it never executes source code.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
import re
from urllib.parse import urlsplit


MAX_CODEGEN_SOURCE_CHARACTERS = 200_000
_SENSITIVE_FIELD = re.compile(r"(?i)(password|passwd|token|secret|api[_-]?key|credential)")
_ALLOWED_LOCATORS = frozenset({
    "get_by_role", "get_by_label", "get_by_placeholder", "get_by_text",
    "get_by_test_id", "get_by_title", "get_by_alt_text", "locator", "frame_locator",
})
# Locator refinements Codegen emits to disambiguate matches.
_LOCATOR_PROPERTIES = frozenset({"first", "last", "content_frame"})
_FILTER_KEYWORDS = frozenset({"has_text", "has_not_text"})
_ALLOWED_ACTIONS = frozenset({
    "click", "dblclick", "fill", "check", "uncheck", "select_option", "press", "hover",
    "focus", "to_be_visible", "to_have_text", "to_contain_text",
    "to_have_value", "to_have_url", "to_have_title", "to_be_checked",
    "to_match_aria_snapshot", "close",
})
_ALLOWED_NODES = (
    ast.Module, ast.Import, ast.ImportFrom, ast.alias, ast.FunctionDef,
    ast.arguments, ast.arg, ast.Name, ast.Load, ast.Store, ast.Constant,
    ast.Expr, ast.Call, ast.Attribute, ast.Assign, ast.keyword, ast.With,
    ast.withitem, ast.Return, ast.Pass,
)


@dataclass(frozen=True)
class CodegenValidationResult:
    """Sanitized static validation outcome for a Codegen draft."""

    is_valid: bool
    issues: tuple[str, ...] = ()


def validate_codegen_draft(source: str, target_url: str) -> CodegenValidationResult:
    """Accept only a small, non-executed subset of Python Codegen output.

    Every import, call shape, statement, and embedded URL is checked. The
    output remains a draft and still needs human review before use.
    """
    if not isinstance(source, str) or not source.strip():
        return CodegenValidationResult(False, ("No recorded Python code is available yet.",))
    if len(source) > MAX_CODEGEN_SOURCE_CHARACTERS:
        return CodegenValidationResult(False, ("Recorded code exceeds the supported size limit.",))
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return CodegenValidationResult(False, ("Recorded code is not valid Python syntax.",))
    pending = [(tree, 0)]
    while pending:
        node, depth = pending.pop()
        if depth > 100:
            return CodegenValidationResult(False, ("Recorded code exceeds the supported syntax nesting limit.",))
        pending.extend((child, depth + 1) for child in ast.iter_child_nodes(node))
    try:
        target = urlsplit(target_url)
        origin = (target.scheme.casefold(), (target.hostname or "").encode("idna").decode("ascii").casefold().rstrip("."), _effective_port(target))
    except (ValueError, UnicodeError, AttributeError):
        return CodegenValidationResult(False, ("The current recording URL is invalid.",))

    issues: list[str] = []
    if any(not isinstance(node, _ALLOWED_NODES) for node in ast.walk(tree)):
        issues.append("Code contains a Python construct outside the Codegen draft allowlist.")
    if not _valid_module_shape(tree):
        issues.append("Code does not match the supported Playwright Codegen Python structure.")

    call_count = 0
    action_count = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and not _valid_import(node):
            issues.append("Code contains an import outside the Codegen draft allowlist.")
        if isinstance(node, ast.Call):
            call_count += 1
            valid_call, action = _valid_call(node)
            if not valid_call:
                issues.append("Code contains a call outside the Codegen draft allowlist.")
            action_count += int(action)
            if _is_page_goto(node) and (
                len(node.args) != 1 or not isinstance(node.args[0], ast.Constant)
                or not isinstance(node.args[0].value, str)
                or not _same_allowed_origin(node.args[0].value, origin)
            ):
                issues.append("A recorded navigation is outside the current recording origin.")
            if _is_sensitive_field_fill(node):
                issues.append("Code appears to fill a credential-like field; remove sensitive values before download.")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for url_match in re.findall(r"https?://[^\s\"'<>]+", node.value):
                if not _same_allowed_origin(url_match, origin):
                    issues.append("Code contains a URL outside the current recording origin.")
                    break
    if call_count == 0 or action_count == 0:
        issues.append("Record at least one supported browser action before downloading.")
    return CodegenValidationResult(not issues, tuple(dict.fromkeys(issues)))


def _effective_port(parsed) -> int:
    return parsed.port or (443 if parsed.scheme.casefold() == "https" else 80)


def _same_allowed_origin(value: str, origin: tuple[str, str, int]) -> bool:
    try:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").encode("idna").decode("ascii").casefold().rstrip(".")
        candidate = (parsed.scheme.casefold(), hostname, _effective_port(parsed))
        return (
            candidate == origin and parsed.username is None and parsed.password is None
            and not parsed.query and not parsed.fragment
            and not any(label in {"prod", "production"} for label in re.split(r"[^a-z0-9]+", hostname))
        )
    except (ValueError, UnicodeError, AttributeError):
        return False


def _valid_module_shape(tree: ast.Module) -> bool:
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    contexts = [node for node in tree.body if isinstance(node, ast.With)]
    if len(functions) != 1 or len(contexts) != 1:
        return False
    function = functions[0]
    if (function.name != "run" or len(function.args.args) != 1
            or function.args.args[0].arg != "playwright" or function.decorator_list
            or function.args.defaults or function.args.kw_defaults
            or function.args.vararg or function.args.kwarg):
        return False
    for statement in function.body:
        if isinstance(statement, ast.Assign):
            if (len(statement.targets) != 1 or not isinstance(statement.targets[0], ast.Name)
                    or statement.targets[0].id not in {"browser", "context", "page"}
                    or not isinstance(statement.value, ast.Call)):
                return False
        elif isinstance(statement, ast.Expr):
            if not isinstance(statement.value, ast.Call):
                return False
        elif isinstance(statement, (ast.Return, ast.Pass)):
            continue
        else:
            return False
    if any(not isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.With)) for node in tree.body):
        return False
    with_node = contexts[0]
    if len(with_node.items) != 1:
        return False
    item = with_node.items[0]
    context = item.context_expr
    if not (isinstance(context, ast.Call) and isinstance(context.func, ast.Name)
            and context.func.id == "sync_playwright" and not context.args and not context.keywords):
        return False
    if not (isinstance(item.optional_vars, ast.Name) and item.optional_vars.id == "playwright"):
        return False
    body = with_node.body
    return len(body) == 1 and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Call) \
        and isinstance(body[0].value.func, ast.Name) and body[0].value.func.id == "run" \
        and len(body[0].value.args) == 1 and isinstance(body[0].value.args[0], ast.Name) \
        and body[0].value.args[0].id == "playwright" and not body[0].value.keywords


def _valid_import(node: ast.Import | ast.ImportFrom) -> bool:
    if isinstance(node, ast.Import):
        return len(node.names) == 1 and node.names[0].name == "re" and node.names[0].asname is None
    return (
        node.level == 0 and node.module == "playwright.sync_api"
        and {item.name for item in node.names}.issubset({"Playwright", "sync_playwright", "expect"})
        and all(item.asname is None for item in node.names)
    )


def _literal_arguments(node: ast.Call) -> bool:
    return all(isinstance(arg, ast.Constant) and isinstance(arg.value, (str, bool, int)) for arg in node.args) \
        and all(keyword.arg is not None and isinstance(keyword.value, ast.Constant)
                and isinstance(keyword.value.value, (str, bool, int)) for keyword in node.keywords)


def _locator_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id == "page"
    if isinstance(node, ast.Attribute):
        return node.attr in _LOCATOR_PROPERTIES and _locator_expr(node.value) and not _is_page(node.value)
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and _locator_expr(node.func.value)):
        return False
    method = node.func.attr
    if method in _ALLOWED_LOCATORS:
        return _literal_arguments(node) and bool(node.args)
    if _is_page(node.func.value):
        return False
    if method == "nth":
        return (len(node.args) == 1 and isinstance(node.args[0], ast.Constant)
                and type(node.args[0].value) is int and not node.keywords)
    if method == "filter":
        return not node.args and bool(node.keywords) and all(
            item.arg in _FILTER_KEYWORDS and (
                (isinstance(item.value, ast.Constant) and isinstance(item.value.value, str))
                or _is_re_compile_call(item.value)
            ) for item in node.keywords
        )
    return False


def _is_page(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "page"


def _valid_call(node: ast.Call) -> tuple[bool, bool]:
    func = node.func
    if isinstance(func, ast.Name):
        if func.id == "sync_playwright":
            return not node.args and not node.keywords, False
        if func.id == "run":
            return len(node.args) == 1 and isinstance(node.args[0], ast.Name) and node.args[0].id == "playwright" and not node.keywords, False
        if func.id == "expect":
            return len(node.args) == 1 and _locator_expr(node.args[0]) and not node.keywords, False
        return False, False
    if not isinstance(func, ast.Attribute):
        return False, False
    method = func.attr
    receiver = func.value
    if method == "compile" and isinstance(receiver, ast.Name) and receiver.id == "re":
        return len(node.args) == 1 and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str) and not node.keywords, False
    if method == "launch" and isinstance(receiver, ast.Attribute) and isinstance(receiver.value, ast.Name) and receiver.value.id == "playwright" and receiver.attr in {"chromium", "firefox", "webkit"}:
        return not node.args and all(item.arg == "headless" and isinstance(item.value, ast.Constant) and item.value.value is False for item in node.keywords), False
    if method == "new_context" and isinstance(receiver, ast.Name) and receiver.id == "browser":
        return not node.args and not node.keywords, False
    if method == "new_page" and isinstance(receiver, ast.Name) and receiver.id == "context":
        return not node.args and not node.keywords, False
    if method == "close" and isinstance(receiver, ast.Name) and receiver.id in {"browser", "context"}:
        return not node.args and not node.keywords, False
    if method == "goto" and isinstance(receiver, ast.Name) and receiver.id == "page":
        return len(node.args) == 1 and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str) and not node.keywords, False
    if _locator_expr(node):
        return True, False
    if method in {"to_be_visible", "to_be_checked", "to_have_text", "to_contain_text", "to_have_value",
                  "to_have_url", "to_have_title", "to_match_aria_snapshot"} \
            and isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Name) \
            and receiver.func.id == "expect" and len(receiver.args) == 1 \
            and _locator_expr(receiver.args[0]) and not receiver.keywords:
        valid_argument = (
            not node.args and not node.keywords if method in {"to_be_visible", "to_be_checked"}
            else len(node.args) == 1 and (
                (isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str))
                or _is_re_compile_call(node.args[0])
            ) and not node.keywords
        )
        return valid_argument, True
    if method in _ALLOWED_ACTIONS and _locator_expr(receiver):
        if method in {"to_be_visible", "close"}:
            return not node.args and not node.keywords, method != "close"
        if method in {"click", "dblclick"}:
            return not node.args and all(
                item.arg == "button" and isinstance(item.value, ast.Constant)
                and item.value.value in {"left", "right", "middle"} for item in node.keywords
            ), True
        if method in {"check", "uncheck", "hover", "focus"}:
            return not node.args and not node.keywords, True
        if method in {"fill", "select_option", "press", "to_have_text", "to_contain_text", "to_have_value", "to_have_url", "to_have_title"}:
            return len(node.args) == 1 and _literal_arguments(node) and not node.keywords, True
    return False, False


def _is_re_compile_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name) and node.func.value.id == "re"
        and node.func.attr == "compile" and len(node.args) == 1
        and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
        and not node.keywords
    )


def _is_page_goto(node: ast.Call) -> bool:
    return (
        isinstance(node.func, ast.Attribute) and node.func.attr == "goto"
        and isinstance(node.func.value, ast.Name) and node.func.value.id == "page"
    )


def _is_sensitive_field_fill(node: ast.Call) -> bool:
    if not isinstance(node.func, ast.Attribute) or node.func.attr != "fill":
        return False
    expression = node.func.value
    while isinstance(expression, ast.Attribute):
        expression = expression.value
    while isinstance(expression, ast.Call):
        for item in (*expression.args, *(keyword.value for keyword in expression.keywords)):
            if isinstance(item, ast.Constant) and isinstance(item.value, str) and _SENSITIVE_FIELD.search(item.value):
                return True
        expression = expression.func.value if isinstance(expression.func, ast.Attribute) else None
        while isinstance(expression, ast.Attribute):
            expression = expression.value
    return False
