"""Deterministic, bounded project model shared by SmartTest-AI agents.

This module records source facts separately from behavioral hypotheses. It does
not execute project code and deliberately avoids guessing runtime contracts.
"""

from __future__ import annotations

import ast
import hashlib
import json
import sys
from pathlib import Path
from typing import Any


_BRANCH_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.IfExp)


def _decorator_name(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _fixture(node: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any] | None:
    decorator = next((item for item in node.decorator_list if _decorator_name(item) == "fixture"), None)
    if decorator is None:
        return None
    scope = "function"
    if isinstance(decorator, ast.Call):
        for keyword in decorator.keywords:
            if keyword.arg == "scope" and isinstance(keyword.value, ast.Constant):
                scope = str(keyword.value.value)
    dependencies = [arg.arg for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
                    if arg.arg not in {"self", "cls", "request"}]
    return {"name": node.name, "path": "", "line": node.lineno, "scope": scope,
            "dependencies": dependencies, "evidence": f"@pytest.fixture {node.name} at line {node.lineno}"}


def _function_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    try:
        args = ast.unparse(node.args)
    except Exception:
        args = ", ".join(arg.arg for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs))
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{node.name}({args}){returns}"


def _branch_record(node: ast.AST, relative: str, source: str, scope: ast.AST | None = None) -> dict[str, Any] | None:
    if not isinstance(node, _BRANCH_NODES):
        return None
    condition = getattr(node, "test", None)
    if condition is None:
        return None
    label = "if-expression" if isinstance(node, ast.IfExp) else "loop" if isinstance(node, (ast.For, ast.AsyncFor, ast.While)) else "if"
    record = {
        "file": relative,
        "line": getattr(node, "lineno", 0),
        "end_line": getattr(node, "end_lineno", getattr(node, "lineno", 0)),
        "kind": label,
        "condition": ast.unparse(condition),
        "evidence": f"{relative}:{getattr(node, 'lineno', 0)} {ast.unparse(condition)}",
        "source_excerpt": "\n".join(source.splitlines()[max(0, getattr(node, "lineno", 1) - 1):getattr(node, "end_lineno", getattr(node, "lineno", 1))])[:500],
    }
    samples = _condition_samples(condition, scope)
    record["sample_evidence"] = "stdlib_regex_static_candidate_evaluation" if samples and isinstance(condition, ast.Call) else "operator_satisfying_candidate_untyped" if (
        isinstance(condition, ast.Compare) and isinstance(condition.left, ast.Name)
        and len(condition.comparators) == 1 and isinstance(condition.comparators[0], ast.Name)
    ) else "literal_comparison_sample" if isinstance(condition, ast.Compare) else "no_sample_proven"
    if isinstance(node, ast.If):
        record["then_outcome"] = _branch_outcome(node.body)
        record["else_outcome"] = _branch_outcome(node.orelse)
        record["condition_samples"] = samples
        record["then_lines"] = sorted({line for statement in node.body for child in ast.walk(statement)
                                       for line in range(getattr(child, "lineno", 0), getattr(child, "end_lineno", getattr(child, "lineno", 0)) + 1) if line})
        record["else_lines"] = sorted({line for statement in node.orelse for child in ast.walk(statement)
                                       for line in range(getattr(child, "lineno", 0), getattr(child, "end_lineno", getattr(child, "lineno", 0)) + 1) if line})
        for side in ("true", "false"):
            sample = record["condition_samples"].get(side)
            outcome_key = "then_outcome" if side == "true" else "else_outcome"
            outcome = record[outcome_key]
            if sample and outcome.get("kind") == "return":
                expression_node = ast.parse(outcome.get("expression", "None"), mode="eval").body
                value = _static_value(expression_node, sample)
                if value is not None:
                    outcome["value_for_sample"] = value
    return record


def _branch_outcome(statements: list[ast.stmt]) -> dict[str, Any]:
    for statement in statements:
        nodes = [statement, *ast.walk(statement)]
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) and node is not statement:
                continue
            if isinstance(node, ast.Return):
                expression = ast.unparse(node.value) if node.value else "None"
                return {"kind": "return", "expression": expression,
                        "value": _static_value(node.value, {}) if node.value else None,
                        "evidence": f"return {expression}"}
            if isinstance(node, ast.Raise):
                expression = ast.unparse(node.exc) if node.exc else "bare raise"
                return {"kind": "raise", "expression": expression, "value": None,
                        "evidence": f"raise {expression}"}
    return {"kind": "unknown", "expression": "", "value": None, "evidence": "No direct return/raise was proven in this branch."}


def _static_value(node: ast.AST | None, bindings: dict[str, Any]) -> Any:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, int, float, bool, type(None))):
        return node.value
    if isinstance(node, ast.Name):
        return bindings.get(node.id)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _static_value(node.operand, bindings)
        if isinstance(value, (int, float)):
            return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp):
        left, right = _static_value(node.left, bindings), _static_value(node.right, bindings)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            try:
                if isinstance(node.op, ast.Add): return left + right
                if isinstance(node.op, ast.Sub): return left - right
                if isinstance(node.op, ast.Mult): return left * right
                if isinstance(node.op, ast.Div) and right: return left / right
                if isinstance(node.op, ast.FloorDiv) and right: return left // right
                if isinstance(node.op, ast.Mod) and right: return left % right
            except ArithmeticError:
                return None
    return None


def _condition_samples(condition: ast.AST, scope: ast.AST | None = None) -> dict[str, Any]:
    # For standard-library regex predicates with a literal local pattern,
    # evaluate a bounded, fixed candidate set without executing project code.
    if isinstance(condition, ast.Call) and len(condition.args) >= 2:
        method = condition.func.attr if isinstance(condition.func, ast.Attribute) else ""
        owner = condition.func.value.id if isinstance(condition.func, ast.Attribute) and isinstance(condition.func.value, ast.Name) else ""
        if owner == "re" and method in {"search", "match", "fullmatch"}:
            pattern_node, input_node = condition.args[:2]
            pattern = pattern_node.value if isinstance(pattern_node, ast.Constant) and isinstance(pattern_node.value, str) else None
            if pattern is None and isinstance(pattern_node, ast.Name) and scope is not None:
                matches = []
                direct_statements = set(scope.body)
                for statement in ast.walk(scope):
                    if getattr(statement, "lineno", 0) >= getattr(condition, "lineno", 0):
                        continue
                    targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target] if isinstance(statement, ast.AnnAssign) else []
                    if not any(isinstance(target, ast.Name) and target.id == pattern_node.id for target in targets):
                        continue
                    # Only linear, unconditional literal bindings are facts;
                    # a nested or dynamic rebinding makes the sample uncertain.
                    if statement not in direct_statements or not isinstance(statement.value, ast.Constant) or not isinstance(statement.value.value, str):
                        return {}
                    matches.append(statement)
                if matches:
                    pattern = max(matches, key=lambda item: item.lineno).value.value
            if pattern and isinstance(input_node, ast.Name):
                try:
                    import re
                    compiled = re.compile(pattern)
                    predicate = getattr(compiled, method)
                    pool = ("a", "a_a", "aa_bb", "A_A", "a_b_c", "", "0_0", "a-")
                    matching = next((value for value in pool if predicate(value)), None)
                    nonmatching = next((value for value in pool if not predicate(value)), None)
                    if matching is not None and nonmatching is not None:
                        return {"true": {input_node.id: matching}, "false": {input_node.id: nonmatching}}
                except (re.error, TypeError):
                    pass
    if not isinstance(condition, ast.Compare) or len(condition.ops) != 1 or len(condition.comparators) != 1:
        return {}
    left, right, op = condition.left, condition.comparators[0], condition.ops[0]
    if isinstance(left, ast.Name) and isinstance(right, ast.Name):
        if isinstance(op, ast.Lt): return {"true": {left.id: 0, right.id: 1}, "false": {left.id: 1, right.id: 0}}
        if isinstance(op, ast.LtE): return {"true": {left.id: 0, right.id: 0}, "false": {left.id: 1, right.id: 0}}
        if isinstance(op, ast.Gt): return {"true": {left.id: 1, right.id: 0}, "false": {left.id: 0, right.id: 1}}
        if isinstance(op, ast.GtE): return {"true": {left.id: 0, right.id: 0}, "false": {left.id: 0, right.id: 1}}
        if isinstance(op, ast.Eq): return {"true": {left.id: 0, right.id: 0}, "false": {left.id: 0, right.id: 1}}
        if isinstance(op, ast.NotEq): return {"true": {left.id: 0, right.id: 1}, "false": {left.id: 0, right.id: 0}}
        return {}
    if isinstance(left, ast.Name) and isinstance(right, ast.Constant):
        name, value, reversed_order = left.id, right.value, False
    elif isinstance(right, ast.Name) and isinstance(left, ast.Constant):
        name, value, reversed_order = right.id, left.value, True
    else:
        return {}
    if not isinstance(value, (int, float, str, bool, type(None))):
        return {}
    if reversed_order:
        op = {ast.Lt: ast.Gt, ast.LtE: ast.GtE, ast.Gt: ast.Lt, ast.GtE: ast.LtE}.get(type(op), type(op))()
    if isinstance(op, ast.Lt) and isinstance(value, (int, float)):
        return {"true": {name: value - 1}, "false": {name: value}}
    if isinstance(op, ast.LtE) and isinstance(value, (int, float)):
        return {"true": {name: value}, "false": {name: value + 1}}
    if isinstance(op, ast.Gt) and isinstance(value, (int, float)):
        return {"true": {name: value + 1}, "false": {name: value}}
    if isinstance(op, ast.GtE) and isinstance(value, (int, float)):
        return {"true": {name: value}, "false": {name: value - 1}}
    if isinstance(op, ast.Eq):
        alternate = (value + 1) if isinstance(value, (int, float)) and not isinstance(value, bool) else (not value) if isinstance(value, bool) else object()
        if type(alternate) is not object:
            return {"true": {name: value}, "false": {name: alternate}}
    if isinstance(op, ast.NotEq):
        alternate = (value + 1) if isinstance(value, (int, float)) and not isinstance(value, bool) else (not value) if isinstance(value, bool) else object()
        if type(alternate) is not object:
            return {"true": {name: alternate}, "false": {name: value}}
    return {}


def build_project_intelligence(
    root: str | Path,
    project_info: dict[str, Any],
    test_paths: list[Path],
    uncovered: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build an AST-backed inventory and fixture visibility map for this runner."""
    project_root = Path(root).resolve()
    source_files = list(project_info.get("source_files", []))[:500]
    uncovered_by_file = {str(item.get("file", "")): item for item in (uncovered or [])}
    modules: list[dict[str, Any]] = []
    branches: list[dict[str, Any]] = []
    imports: list[dict[str, Any]] = []
    parse_errors: list[dict[str, str]] = []

    for relative in source_files:
        path = project_root / relative
        if path.suffix != ".py" or not path.is_file():
            continue
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source, filename=relative)
        except (OSError, SyntaxError) as error:
            parse_errors.append({"file": relative, "error": f"{type(error).__name__}: {error}"[:300]})
            continue
        declarations = []
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}

        def enclosing_functions(node):
            scopes = []
            parent = parents.get(node)
            while parent:
                if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    scopes.append(parent)
                parent = parents.get(parent)
            return scopes

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nested_scopes = enclosing_functions(node)
                class_owner = parents.get(node)
                while class_owner and not isinstance(class_owner, ast.ClassDef):
                    class_owner = parents.get(class_owner)
                qualified_parts = [scope.name for scope in reversed(nested_scopes)]
                if class_owner:
                    qualified_parts.insert(0, class_owner.name)
                qualified_parts.append(node.name)
                declarations.append({
                    "kind": "async_function" if isinstance(node, ast.AsyncFunctionDef) else "function",
                    "name": node.name, "qualified_name": ".".join(qualified_parts),
                    "callable_visibility": "nested_helper" if nested_scopes else "public_callable",
                    "enclosing_public_callable": nested_scopes[-1].name if nested_scopes else None,
                    "line": node.lineno, "end_line": getattr(node, "end_lineno", node.lineno),
                    "signature": _function_signature(node), "decorators": [_decorator_name(d) for d in node.decorator_list],
                    "docstring": (ast.get_docstring(node) or "")[:300],
                })
            elif isinstance(node, ast.ClassDef):
                declarations.append({"kind": "class", "name": node.name, "line": node.lineno,
                                     "end_line": getattr(node, "end_lineno", node.lineno),
                                     "bases": [ast.unparse(base) for base in node.bases],
                                     "docstring": (ast.get_docstring(node) or "")[:300]})
            enclosing_scope = parents.get(node)
            while enclosing_scope and not isinstance(enclosing_scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                enclosing_scope = parents.get(enclosing_scope)
            branch = _branch_record(node, relative, source, enclosing_scope)
            if branch:
                owner = parents.get(node)
                if isinstance(node, ast.If) and not node.orelse and owner:
                    siblings = getattr(owner, "body", [])
                    try:
                        next_statement = siblings[siblings.index(node) + 1]
                    except (ValueError, IndexError):
                        next_statement = None
                    if isinstance(next_statement, (ast.Return, ast.Raise)):
                        branch["end_line"] = max(int(branch.get("end_line", 0)), int(getattr(next_statement, "end_lineno", next_statement.lineno)))
                        branch["else_lines"] = sorted(set(branch.get("else_lines", [])) | set(range(next_statement.lineno, getattr(next_statement, "end_lineno", next_statement.lineno) + 1)))
                        branch["else_outcome"] = _branch_outcome([next_statement])
                        sample = branch.get("condition_samples", {}).get("false")
                        if sample and branch["else_outcome"].get("kind") == "return":
                            expression_node = ast.parse(branch["else_outcome"].get("expression", "None"), mode="eval").body
                            value = _static_value(expression_node, sample)
                            if value is not None:
                                branch["else_outcome"]["value_for_sample"] = value
                while owner and not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    owner = parents.get(owner)
                if owner:
                    branch_callable = owner.name
                    scopes = enclosing_functions(owner)
                    public_owner = scopes[-1] if scopes else owner
                    function_name = public_owner.name
                    class_owner = parents.get(public_owner)
                    while class_owner and not isinstance(class_owner, ast.ClassDef):
                        class_owner = parents.get(class_owner)
                    if class_owner:
                        function_name = f"{class_owner.name}.{function_name}"
                    branch["target"] = f"{relative}::{function_name}"
                    branch["branch_callable"] = branch_callable
                    branch["nested_helper"] = bool(scopes)
                    branch["function_signature"] = _function_signature(public_owner)
                else:
                    branch["target"] = relative
                coverage = uncovered_by_file.get(relative, {})
                missing_lines = set(coverage.get("missing_lines", []))
                branch["uncovered_lines"] = sorted(line for line in missing_lines
                    if branch["line"] <= line <= branch["end_line"])
                branch["uncovered_true_lines"] = sorted(missing_lines.intersection(branch.get("then_lines", [])))
                branch["uncovered_false_lines"] = sorted(missing_lines.intersection(branch.get("else_lines", [])))
                branch["coverage_evidence"] = "uncovered" if branch["uncovered_lines"] else "not_identified_as_uncovered"
                branches.append(branch)
        imported: list[dict[str, str]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend({"module": alias.name, "kind": "import"} for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.append({"module": "." * (node.level or 0) + (node.module or ""), "kind": "from_import"})
        imports.extend({"file": relative, **item} for item in imported[:100])
        modules.append({"file": relative, "sha256": hashlib.sha256(source.encode()).hexdigest(),
                        "declarations": declarations[:300], "imports": imported[:100],
                        "evidence": "parsed_source_ast"})

    # Pytest places generated tests under tests/smarttest_generated. Only
    # conftest files on that path's ancestor chain provide globally available
    # project fixtures to the generated module. Test-module fixtures are local.
    generated_test_dir = project_root / "tests" / "smarttest_generated"
    fixture_files = [project_root / "conftest.py", project_root / "tests" / "conftest.py"]
    accessible_fixtures: list[dict[str, Any]] = []
    fixture_inventory: list[dict[str, Any]] = []
    for path in sorted({p.resolve() for p in fixture_files if p.is_file()}):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
        except (OSError, SyntaxError) as error:
            parse_errors.append({"file": str(path.relative_to(project_root)), "error": f"{type(error).__name__}: {error}"[:300]})
            continue
        relative = path.relative_to(project_root).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            item = _fixture(node)
            if not item:
                continue
            item["path"] = relative
            item["visibility"] = "accessible_to_generated_suite"
            fixture_inventory.append(item)
            accessible_fixtures.append(item)

    local_fixture_paths = {Path(item).resolve() for item in test_paths if Path(item).name != "conftest.py"}
    local_fixtures: list[dict[str, Any]] = []
    for path in sorted(local_fixture_paths):
        if not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                item = _fixture(node)
                if item:
                    item["path"] = path.relative_to(project_root).as_posix()
                    item["visibility"] = "module_local_not_reusable_by_generated_suite"
                    local_fixtures.append(item)
                    fixture_inventory.append(item)

    tests: list[dict[str, Any]] = []
    for path in test_paths[:500]:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                tests.append({"name": node.name, "file": path.relative_to(project_root).as_posix(),
                              "line": node.lineno, "fixtures": [arg.arg for arg in node.args.args],
                              "evidence": "parsed_existing_pytest_ast"})

    uncovered_records = []
    for item in (uncovered or [])[:100]:
        uncovered_records.append({"file": item.get("file"), "missing_lines": item.get("missing_lines", [])[:100],
                                  "missing_branches": item.get("missing_branches", [])[:100],
                                  "evidence": "coverage_json"})
    return {
        "schema_version": 1,
        "project": project_info.get("name", project_root.name),
        "runner": {"adapter": project_info.get("adapter", "python"), "test_runner": "pytest",
                   "generated_test_path": "tests/smarttest_generated", "evidence": "PythonAdapter and generic_runner"},
        "architecture": {"source_files": len(modules), "modules": modules[:300], "entry_points": project_info.get("entry_points", []),
                         "frameworks_detected": project_info.get("frameworks", []), "evidence": "project inventory and parsed source AST"},
        "branches": branches[:1000],
        "imports": imports[:2000],
        "dependencies": {"manifests": [name for name in project_info.get("config_files", [])
                                          if Path(name).name.startswith("requirements") or Path(name).name in {"pyproject.toml", "setup.cfg", "Pipfile", "poetry.lock", "uv.lock", "pdm.lock"}],
                          "stdlib_modules": sorted({item["module"].split(".")[0] for item in imports
                              if item["module"].split(".")[0] in getattr(sys, "stdlib_module_names", set())}),
                          "third_party_import_roots": sorted({item["module"].lstrip(".").split(".")[0] for item in imports
                              if item["module"] and item["module"].lstrip(".").split(".")[0] not in getattr(sys, "stdlib_module_names", set())})},
        "configurations": project_info.get("config_files", []),
        "tests": tests[:2000],
        "fixtures": {"accessible_to_generated_suite": accessible_fixtures,
                     "module_local_not_reusable": local_fixtures, "inventory": fixture_inventory},
        "coverage_gaps": uncovered_records,
        "parse_errors": parse_errors,
        "uncertainties": ["Dynamic imports, runtime registration, plugin-provided fixtures and behavior not explicit in source are not proven by this static inventory.", "Inputs synthesized for comparisons between two untyped parameters are operator-satisfying candidates, not proof of runtime parameter types."],
    }


def compact_project_intelligence(model: dict[str, Any], *, max_chars: int = 7_000) -> str:
    """Render a deterministic prompt handoff within a stable size bound."""
    compact = {
        "project": model.get("project"), "architecture": model.get("architecture", {}),
        "branches": model.get("branches", [])[:80], "imports": model.get("imports", [])[:100],
        "dependencies": model.get("dependencies", {}), "configurations": model.get("configurations", []),
        "tests": model.get("tests", [])[:120], "fixtures": model.get("fixtures", {}),
        "coverage_gaps": model.get("coverage_gaps", [])[:50], "uncertainties": model.get("uncertainties", []),
    }
    rendered = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if len(rendered) <= max_chars:
        return rendered
    compact["branches"] = compact["branches"][:30]
    compact["imports"] = compact["imports"][:40]
    compact["tests"] = compact["tests"][:50]
    compact["fixtures"] = {key: value[:40] if isinstance(value, list) else value for key, value in compact["fixtures"].items()}
    rendered = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    return rendered[:max_chars]

