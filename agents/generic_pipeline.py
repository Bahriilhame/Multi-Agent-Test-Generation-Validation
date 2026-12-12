"""Project-agnostic agent nodes for the generic Python workflow."""

from __future__ import annotations

import ast
import builtins
import fnmatch
import hashlib
import json
import os
import re
import symtable
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from adapters import available_adapters, detect_project, get_adapter
from sandbox.dependency_image import IMPORT_TO_DISTRIBUTION, _project_dependencies, _uses_compatible_local_runner, build_project_image
from sandbox.generic_runner import (
    ensure_runner_image,
    run_in_docker,
    summarize_failure_details,
)
from tools.agent_contracts import (
    AgentTrace,
    extract_test_types,
    validate_critic_assessment,
    validate_execution_result,
    validate_generated_suite,
    validate_generated_test_types,
    validate_project_analysis,
)
from tools.critic_schema import (
    critic_response_json_schema,
    deterministic_independence_score,
    validate_critic_response,
)
from tools.llm_client import ask_llm
from tools.llm_usage import begin_capture, end_capture
from tools.ollama_json import ask_llm_json
from tools.agent_runtime import agent_profile, configure_prompt
from tools.problem_ledger import build_problem_ledger
from tools.project_intelligence import (
    build_project_intelligence,
    compact_project_intelligence,
    enrich_project_intelligence,
    resolve_test_environment,
    _pytest_function_patterns,
)
from tools.prompt_templates import (
    build_analyst_prompt,
    build_generic_critic_prompt,
    build_generic_generation_prompt,
)


def _record_phase(state: dict[str, Any], node: str, status: str, detail: str | None = None) -> None:
    run_dir = state.get("run_dir")
    if not run_dir:
        return
    folder = Path(run_dir)
    folder.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC)
    event = {
        "timestamp": timestamp.isoformat(),
        "node": node,
        "status": status,
        "iteration": int(state.get("iteration", 0)),
    }
    if detail:
        event["detail"] = detail
    events_path = folder / "events.jsonl"
    if status in {"completed", "failed"} and events_path.is_file():
        try:
            prior = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            started = next((item for item in reversed(prior) if item.get("node") == node and item.get("status") == "started"), None)
            if started and started.get("timestamp"):
                event["duration_seconds"] = round(max(0.0, (timestamp - datetime.fromisoformat(started["timestamp"])).total_seconds()), 3)
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    with events_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        stream.flush()


def _provider_status_callback(state: dict[str, Any], role: str):
    def record(payload: dict[str, Any]) -> None:
        delay = float(payload.get("delay_seconds", 0))
        detail = str(payload.get("detail") or payload.get("kind") or "provider retry")
        status = "waiting_provider" if payload.get("kind") == "quota_preflight" else "retry_wait"
        _record_phase(state, role, status, detail)
    return record


def _repair_unambiguous_test_markers(code: str, state: dict[str, Any]) -> str | None:
    """Add or correct pytest type markers only when one plan scenario proves the type."""
    if not state.get("require_test_type_markers"):
        return None
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    scopes = [(None, node) for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    scopes.extend((parent.name, child) for parent in tree.body if isinstance(parent, ast.ClassDef)
                  for child in parent.body if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)))
    for _scope, node in scopes:
        if not node.name.startswith("test_"):
            continue
        marker_names = []
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(target, ast.Attribute) and target.attr in {"unit", "integration", "smarttest_unit", "smarttest_integration"}:
                marker_names.append(target.attr)
        if len(marker_names) > 1 or (marker_names and marker_names[0] not in {"smarttest_unit", "smarttest_integration"}):
            return None
    tests = [node for _scope, node in scopes if node.name.startswith("test_")]
    if not tests:
        return None
    scenarios = (state.get("analysis_plan") or {}).get("test_plan", [])
    planned_types = {item.get("test_type") for item in scenarios if item.get("test_type") in {"unit", "integration"}}
    imported_targets: dict[str, str] = {}
    for item in tree.body:
        if isinstance(item, ast.ImportFrom):
            module = (item.module or "").replace(".", "/") + ".py"
            for alias in item.names:
                imported_targets[alias.asname or alias.name] = f"{module}::{alias.name}"
        elif isinstance(item, ast.Import):
            for alias in item.names:
                imported_targets[alias.asname or alias.name.split(".")[0]] = alias.name.replace(".", "/") + ".py"
    inferred: dict[ast.AST, str] = {}
    for test in tests:
        class_by_variable: dict[str, str] = {}
        calls = [item for item in ast.walk(test) if isinstance(item, ast.Call)]
        for item in ast.walk(test):
            if isinstance(item, (ast.Assign, ast.AnnAssign)) and isinstance(item.value, ast.Call) and isinstance(item.value.func, ast.Name):
                names = item.targets if isinstance(item, ast.Assign) else [item.target]
                class_name = item.value.func.id
                for target in names:
                    if isinstance(target, ast.Name):
                        class_by_variable[target.id] = class_name
        targets = set()
        for call in calls:
            if isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name):
                owner = call.func.value.id
                class_name = class_by_variable.get(owner)
                if class_name:
                    targets.add(f"::{class_name}.{call.func.attr}")
                module_target = imported_targets.get(owner)
                if module_target and "::" not in module_target:
                    targets.add(f"{module_target}::{call.func.attr}")
            elif isinstance(call.func, ast.Name) and call.func.id in imported_targets:
                targets.add(imported_targets[call.func.id])
        matched_types = {
            item.get("test_type") for item in scenarios
            if item.get("test_type") in {"unit", "integration"}
            and any(str(item.get("target", "")).endswith(target) for target in targets)
        }
        if len(matched_types) == 1:
            inferred[test] = matched_types.pop()
    fallback_kind = next(iter(planned_types)) if len(planned_types) == 1 else None
    lines = code.splitlines()
    changed = False
    for node in sorted(tests, key=lambda item: item.lineno, reverse=True):
        marker_nodes = []
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(target, ast.Attribute) and target.attr in {"smarttest_unit", "smarttest_integration", "unit", "integration"}:
                marker_nodes.append((decorator, target.attr))
        kind = inferred.get(node)
        if kind is None and not marker_nodes:
            kind = fallback_kind
        if kind not in {"unit", "integration"}:
            continue
        if marker_nodes:
            decorator, marker_name = marker_nodes[0]
            current_kind = "integration" if marker_name.endswith("integration") else "unit"
            if current_kind == kind:
                continue
            lines[decorator.lineno - 1] = " " * node.col_offset + f"@pytest.mark.smarttest_{kind}"
            changed = True
        else:
            start = min((decorator.lineno for decorator in node.decorator_list), default=node.lineno) - 1
            lines.insert(start, " " * node.col_offset + f"@pytest.mark.smarttest_{kind}")
            changed = True
    if not changed:
        return None
    repaired = "\n".join(lines)
    repaired_tree = ast.parse(repaired)
    has_pytest = any(isinstance(node, ast.Import) and any(alias.name == "pytest" for alias in node.names) for node in repaired_tree.body)
    has_pytest_from = any(isinstance(node, ast.ImportFrom) and node.module == "pytest" for node in repaired_tree.body)
    if not (has_pytest or has_pytest_from):
        index = 0
        if repaired_tree.body and isinstance(repaired_tree.body[0], ast.Expr) and isinstance(repaired_tree.body[0].value, ast.Constant) and isinstance(repaired_tree.body[0].value.value, str):
            index = repaired_tree.body[0].end_lineno
        while index < len(repaired_tree.body) and isinstance(repaired_tree.body[index], ast.ImportFrom) and repaired_tree.body[index].module == "__future__":
            index = repaired_tree.body[index].end_lineno
        lines = repaired.splitlines()
        lines.insert(index, "import pytest")
        repaired = "\n".join(lines)
    validate_generated_test_types(repaired)
    return repaired


def _ground_analysis_plan(plan: dict[str, Any], root: Path, intelligence: dict[str, Any]) -> dict[str, Any]:
    """Upgrade only Analyst claims proved by exact branch, signature and fixture evidence."""
    result = dict(plan)
    scenarios = [dict(item) for item in plan.get("test_plan", []) if isinstance(item, dict)]
    branches = intelligence.get("branches", [])
    modules = {item.get("file"): item for item in intelligence.get("architecture", {}).get("modules", [])}
    fixtures = intelligence.get("fixtures", {}).get("accessible_to_generated_suite", [])
    database_fixtures = [item for item in fixtures if "database" in item.get("resource_kinds", [])]
    for scenario in scenarios:
        target = str(scenario.get("target", ""))
        branch = next((item for item in branches if item.get("target") == target
                       and str(scenario.get("evidence", "")) in {str(item.get("condition", "")), str(item.get("evidence", ""))}), None)
        if branch is not None:
            outcome = branch.get("then_outcome", {})
            if outcome.get("kind") == "return" and outcome.get("expression") == "None":
                scenario["expected_behavior"] = (
                    f"When `{branch.get('condition')}` is true, the source returns None (`{outcome.get('evidence', 'return None')}`). "
                    "Use the isolated test fixture to produce a lookup with no matching model."
                )
                scenario["oracle_confidence"] = "source_evaluated"
                scenario["oracle_evidence"] = outcome.get("evidence")
            elif outcome.get("kind") == "raise":
                scenario["oracle_confidence"] = "source_evaluated"
                scenario["oracle_evidence"] = outcome.get("evidence")
            elif scenario.get("oracle_confidence") == "uncertain":
                excerpt = str(branch.get("source_excerpt", ""))
                signature = str(branch.get("function_signature", ""))
                condition = str(branch.get("condition", ""))
                # A source-proven ORM predicate feeding a typed list-returning query
                # establishes filtering semantics without guessing the data oracle.
                if (".where(" in excerpt and "==" in excerpt and "-> list[" in signature
                        and re.search(r"\b[A-Za-z_]\w*\s+is\s+not\s+None\b", condition)):
                    parameter = condition.split(" is ", 1)[0]
                    scenario["expected_behavior"] = (
                        f"When `{parameter}` is supplied, the source adds the exact predicate `{excerpt.splitlines()[-1].strip()}` "
                        "before executing the query and returns the materialized matching rows. Seed distinct values in the isolated database fixture."
                    )
                    scenario["oracle_confidence"] = "source_evaluated"
                    scenario["oracle_evidence"] = excerpt.splitlines()[-1].strip()
        file_name, _, qualified = target.partition("::")
        module = modules.get(file_name, {})
        imports = {str(item.get("module", "")).lstrip(".").split(".", 1)[0]
                   for item in module.get("imports", []) if item.get("module")}
        declarations = {str(item.get("qualified_name", item.get("name", ""))): item
                        for item in module.get("declarations", [])}
        async_session_contract = "sqlalchemy" in imports and any(
            "AsyncSession" in str(item.get("signature", ""))
            for name, item in declarations.items() if name.endswith(".__init__")
        )
        if async_session_contract and database_fixtures:
            fixture = next((item for item in database_fixtures if item.get("name") in scenario.get("dependencies", [])), database_fixtures[0])
            scenario["test_type"] = "integration"
            scenario["dependencies"] = list(dict.fromkeys([*scenario.get("dependencies", []), fixture["name"]]))
            if scenario.get("oracle_confidence") == "source_evaluated" and branch is not None and branch.get("then_outcome", {}).get("expression") == "None":
                scenario["inputs"] = f"Use `{fixture['name']}` and query a key with no corresponding row in the isolated test database."
            scenario["mocking_strategy"] = (
                f"Use the visible isolated database fixture `{fixture['name']}` and the real persistence adapter; do not mock the database boundary."
            )
            scenario["interaction_evidence"] = {
                "target_module_imports": "sqlalchemy", "fixture": fixture["name"],
                "fixture_resource_kinds": fixture.get("resource_kinds", []),
                "evidence": "AST imports/signature plus statically inspected pytest fixture resource",
            }
        scenario.setdefault("test_type", "unit")
    result["test_plan"] = scenarios
    return result


def _record_llm_call(run_dir: str | Path, agent: str, iteration: int, *, prompt_chars: int | None = None, max_output_tokens: int | None = None) -> int:
    """Persist actual LLM calls immediately so failed nodes cannot undercount usage."""
    folder = Path(run_dir)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "llm_calls.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"calls": []}
    except (OSError, json.JSONDecodeError):
        data = {"calls": []}
    calls = data.get("calls", [])
    calls.append({"agent": agent, "iteration": iteration, "timestamp": datetime.now(UTC).isoformat(),
                  "duration_seconds": None, "outcome": "running", "attempt": 1,
                  "prompt_chars": prompt_chars, "response_chars": None,
                  "max_output_tokens": max_output_tokens, "output_tokens": None})
    data = {"total": len(calls), "calls": calls}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(calls)


def _record_llm_completion(run_dir: str | Path, call_number: int, duration: float, outcome: str, *, response_chars: int | None = None, error_type: str | None = None, error_detail: str | None = None, usage: dict[str, Any] | None = None) -> None:
    path = Path(run_dir) / "llm_calls.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        calls = data.get("calls", [])
        if 1 <= call_number <= len(calls):
            calls[call_number - 1].update({"duration_seconds": round(duration, 3), "outcome": outcome,
                                          "response_chars": response_chars, "error_type": error_type,
                                          "error_detail": error_detail[:1800] if error_detail else None})
            if usage:
                calls[call_number - 1].update(usage)
                generated = usage.get("output_tokens")
                generation_ns = usage.get("generation_duration_ns")
                if isinstance(generated, (int, float)) and isinstance(generation_ns, (int, float)) and generation_ns > 0:
                    calls[call_number - 1]["generation_tokens_per_second"] = round(float(generated) * 1_000_000_000 / float(generation_ns), 3)
                prompt_tokens = usage.get("prompt_tokens")
                prompt_ns = usage.get("prompt_eval_duration_ns")
                if isinstance(prompt_tokens, (int, float)) and isinstance(prompt_ns, (int, float)) and prompt_ns > 0:
                    calls[call_number - 1]["prompt_tokens_per_second"] = round(float(prompt_tokens) * 1_000_000_000 / float(prompt_ns), 3)
            data["total"] = len(calls)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except (OSError, json.JSONDecodeError, TypeError):
        return


def _timed_llm_call(function, *args, run_dir: str | Path, call_number: int, **kwargs):
    started = time.perf_counter()
    outcome = "completed"
    response_chars = None
    error_type = None
    error_detail = None
    usage, usage_token = begin_capture()
    try:
        result = function(*args, **kwargs)
        response_chars = len(result) if isinstance(result, str) else None
        return result
    except Exception as error:
        outcome = "failed"
        error_type = type(error).__name__
        error_detail = str(error)
        raise
    finally:
        end_capture(usage_token)
        _record_llm_completion(run_dir, call_number, time.perf_counter() - started, outcome,
                               response_chars=response_chars, error_type=error_type, error_detail=error_detail, usage=usage)


def _decode_json_object(raw: str) -> dict[str, Any]:
    """Decode the response's root JSON object; never salvage an inner fragment."""
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", str(raw), flags=re.IGNORECASE)
    decoder = json.JSONDecoder()
    offset = text.find("{")
    if offset < 0:
        raise ValueError("Response contains no JSON object.")
    try:
        value, _ = decoder.raw_decode(text[offset:])
    except json.JSONDecodeError as error:
        raise ValueError(f"Response root JSON object is incomplete or invalid: {error.msg}.") from error
    if not isinstance(value, dict):
        raise ValueError("Response root JSON value is not an object.")
    return value


def _remaining_workflow_seconds(state: dict[str, Any]) -> float | None:
    started = state.get("workflow_started_at")
    budget = state.get("workflow_timeout_seconds")
    if not started or not budget:
        return None
    return max(0.0, float(budget) - (datetime.now(UTC) - datetime.fromisoformat(started)).total_seconds())


def _bounded_llm_timeout(state: dict[str, Any], requested: int) -> int:
    remaining = _remaining_workflow_seconds(state)
    if remaining is None:
        return requested
    if remaining < 10:
        raise TimeoutError("Global workflow timeout leaves less than 10 seconds for an LLM call.")
    return max(10, min(requested, int(remaining)))


def _bounded_repair_timeout(state: dict[str, Any], default_seconds: int = 600) -> int:
    """Let repair calls use the configured model budget; don't retry on a false short deadline."""
    return _bounded_llm_timeout(state, max(10, int(os.getenv("SMARTTEST_LLM_REPAIR_TIMEOUT_SECONDS", str(default_seconds)))))


def _bounded_runner_timeout(state: dict[str, Any], requested: int) -> int:
    remaining = _remaining_workflow_seconds(state)
    if remaining is None:
        return requested
    if remaining < 1:
        raise TimeoutError("Global workflow timeout expired before Docker execution.")
    return max(1, min(requested, int(remaining)))


def _uncovered_from_coverage(coverage: dict[str, Any]) -> list[dict[str, Any]]:
    uncovered = []
    for filename, data in (coverage.get("files") or {}).items():
        lines = data.get("missing_lines", [])
        branches = data.get("missing_branches", [])
        functions = []
        for name, fn in data.get("functions", {}).items():
            summary = fn.get("summary", {})
            missing_lines = fn.get("missing_lines", [])
            missing_branches = fn.get("missing_branches", [])
            if summary.get("missing_lines", 0) or summary.get("missing_branches", 0):
                functions.append({
                    "name": name,
                    "missing_lines": missing_lines,
                    "missing_branches": missing_branches,
                    "priority": summary.get("missing_lines", 0) + summary.get("missing_branches", 0),
                })
        functions.sort(key=lambda function: (-function["priority"], function["name"]))
        if lines or branches:
            uncovered.append({
                "file": filename,
                "missing_lines": lines,
                "missing_branches": branches,
                "functions": functions,
                "priority": len(lines) + len(branches),
            })
    uncovered.sort(key=lambda item: (-item["priority"], item["file"]))
    return uncovered


def _is_unimplemented_function(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Detect explicit implementation placeholders without guessing from return values."""
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    return len(body) == 1 and (
        isinstance(body[0], ast.Pass)
        or isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and body[0].value is Ellipsis
        or isinstance(body[0], ast.Raise) and isinstance(body[0].exc, ast.Call)
        and isinstance(body[0].exc.func, ast.Name) and body[0].exc.func.id == "NotImplementedError"
    )


def _unimplemented_functions(root: Path, relative_paths: list[str]) -> list[dict[str, Any]]:
    found = []
    for relative in relative_paths:
        path = root / relative
        if path.suffix != ".py" or not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_unimplemented_function(node):
                found.append({"name": node.name, "file": relative, "line": node.lineno, "reason": "explicit implementation placeholder"})
    return found


def _calls_unimplemented(test_node: ast.AST, unimplemented: list[dict[str, Any]], module: ast.Module | None = None) -> list[str]:
    paths: dict[str, set[str]] = {}
    for item in unimplemented:
        relative = Path(item["file"]).with_suffix("").as_posix().replace("/", ".")
        paths.setdefault(item["name"], set()).update({relative, relative.rsplit(".", 1)[-1]})
    if not paths:
        return []
    imports: dict[str, set[str]] = {}
    if module is not None:
        for node in module.body:
            if isinstance(node, ast.ImportFrom):
                imported_module = node.module or ""
                for alias in node.names:
                    local = alias.asname or alias.name
                    if alias.name in paths:
                        imports.setdefault(local, set()).add(imported_module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    local = alias.asname or alias.name.split(".", 1)[0]
                    imports.setdefault(local, set()).add(alias.name)
    hits = set()
    for call in ast.walk(test_node):
        if not isinstance(call, ast.Call):
            continue
        if isinstance(call.func, ast.Name) and call.func.id in paths:
            candidate = call.func.id
            modules = imports.get(candidate)
            if modules is None and len(paths[candidate]) > 2:
                continue
            if modules is None or any(any(path == imported or path.endswith("." + imported) or imported.endswith("." + path) for path in paths[candidate]) for imported in modules):
                hits.add(candidate)
        elif isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name):
            candidate = call.func.attr
            if candidate in paths and any(
                path == imported or path.endswith("." + imported) or imported.endswith("." + path)
                for imported in imports.get(call.func.value.id, set()) for path in paths[candidate]
            ):
                hits.add(candidate)
    return sorted(hits)


def _line_coverage(totals: dict[str, Any]) -> float | None:
    """Return statement/line coverage; Coverage.py percent_covered is combined with branches."""
    value = totals.get("percent_statements_covered")
    if isinstance(value, (int, float)):
        return float(value)
    covered, count = totals.get("covered_lines"), totals.get("num_statements")
    if isinstance(covered, (int, float)) and isinstance(count, (int, float)) and count:
        return round(100 * covered / count, 2)
    # Legacy summaries may contain only the combined ratio; retain it as a
    # conservative fallback while preserving the distinction when raw data exists.
    value = totals.get("percent_covered")
    return float(value) if isinstance(value, (int, float)) else None


def _coverage_is_saturated(coverage: dict[str, Any], baseline_exit_code: int) -> bool:
    totals = coverage.get("totals", {})
    if baseline_exit_code != 0 or not totals or totals.get("num_statements", 0) == 0:
        return False
    line_complete = float(_line_coverage(totals) or 0) >= 99.999
    branch_total = int(totals.get("num_branches", 0))
    branch_complete = branch_total == 0 or float(totals.get("percent_branches_covered", 0)) >= 99.999
    return line_complete and branch_complete


def analyze_node(state: dict[str, Any]) -> dict[str, Any]:
    workflow_started_at = state.get("workflow_started_at") or datetime.now(UTC).isoformat()
    workflow_state = {**state, "workflow_started_at": workflow_started_at}
    root = Path(state["project_path"]).expanduser().resolve()
    info = detect_project(root)
    adapter = get_adapter(info.adapter) if info.supported else None
    if adapter is None:
        raise ValueError(info.unsupported_reason or f"No executable adapter for {info.languages}")
    if not adapter.generic_workflow:
        raise ValueError(
            f"Adapter {adapter.adapter_id!r} can inventory this project, but the existing "
            "multi-agent generator/critic workflow does not yet implement its language-specific contracts. "
            "No test generation or execution was attempted."
        )
    run_dir = Path(state["run_dir"])
    _record_phase(state, "project_discovery", "started", "Inventaire statique des sources, tests, documentation et configurations")
    test_paths = adapter.discover_tests(root)
    project_intelligence = build_project_intelligence(root, info.to_dict(), test_paths)
    preflight_intelligence_path = run_dir / "project_intelligence.pre_environment.json"
    preflight_intelligence_path.parent.mkdir(parents=True, exist_ok=True)
    preflight_intelligence_path.write_text(json.dumps(project_intelligence, ensure_ascii=False, indent=2), encoding="utf-8")
    _record_phase(
        state, "project_discovery", "completed",
        f"{len(project_intelligence['architecture']['modules'])} module(s), "
        f"{len(test_paths)} fichier(s) de tests, "
        f"{len(project_intelligence['project_context']['documentation'])} document(s) inspecté(s) · "
        "aucune commande documentée n’a été exécutée",
    )
    _record_phase(state, "environment_preflight", "started", "Analyse statique des Settings et fixtures avant Pytest")
    environment_plan = resolve_test_environment(root, project_intelligence, test_paths)
    environment_llm_calls = 0
    unresolved_database_fields = [item for item in environment_plan["blockers"]
        if str(item.get("environment_name", "")).upper().endswith(("DATABASE_URL", "DB_URL"))]
    analyst_call_budget = int(state.get("max_llm_calls", max(8, int(state.get("max_iterations", 2)) * 8)))
    if (unresolved_database_fields and environment_plan.get("configuration_candidates")
            and int(state.get("llm_calls", 0)) < analyst_call_budget):
        # Existing Analyst is a bounded interpreter for ambiguous fixture names;
        # it can only select an observed SQLite fixture variable, never provide a value.
        try:
            profile = agent_profile("analyst", workflow_state)
            candidates = environment_plan["configuration_candidates"]
            required = [item["environment_name"] for item in unresolved_database_fields]
            prompt = (
                "Select only mappings supported by the supplied static evidence. Return JSON: "
                '{"mappings":[{"environment_name":"...","test_setting":"..."}]}. '
                "Never invent values, production endpoints, credentials, or commands. A test_setting must exactly "
                "match one listed SQLite fixture variable. Leave uncertain fields unmapped.\n"
                + json.dumps({"required_settings": required, "sqlite_test_fixtures": candidates}, ensure_ascii=False)
            )
            prompt, prompt_meta = configure_prompt(prompt, "analyst", profile)
            prompt_dir = run_dir / "prompts"
            prompt_dir.mkdir(parents=True, exist_ok=True)
            (prompt_dir / "analyst_environment_preflight.txt").write_text(prompt, encoding="utf-8")
            _record_phase(state, "analyst", "started", "Interprétation bornée des fixtures de test pour une configuration ambiguë")
            call_number = _record_llm_call(run_dir, "analyst_environment_preflight", int(state.get("iteration", 0)),
                                          prompt_chars=len(prompt), max_output_tokens=min(int(profile["max_output_tokens"]), 220))
            timeout = _bounded_llm_timeout(workflow_state, int(profile["timeout_seconds"]))
            raw = _timed_llm_call(
                ask_llm_json, prompt, run_dir=run_dir, call_number=call_number,
                timeout_seconds=timeout, wall_timeout_seconds=timeout,
                max_output_tokens=min(int(profile["max_output_tokens"]), 220), model_name=profile["model"],
                num_ctx=profile["num_ctx"], num_thread=profile["num_thread"], keep_alive=profile["keep_alive"],
                provider=profile["provider"], base_url=profile["base_url"], api_key_env=profile["api_key_env"],
                api_key_ref=profile.get("api_key_ref"), temperature=0, top_p=profile.get("top_p"),
                provider_status_callback=_provider_status_callback(state, "analyst"),
                reasoning_effort=profile.get("reasoning_effort"),
            )
            response = _decode_json_object(raw)
            allowed_settings = {item["test_setting"] for item in candidates}
            allowed_fields = set(required)
            mappings = {str(item.get("environment_name")): str(item.get("test_setting"))
                        for item in response.get("mappings", []) if isinstance(item, dict)
                        and item.get("environment_name") in allowed_fields
                        and item.get("test_setting") in allowed_settings}
            environment_plan = resolve_test_environment(root, project_intelligence, test_paths, mappings)
            environment_plan["analyst_interpretation"] = {
                "used": True, "profile_model": profile["model"], "prompt_chars": len(prompt),
                "prompt_compacted": prompt_meta["prompt_truncated"],
                "approved_mappings": mappings, "proposals_validated_against_static_sqlite_fixtures": True,
            }
            environment_llm_calls = 1
            _record_phase(state, "analyst", "completed", f"{len(mappings)} correspondance(s) validée(s) contre les fixtures SQLite du projet")
        except Exception as error:  # LLM is optional; unresolved settings remain a clear preflight blocker.
            environment_plan["analyst_interpretation"] = {"used": True, "status": "unavailable_or_invalid",
                                                           "error": f"{type(error).__name__}: {error}"[:500]}
            _record_phase(state, "analyst", "failed", f"Interprétation indisponible · {type(error).__name__}: {error}")
    elif unresolved_database_fields and environment_plan.get("configuration_candidates"):
        environment_plan["analyst_interpretation"] = {"used": False, "status": "llm_call_budget_exhausted"}
    project_intelligence["environment_preparation"] = {key: value for key, value in environment_plan.items() if key != "values"}
    (run_dir / "environment_preparation.json").write_text(
        json.dumps({key: value for key, value in environment_plan.items() if key != "values"}
                   | {"resolved_variable_names": sorted(environment_plan["values"])}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if environment_plan["blockers"]:
        details = "; ".join(f"{item['environment_name']} ({item.get('source')}:{item.get('line')})" for item in environment_plan["blockers"])
        _record_phase(state, "environment_preflight", "failed", f"Configuration de test non résolue : {details}")
        error = RuntimeError("Required test environment configuration could not be resolved safely: " + details)
        error.category = "environment_configuration"
        error.phase = "pre_baseline_preflight"
        error.state_update = {
            "project_info": info.to_dict(), "adapter": adapter.adapter_id,
            "project_intelligence": project_intelligence,
            "project_intelligence_context": compact_project_intelligence(project_intelligence),
            "project_structure": {"source_files": info.source_files, "test_files": [str(path.relative_to(root)) for path in test_paths], "config_files": info.config_files},
            "environment_plan": {key: value for key, value in environment_plan.items() if key != "values"},
            "baseline_results": {"execution_status": "environment_error", "collected": 0, "exit_code": None},
            "llm_calls": int(state.get("llm_calls", 0)) + environment_llm_calls,
        }
        (run_dir / "stop_reason.json").write_text(json.dumps({
            "reason": "environment_preflight_blocked", "detail": details,
            "timestamp": datetime.now(UTC).isoformat(), "iteration": int(state.get("iteration", 0)),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        raise error
    _record_phase(state, "environment_preflight", "completed",
                  f"{len(environment_plan['decisions'])} paramètre(s) de test résolu(s); valeurs masquées")
    requested_image = state.get("docker_image", "auto")
    _record_phase(state, "environment", "started", "Détection des dépendances du projet")
    if requested_image == "auto":
        _record_phase(state, "dependencies", "started", "Lecture des manifests et imports Python")
        try:
            if _uses_compatible_local_runner(root):
                ensure_runner_image()
            docker_image, inferred_modules = build_project_image(
                root,
                run_dir,
                project_intelligence=project_intelligence,
                progress=lambda status, detail, error: _record_phase(
                    state, "dependencies", status, error or detail
                ),
            )
        except Exception as error:
            category = getattr(error, "category", "docker_or_environment")
            phase = getattr(error, "phase", "dependency_preparation")
            _record_phase(state, "dependencies", "failed", f"{category} · {phase} · {type(error).__name__}: {error}")
            _record_phase(state, "environment", "failed", f"Blocage infrastructure ({category}) pendant {phase}: {error}")
            raise
        environment_detail = f"Image prête : {docker_image}"
        if inferred_modules:
            environment_detail += f" · {len(inferred_modules)} import(s) pris en compte"
        _record_phase(state, "dependencies", "completed", environment_detail)
    else:
        docker_image = requested_image
        inferred_modules = []
        environment_detail = f"Image personnalisée : {docker_image}"
    _record_phase(state, "environment", "completed", environment_detail)
    _record_phase(state, "baseline", "started", "Exécution des tests existants et mesure de couverture")
    baseline_timeout = _bounded_runner_timeout(workflow_state, int(state.get("timeout_seconds", 120)))
    baseline = run_in_docker(root, run_dir / "baseline", "", image=docker_image, timeout_seconds=baseline_timeout,
                             environment=environment_plan["values"], project_intelligence=project_intelligence)
    missing_dependencies = baseline.get("missing_dependencies", [])
    if missing_dependencies and requested_image == "auto":
        _record_phase(
            state,
            "baseline",
            "completed",
            "Imports dynamiques manquants détectés : " + ", ".join(missing_dependencies),
        )
        _record_phase(state, "dependencies", "started", "Résolution automatique des imports manquants")
        try:
            docker_image, inferred_modules = build_project_image(
                root,
                run_dir,
                extra_modules=missing_dependencies,
                project_intelligence=project_intelligence,
                progress=lambda status, detail, error: _record_phase(
                    state, "dependencies", status, error or detail
                ),
            )
        except Exception as error:
            category = getattr(error, "category", "docker_or_environment")
            phase = getattr(error, "phase", "dependency_preparation")
            _record_phase(state, "dependencies", "failed", f"{category} · {phase} · {type(error).__name__}: {error}")
            raise
        _record_phase(state, "dependencies", "completed", f"Image mise à jour : {docker_image}")
        _record_phase(state, "baseline", "started", "Nouvelle exécution après installation des dépendances détectées")
        baseline_timeout = _bounded_runner_timeout(workflow_state, int(state.get("timeout_seconds", 120)))
        baseline = run_in_docker(root, run_dir / "baseline", "", image=docker_image, timeout_seconds=baseline_timeout,
                                 environment=environment_plan["values"], project_intelligence=project_intelligence)
    coverage = baseline.get("coverage") or {}
    uncovered = _uncovered_from_coverage(coverage)
    project_intelligence = enrich_project_intelligence(project_intelligence, uncovered, baseline)
    intelligence_context = compact_project_intelligence(project_intelligence)
    project_intelligence_path = run_dir / "project_intelligence.json"
    project_intelligence_path.write_text(json.dumps(project_intelligence, ensure_ascii=False, indent=2), encoding="utf-8")
    _record_phase(
        state,
        "baseline",
        "completed" if baseline.get("exit_code") == 0 else "failed",
        f"{baseline.get('passed', 0)} réussi(s), {baseline.get('failed', 0) + baseline.get('errors', 0)} échec(s)",
    )
    missing_dependencies = baseline.get("missing_dependencies", [])
    if missing_dependencies:
        names = ", ".join(
            f"{module} (pip: {IMPORT_TO_DISTRIBUTION[module]})" if module in IMPORT_TO_DISTRIBUTION else module
            for module in missing_dependencies
        )
        error = RuntimeError(
            f"Dependencies still missing from the prepared runner image: {names}. "
            "Check the project dependency manifest or provide a compatible --docker-image."
        )
        error.category = "missing_project_dependency"
        error.phase = "baseline"
        error.state_update = {
            "project_info": info.to_dict(), "adapter": adapter.adapter_id,
            "baseline_results": {key: value for key, value in baseline.items() if key != "output"},
            "project_intelligence": project_intelligence,
            "project_intelligence_context": intelligence_context,
            "project_intelligence_path": str(project_intelligence_path),
            "project_structure": {"source_files": info.source_files,
                                  "test_files": [str(path.relative_to(root)) for path in test_paths],
                                  "config_files": info.config_files,
                                  "documentation_files": info.documentation_files},
            "coverage_metrics": {"baseline_collected": baseline.get("collected", 0),
                                 "baseline_status": baseline.get("execution_status", "environment_error")},
        }
        raise error
    if baseline.get("exit_code") and not baseline.get("test_failures"):
        baseline["runner_diagnostic"] = (baseline.get("output") or "")[-4000:]
    unimplemented = _unimplemented_functions(root, info.source_files)
    existing_test_names = []
    existing_fixture_names = []
    existing_test_summaries = []
    pytest_function_patterns = _pytest_function_patterns(root)
    for path in test_paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        names_in_file = [
            node.name for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(fnmatch.fnmatch(node.name, pattern) for pattern in pytest_function_patterns)
        ]
        fixtures_in_file = [
            node.name for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(
                (isinstance(decorator, ast.Attribute) and decorator.attr == "fixture")
                or (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) and decorator.func.attr == "fixture")
                for decorator in node.decorator_list
            )
        ]
        existing_test_names.extend(names_in_file)
        existing_fixture_names.extend(fixtures_in_file)
        details = ", ".join(sorted(set(names_in_file))) or "no test functions detected"
        if fixtures_in_file:
            details += f"; fixture definitions in this file (scope is evaluated separately): {', '.join(sorted(set(fixtures_in_file)))}"
        existing_test_summaries.append(f"{path.relative_to(root).as_posix()}: {details}")
    coverage_is_measurable = bool(coverage.get("totals"))
    source_context = _focused_source_context(root, info.to_dict(), uncovered, limit=12_000)
    configuration_context = _project_configuration_context(root, info.config_files)
    if configuration_context:
        source_context = configuration_context + "\n\n" + source_context
    existing_context = _build_existing_test_context(root, test_paths, uncovered, existing_test_summaries, limit=6_000)
    accessible_fixtures = [item["name"] for item in project_intelligence["fixtures"]["accessible_to_generated_suite"]]
    return {
        "project_info": info.to_dict(), "adapter": adapter.adapter_id, "coverage_before": _line_coverage(coverage.get("totals", {})) if coverage_is_measurable else None,
        "combined_coverage_before": coverage.get("totals", {}).get("percent_covered") if coverage_is_measurable else None,
        "workflow_started_at": workflow_started_at,
        "branch_coverage_before": coverage.get("totals", {}).get("percent_branches_covered", 0) if coverage_is_measurable else None,
        "coverage_available": coverage_is_measurable,
        "coverage_saturated": _coverage_is_saturated(coverage, int(baseline.get("exit_code", 1))),
        "uncovered_details": uncovered, "coverage_before_report": {"totals": coverage.get("totals", {}), "files": coverage.get("files", {})},
        "baseline_results": {k: v for k, v in baseline.items() if k != "output"},
        "docker_image": docker_image,
        "source_context": source_context,
        "project_context": source_context,
        "project_structure": {"source_files": info.source_files, "test_files": [str(p.relative_to(root)) for p in test_paths], "config_files": info.config_files},
        "project_intelligence": project_intelligence,
        "environment_plan": {key: value for key, value in environment_plan.items() if key != "values"},
        "llm_calls": int(state.get("llm_calls", 0)) + environment_llm_calls,
        "project_intelligence_context": intelligence_context,
        "project_intelligence_path": str(project_intelligence_path),
        "existing_test_files": [str(p.relative_to(root)) for p in test_paths],
        "existing_test_names": sorted(set(existing_test_names)),
        "unimplemented_functions": unimplemented,
        # Only fixtures visible to /app/tests/smarttest_generated are offered as
        # reusable. Module-local fixtures are still indexed for analysis.
        "existing_fixture_names": sorted(set(accessible_fixtures)),
        "existing_tests_context": existing_context,
        "existing_tests": existing_context,
        "current_iteration": int(state.get("iteration", 0)),
        "maximum_iterations": int(state.get("max_iterations", 2)),
        "coverage_metrics": {"baseline": coverage.get("totals", {}), "baseline_collected": baseline.get("collected", 0), "baseline_status": (
            "no_tests_in_project" if int(baseline.get("collected", 0)) == 0 and int(baseline.get("project_test_files_detected", 0) or 0) == 0 else
            baseline.get("execution_status") if baseline.get("execution_status") in {"environment_error", "timeout", "runner_error", "collection_error", "no_tests_collected"} else
            "completed" if baseline.get("exit_code") == 0 else "completed_with_failures"
        )},
        "mutation_results": {"status": "not_run", "reason": "Generic workflow does not run mutation testing."},
        "stage": "analyzed",
    }


def _fallback_analysis_plan(state: dict[str, Any]) -> dict[str, Any]:
    """Create a bounded evidence-linked plan; uncovered branches outrank symbol inventories."""
    root = Path(state["project_path"])
    modules, functions, scenarios = [], [], []
    intelligence = state.get("project_intelligence", {})
    candidate = state.get("best_candidate") or {}
    current_execution = candidate.get("execution") or state.get("execution_result") or {}
    current_files = (current_execution.get("coverage") or {}).get("files") or {}

    def file_coverage(relative: str) -> dict[str, Any]:
        for name, value in current_files.items():
            if str(name).replace("\\", "/").endswith(str(relative).replace("\\", "/")):
                return value
        return {}

    for branch in intelligence.get("branches", []):
        coverage = file_coverage(str(branch.get("file", "")))
        executed = set(coverage.get("executed_lines", []))
        arcs = {tuple(arc) for arc in coverage.get("executed_branches", []) if isinstance(arc, (list, tuple)) and len(arc) == 2}
        true_lines = list(branch.get("uncovered_true_lines", []))
        false_lines = list(branch.get("uncovered_false_lines", []))
        # Use the latest successfully executed candidate's coverage when planning
        # subsequent iterations. Baseline-only gaps must not be proposed again
        # after a generated test has already reached their branch body.
        then_lines = list(branch.get("then_lines", []))
        else_lines = list(branch.get("else_lines", []))
        branch_line = branch.get("line")
        if branch_line is not None and then_lines and (branch_line, then_lines[0]) in arcs:
            true_lines = []
        elif then_lines and all(line in executed for line in then_lines):
            true_lines = []
        if branch_line is not None and else_lines and (branch_line, else_lines[0]) in arcs:
            false_lines = []
        elif else_lines and all(line in executed for line in else_lines):
            false_lines = []
        uncovered = true_lines or false_lines
        if not branch.get("uncovered_true_lines") and not branch.get("uncovered_false_lines"):
            uncovered = branch.get("uncovered_lines", [])
        if not uncovered or len(scenarios) >= 4 or not branch.get("target") or "::" not in branch.get("target", ""):
            continue
        side = "false" if false_lines and not true_lines else "true"
        samples = branch.get("condition_samples", {})
        branch_inputs = samples.get(side, {})
        nested_helper = bool(branch.get("nested_helper"))
        # Samples inferred for a nested helper's parameters are not arguments
        # to its importable outer function. Preserve them as reasoning clues,
        # but never serialize them as a callable input or a proven oracle.
        inputs = {} if nested_helper else branch_inputs
        outcome = branch.get("else_outcome", {}) if side == "false" else branch.get("then_outcome", {})
        if nested_helper:
            expected = (
                f"Reach the nested helper condition `{branch.get('condition')}` ({side}) through the public callable "
                f"`{branch.get('target')}`. Its local sample {json.dumps(branch_inputs, ensure_ascii=False)} is not an argument to that callable; "
                "derive public inputs from the visible source and assert the outer contract, not the helper's local return alone."
            )
        elif outcome.get("kind") == "return" and outcome.get("value_for_sample") is not None:
            expected = f"Avec {json.dumps(inputs, ensure_ascii=False)}, le code retourne {outcome['value_for_sample']!r}."
        elif outcome.get("kind") == "raise":
            expected = (f"Avec {json.dumps(inputs, ensure_ascii=False)}, le code exécute `{outcome.get('evidence')}`."
                        if inputs else f"La branche exécute `{outcome.get('evidence')}`; fournir des valeurs satisfaisant la condition, car aucun échantillon n’a été déduit sûrement.")
        else:
            expected = (
                f"Le chemin `{branch.get('condition')}` ({side}) doit être exercé. "
                "L’oracle fonctionnel n’est pas prouvé statiquement; ne pas inventer de valeur attendue."
            )
        scenarios.append({
            "scenario_id": f"branch-{len(scenarios) + 1}",
            "description": (f"Couvrir via la fonction publique `{branch['target']}` la branche {side} du helper imbriqué "
                            f"`{branch.get('branch_callable')}` de la condition `{branch.get('condition')}`."
                            if nested_helper else f"Couvrir la branche {side} de la condition `{branch.get('condition')}`."),
            "target": branch["target"],
            "inputs": (f"À dériver dans l'API publique depuis le code source; échantillon de paramètres internes: {json.dumps(branch_inputs, ensure_ascii=False)}"
                       if nested_helper else json.dumps(inputs, ensure_ascii=False) if inputs else f"Aucune entrée sûre déduite; condition observée: {branch.get('condition')}"),
            "expected_behavior": expected,
            "priority": "high",
            "evidence": branch.get("condition", ""),
            "category": "branch",
            "test_type": "unit",
            "component": branch["target"],
            "dependencies": [],
            "mocking_strategy": ("Aucun mock; le helper est imbriqué et doit être atteint via la fonction publique ciblée."
                                 if nested_helper else "Aucun mock; exercer directement la fonction ciblée."),
            "coverage_evidence": {"file": branch.get("file"), "line": branch.get("line"), "uncovered_lines": uncovered},
            "oracle_confidence": "uncertain" if nested_helper else "source_evaluated" if outcome.get("value_for_sample") is not None or outcome.get("kind") == "raise" else "uncertain",
        })
    for relative in (state.get("project_info") or {}).get("source_files", [])[:80]:
        path = root / relative
        if path.suffix != ".py" or not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError):
            continue
        module_functions = []
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name.startswith("_"):
                continue
            args = [arg.arg for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)]
            doc = ast.get_docstring(node) or ""
            summary = {"name": node.name, "line": node.lineno, "args": args, "docstring": doc[:300]}
            functions.append({"module": relative, **summary})
            module_functions.append(summary)
            if _is_unimplemented_function(node):
                continue
            # A symbol-only scenario is useful as an inventory fallback, but
            # it must explicitly mark its oracle uncertainty and stay bounded.
            current_totals = (current_execution.get("coverage") or {}).get("totals") or {}
            candidate_coverage_complete = (
                isinstance(current_totals.get("percent_statements_covered"), (int, float))
                and current_totals.get("percent_statements_covered") >= 99.99
                and isinstance(current_totals.get("percent_branches_covered"), (int, float))
                and current_totals.get("percent_branches_covered") >= 99.99
            )
            baseline_coverage_complete = bool(state.get("coverage_saturated"))
            if len(scenarios) < 4 and not scenarios and not (candidate_coverage_complete or baseline_coverage_complete):
                target = f"{relative}::{node.name}"
                scenarios.append({
                    "scenario_id": f"ast-{len(scenarios) + 1}",
                    "description": f"Exercise the visible contract of {node.name} and assert its observable result.",
                    "target": target,
                    "inputs": f"Parameters: {', '.join(args) or 'none'}; derive values from the function body and callers.",
                    "expected_behavior": "The source exposes this callable, but no concrete oracle was derived. Inspect its body and existing tests; do not invent expected values.",
                    "priority": "high" if node.name in {x.get("name") for item in state.get("uncovered_details", []) for x in item.get("functions", [])} else "medium",
                    "evidence": doc[:160] if doc else f"{relative}::{node.name}",
                    "category": "branch" if any(isinstance(child, (ast.If, ast.Match, ast.Try)) for child in ast.walk(node)) else "normal",
                    "test_type": "unit", "component": target, "dependencies": [],
                    "mocking_strategy": "No mock by default; isolate only external boundaries.",
                })
        imports = sorted({alias.name for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names})
        module_classes = [{"name": node.name, "methods": [item.name for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("_")]} for node in tree.body if isinstance(node, ast.ClassDef)]
        modules.append({"path": relative, "imports": imports[:30], "classes": module_classes[:20], "public_functions": module_functions})
    uncovered_lines = [
        {"file": item.get("file"), "lines": item.get("missing_lines", [])[:30]}
        for item in state.get("uncovered_details", []) if item.get("missing_lines")
    ]
    uncovered_branches = [
        {"file": item.get("file"), "branches": item.get("missing_branches", [])[:20]}
        for item in state.get("uncovered_details", []) if item.get("missing_branches")
    ]
    return validate_project_analysis({
        "project_summary": f"{(state.get('project_info') or {}).get('name', state.get('project_name', 'Python project'))}: static AST and pytest/coverage evidence; no behavioral guarantee beyond supplied source.",
        "modules_analysis": modules[:30],
        "functions_analysis": functions[:80],
        "existing_test_analysis": f"{len(state.get('existing_test_files', []))} existing test file(s); baseline collected {state.get('baseline_results', {}).get('collected', 0)} test(s).",
        "uncovered_lines": uncovered_lines,
        "uncovered_branches": uncovered_branches,
        "edge_cases": ["Boundary and invalid inputs only when guarded or described by source."],
        "exception_scenarios": ["Check exceptions only where the source raises or documents them."],
        "testing_priorities": [f"{scenario['target']}: {scenario['description']}" for scenario in scenarios],
        "test_plan": scenarios,
        "recommended_test_cases": scenarios,
        "dependencies_and_constraints": [f"baseline_collected={state.get('baseline_results', {}).get('collected', 0)}", f"coverage_available={bool(state.get('coverage_available'))}"],
        "unimplemented_functions": state.get("unimplemented_functions", []),
    })


def _require_actionable_analyst_plan(
    plan: dict[str, Any], deterministic_plan: dict[str, Any],
    project_intelligence: dict[str, Any] | None = None, source_context: str = "",
) -> None:
    """Reject empty, duplicated, ungrounded or unbounded scenario plans."""
    if deterministic_plan.get("test_plan") and not plan.get("test_plan"):
        raise ValueError("Analyst returned no test scenarios although deterministic AST analysis found testable components.")
    scenarios = plan.get("test_plan", [])
    if len(scenarios) > 4:
        raise ValueError(f"Analyst returned {len(scenarios)} scenarios; maximum actionable plan size is four.")
    if not project_intelligence:
        return
    source_files = {item.get("file") for item in project_intelligence.get("architecture", {}).get("modules", [])}
    symbols = set()
    for module in project_intelligence.get("architecture", {}).get("modules", []):
        for declaration in module.get("declarations", []):
            # Nested helpers cannot be imported by a generated test module.
            # Branches inside them are reached through their outer callable.
            if declaration.get("callable_visibility") != "nested_helper":
                symbols.add((module.get("file"), declaration.get("name")))
                symbols.add((module.get("file"), declaration.get("qualified_name")))
    branch_quotes = {item.get("condition", "") for item in project_intelligence.get("branches", [])}
    seen: set[tuple[str, str, str]] = set()
    for index, scenario in enumerate(scenarios):
        target = str(scenario.get("target", ""))
        evidence = str(scenario.get("evidence", "")).strip()
        if not target or "::" not in target:
            raise ValueError(f"Analyst test_plan[{index}] has no module::symbol target.")
        file_name, symbol = target.split("::", 1)
        if file_name not in source_files or (file_name, symbol) not in symbols:
            raise ValueError(f"Analyst test_plan[{index}] target {target!r} is not present in the deterministic AST inventory.")
        if not evidence or not (evidence in source_context or evidence in branch_quotes or evidence == target):
            raise ValueError(f"Analyst test_plan[{index}] evidence is not an exact source/branch quote.")
        identity = (target, str(scenario.get("category", "")), str(scenario.get("inputs", "")))
        if identity in seen:
            raise ValueError(f"Analyst returned a duplicate scenario for {target}.")
        seen.add(identity)


def plan_node(state: dict[str, Any]) -> dict[str, Any]:
    """Analyst-Couverture: plan once initially and re-plan after every execution."""
    iteration = int(state.get("iteration", 0))
    run_dir = Path(state["run_dir"])
    previous = state.get("analysis_plan", {})
    source_context = _focused_source_context(
        Path(state["project_path"]), state.get("project_info", {}), state.get("uncovered_details", []),
        previous, state.get("source_context", ""), limit=7_000,
    )
    deterministic_plan = _fallback_analysis_plan({**state, "source_context": source_context})
    open_tasks = [task for task in state.get("problem_ledger", []) if task.get("status") not in {"VERIFIED", "FIXED"}]
    actionable_analyst_feedback = [
        str(item) for item in state.get("analyst_feedback", [])
        if str(item).startswith("Review unresolved contract in ")
    ]
    deterministic_branch_plan = bool(deterministic_plan.get("test_plan")) and all(
        scenario.get("category") == "branch"
        and scenario.get("coverage_evidence", {}).get("uncovered_lines")
        for scenario in deterministic_plan.get("test_plan", [])
    )
    tool_first_reason = None
    current_execution = (state.get("best_candidate") or {}).get("execution") or state.get("execution_result") or {}
    current_totals = (current_execution.get("coverage") or {}).get("totals") or {}
    candidate_coverage_saturated = (
        isinstance(current_totals.get("percent_statements_covered"), (int, float))
        and current_totals.get("percent_statements_covered") >= 99.99
        and isinstance(current_totals.get("percent_branches_covered"), (int, float))
        and current_totals.get("percent_branches_covered") >= 99.99
    )
    if (int(state.get("iteration", 0)) > 0 and state.get("best_candidate")
            and (state.get("coverage_saturated") or candidate_coverage_saturated)
            and not open_tasks and not deterministic_plan.get("test_plan")
            and not state.get("critic_repair_targets") and not state.get("mutation_repair_targets")
            and not state.get("actionable_generator_targets") and not actionable_analyst_feedback):
        tool_first_reason = "The latest executed candidate already covers all measured lines/branches and has no open evidence-backed objective; skip redundant Analyst planning."
    elif deterministic_branch_plan and not open_tasks:
        tool_first_reason = "AST branch evidence and current Coverage.py gaps produce an actionable plan; retain the deterministic plan without an Analyst LLM call."
    tool_first_enabled = bool(state.get("tool_first_enabled", os.getenv("SMARTTEST_TOOL_FIRST", "1").strip().lower() not in {"0", "false", "no"}))
    if not tool_first_enabled and tool_first_reason:
        tool_first_reason = None
    prompt = build_analyst_prompt(
        project_name=state.get("project_name", "Python project"),
        source=source_context,
        existing_tests=state.get("existing_tests_context", ""),
        uncovered=state.get("uncovered_details", []),
        baseline=state.get("baseline_results", {}),
        previous_plan=previous,
        iteration=iteration,
        previous_execution=state.get("execution_result", {}),
        critic_feedback=actionable_analyst_feedback,
        project_intelligence=state.get("project_intelligence_context", ""),
    )
    if state.get("unimplemented_functions"):
        prompt += "\n\nEXPLICIT SOURCE PLACEHOLDERS (do not invent behavior or request edits to project code):\n" + json.dumps(state["unimplemented_functions"][:40], ensure_ascii=False)
    if open_tasks:
        prompt += "\n\nPERSISTENT OPEN PROBLEM TASKS (do not lose or repeat failed actions):\n" + json.dumps(
            open_tasks[:20], ensure_ascii=False
        )[:5000]
    prompt_dir = run_dir / "prompts"
    prompt_dir.mkdir(parents=True, exist_ok=True)
    (prompt_dir / f"analyst_iteration-{iteration}.txt").write_text(prompt, encoding="utf-8")
    tools = ["Python AST source inspection", "pytest/JUnit baseline", "coverage.py line/branch report"]
    actions = ["Prioritize source-backed test scenarios", "Reconcile current uncovered lines/branches and iteration failures"]
    if tool_first_reason:
        actions.append(tool_first_reason)
    plan = deterministic_plan
    raw = ""
    llm_calls = 0
    try:
        if tool_first_reason:
            raise RuntimeError(tool_first_reason)
        if not state.get("project_info") or not state.get("source_context"):
            raise RuntimeError("No analyzed project context; using a deterministic plan for this workflow stub.")
        if int(state.get("llm_calls", 0)) >= int(state.get("max_llm_calls", max(8, int(state.get("max_iterations", 2)) * 8))):
            raise RuntimeError("LLM call budget reached; using deterministic AST plan.")
        profile = agent_profile("analyst", state)
        prompt, prompt_meta = configure_prompt(prompt, "analyst", profile)
        (prompt_dir / f"analyst_iteration-{iteration}.txt").write_text(prompt, encoding="utf-8")
        timeout = _bounded_llm_timeout(state, int(profile["timeout_seconds"]))
        persisted_calls = _record_llm_call(run_dir, "analyst", iteration, prompt_chars=len(prompt), max_output_tokens=int(profile["max_output_tokens"]))
        raw = _timed_llm_call(ask_llm_json, prompt, run_dir=run_dir, call_number=persisted_calls, timeout_seconds=timeout, wall_timeout_seconds=timeout, max_output_tokens=int(profile["max_output_tokens"]), model_name=profile["model"], num_ctx=profile["num_ctx"], num_thread=profile["num_thread"], keep_alive=profile["keep_alive"], provider=profile["provider"], base_url=profile["base_url"], api_key_env=profile["api_key_env"], api_key_ref=profile.get("api_key_ref"), temperature=profile["temperature"], top_p=profile.get("top_p"), provider_status_callback=_provider_status_callback(state, "analyst"), reasoning_effort=profile.get("reasoning_effort"))
        llm_calls = 1
        actions.append(f"Analyst profile used: {profile['model']}, {profile['max_output_tokens']} tokens, {timeout}s, prompt={len(prompt)} chars; compacted={prompt_meta['prompt_truncated']}.")
        try:
            plan = validate_project_analysis(_decode_json_object(raw))
            _require_actionable_analyst_plan(plan, deterministic_plan, state.get("project_intelligence"), source_context)
        except Exception as first_error:  # deterministic plan avoids a costly second round trip by default.
            if os.getenv("SMARTTEST_ANALYST_JSON_REPAIR", "0").lower() not in {"1", "true", "yes"}:
                raise first_error
            max_calls = int(state.get("max_llm_calls", max(8, int(state.get("max_iterations", 2)) * 8)))
            if int(state.get("llm_calls", 0)) + llm_calls >= max_calls:
                raise
            schema = (
                '{"project_summary":"...","test_plan":['
                '{"scenario_id":"...","description":"...","target":"module.py::function",'
                '"inputs":"...","expected_behavior":"...","priority":"critical|high|medium|low",'
                    '"evidence":"...","category":"normal|boundary|invalid|exception|branch|regression|other",'
                '"test_type":"unit|integration","component":"...","dependencies":[],"mocking_strategy":"..."}]}'
            )
            repair_prompt = (
                "Repair your previous Analyst response. It failed JSON/schema validation: "
                + f"{type(first_error).__name__}: {first_error}\n"
                + "Return a complete JSON object only. Use exactly these keys and the listed scenario fields/enums; "
                + "preserve valid evidence-backed findings from your prior response and do not invent project behavior.\n"
                + "REQUIRED SHAPE:\n" + schema + "\n"
                + "VALIDATION ERRORS FROM EXECUTION ARE NOT SOURCE FACTS unless trace evidence supports them.\n"
                + "PREVIOUS RESPONSE:\n" + raw[:3000] + "\n\nSOURCE AND TEST CONTEXT:\n"
                + source_context[:2600] + "\n\nEXISTING FIXTURES/TESTS:\n"
                + state.get("existing_tests_context", "")[:900]
            )
            (prompt_dir / f"analyst_repair_iteration-{iteration}.txt").write_text(repair_prompt, encoding="utf-8")
            repair_profile = agent_profile("analyst_repair", state)
            repair_prompt, _ = configure_prompt(repair_prompt, "analyst_repair", repair_profile)
            (prompt_dir / f"analyst_repair_iteration-{iteration}.txt").write_text(repair_prompt, encoding="utf-8")
            repair_timeout = _bounded_llm_timeout(state, int(repair_profile["timeout_seconds"]))
            persisted_calls = _record_llm_call(run_dir, "analyst_json_repair", iteration, prompt_chars=len(repair_prompt), max_output_tokens=400)
            repaired_raw = _timed_llm_call(ask_llm_json, repair_prompt, run_dir=run_dir, call_number=persisted_calls, timeout_seconds=repair_timeout, wall_timeout_seconds=repair_timeout, max_output_tokens=int(repair_profile["max_output_tokens"]), model_name=repair_profile["model"], num_ctx=repair_profile["num_ctx"], num_thread=repair_profile["num_thread"], keep_alive=repair_profile["keep_alive"], provider=repair_profile["provider"], base_url=repair_profile["base_url"], api_key_env=repair_profile["api_key_env"], api_key_ref=repair_profile.get("api_key_ref"), temperature=repair_profile["temperature"], top_p=repair_profile.get("top_p"), provider_status_callback=_provider_status_callback(state, "analyst"), reasoning_effort=repair_profile.get("reasoning_effort"))
            llm_calls += 1
            (prompt_dir / f"analyst_response_iteration-{iteration}_repair.json").write_text(repaired_raw, encoding="utf-8")
            plan = validate_project_analysis(_decode_json_object(repaired_raw))
            _require_actionable_analyst_plan(plan, deterministic_plan, state.get("project_intelligence"), source_context)
        if plan.get("validation_warnings"):
            actions.extend(plan["validation_warnings"][:8])
        actions.append("Structured LLM analysis validated against ProjectAnalysis/TestScenario contract")
    except Exception as error:  # noqa: BLE001 - deterministic analysis remains available offline.
        plan = deterministic_plan
        if not tool_first_reason:
            actions.append(f"LLM analysis unavailable or invalid ({type(error).__name__}); deterministic AST plan used")
    blocked_targets = {
        f"{item.get('file')}::{item.get('name')}" for item in state.get("unimplemented_functions", [])
    } | {item.get("name") for item in state.get("unimplemented_functions", [])}
    original_scenarios = plan.get("test_plan", [])
    plan["test_plan"] = [
        item for item in original_scenarios
        if item.get("target") not in blocked_targets
        and not any(item.get("target", "").endswith("::" + name) for name in blocked_targets if name)
    ]
    if isinstance(plan.get("recommended_test_cases"), list):
        plan["recommended_test_cases"] = [
            item for item in plan["recommended_test_cases"]
            if item.get("target") not in blocked_targets
            and not any(item.get("target", "").endswith("::" + name) for name in blocked_targets if name)
        ]
    plan["testing_priorities"] = [
        item for item in plan.get("testing_priorities", [])
        if not any(target in item for target in blocked_targets if target)
    ]
    if len(plan["test_plan"]) != len(original_scenarios):
        actions.append(f"Removed {len(original_scenarios) - len(plan['test_plan'])} scenario(s) targeting explicit source placeholders")
    plan["unimplemented_functions"] = state.get("unimplemented_functions", [])
    plan = _ground_analysis_plan(plan, Path(state["project_path"]), state.get("project_intelligence", {}))
    actions.append("Resolved branch return/raise contracts and real fixture boundaries from static source/fixture evidence")
    (prompt_dir / f"analyst_response_iteration-{iteration}.txt").write_text(raw, encoding="utf-8")
    plan_path = run_dir / f"analysis_plan_iteration-{iteration}.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    scenarios = plan.get("test_plan", [])
    no_actionable_work = bool(
        int(state.get("iteration", 0)) > 0 and state.get("best_candidate")
        and tool_first_reason and not scenarios and not open_tasks
        and not state.get("critic_repair_targets") and not state.get("mutation_repair_targets")
        and not state.get("actionable_generator_targets") and not actionable_analyst_feedback
    )
    trace = AgentTrace(
        agent="analyst", role="Analyze project contracts and prioritize test scenarios",
        iteration=iteration, status="completed", inputs={
            "uncovered_files": len(state.get("uncovered_details", [])),
            "baseline_collected": (state.get("baseline_results") or {}).get("collected", 0),
            "previous_execution_status": (state.get("execution_result") or {}).get("exit_code"),
        }, tools_used=tools + (["structured JSON planning through the configured LLM provider"] if llm_calls else []), actions=actions,
        output_summary={"scenario_count": len(scenarios), "plan_path": str(plan_path), "priorities": plan.get("testing_priorities", [])[:5],
                        "project_intelligence_modules": len((state.get("project_intelligence") or {}).get("architecture", {}).get("modules", [])),
                        "accessible_fixtures": state.get("existing_fixture_names", [])},
        messages=[{"to": "generator", "type": "test_plan", "scenario_count": len(scenarios), "iteration": iteration}],
    )
    return {
        "analysis_plan": plan,
        "source_analysis": plan,
        "source_context": source_context,
        "project_context": source_context,
        "test_plan": scenarios,
        "analysis_plan_path": str(plan_path),
        "analyst_no_actionable_work": no_actionable_work,
        "project_intelligence": state.get("project_intelligence", {}),
        "project_intelligence_context": state.get("project_intelligence_context", ""),
        "llm_calls": max(int(state.get("llm_calls", 0)) + llm_calls, int(locals().get("persisted_calls", 0))),
        "agent_trace": trace.model_dump() if hasattr(trace, "model_dump") else trace.dict(),
        "agent_traces": [*state.get("agent_traces", []), trace.model_dump() if hasattr(trace, "model_dump") else trace.dict()],
        "stage": "planned",
    }


def _focused_source_context(
    root: Path,
    project_info: dict[str, Any],
    uncovered: list[dict[str, Any]],
    plan: dict[str, Any] | None = None,
    fallback: str = "",
    *,
    limit: int = 12_000,
) -> str:
    """Put source files named by current coverage/plan before unrelated files."""
    root = Path(root)
    source_files = project_info.get("source_files", [])
    priorities: list[str] = []
    for item in sorted(uncovered, key=lambda row: len(row.get("missing_lines", [])) + 2 * len(row.get("missing_branches", [])), reverse=True):
        relative = item.get("file")
        if relative in source_files and relative not in priorities:
            priorities.append(relative)
    for scenario in (plan or {}).get("test_plan", []):
        target = str(scenario.get("target", ""))
        relative = target.split("::", 1)[0]
        if relative in source_files and relative not in priorities:
            priorities.append(relative)
    for relative in source_files:
        if relative not in priorities:
            priorities.append(relative)

    chunks, used = [], 0
    missing_by_file = {item.get("file"): item.get("missing_lines", []) for item in uncovered}
    for relative in priorities:
        path = root / relative
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        chunk = f"\n# Source: {relative}\n```python\n{content}\n```\n"
        remaining = limit - used
        if len(chunk) > remaining:
            # If this is a coverage target, retain imports plus line windows
            # around the actual uncovered locations rather than losing it.
            missing = missing_by_file.get(relative, [])
            if not missing or remaining < 1200:
                continue
            lines = content.splitlines()
            selected = set(range(min(24, len(lines))))
            for line_number in missing:
                start, end = max(0, int(line_number) - 5), min(len(lines), int(line_number) + 4)
                selected.update(range(start, end))
            excerpt = "\n".join(f"{index + 1}: {lines[index]}" for index in sorted(selected))
            chunk = f"\n# Source excerpt: {relative} (imports and uncovered-line windows)\n```python\n{excerpt}\n```\n"
            if len(chunk) > remaining:
                chunk = chunk[:remaining]
        chunks.append(chunk)
        used += len(chunk)
        if used >= limit:
            break
    if not chunks and fallback:
        return fallback[:limit]
    return "".join(chunks)


def _project_configuration_context(root: Path, config_files: list[str], *, limit: int = 3_000) -> str:
    """Expose safe, relevant test/dependency manifests without reading env/secret files."""
    allowed = {
        "pyproject.toml", "pytest.ini", "setup.cfg", "setup.py", "requirements.txt",
        "tox.ini", "Pipfile", "environment.yml", "environment.yaml", "Dockerfile",
    }
    chunks, used = [], 0
    for relative in config_files:
        if Path(relative).name not in allowed:
            continue
        try:
            content = (Path(root) / relative).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        chunk = f"\n# Project config/dependency file: {relative}\n```text\n{content}\n```\n"
        if used + len(chunk) > limit:
            chunk = chunk[:max(0, limit - used)]
        if chunk:
            chunks.append(chunk)
            used += len(chunk)
        if used >= limit:
            break
    return "PROJECT TEST/DEPENDENCY CONFIGURATION:\n" + "".join(chunks) if chunks else ""


def _module_importable_symbols(project_root: Path) -> dict[str, str]:
    """Map top-level project symbols to safe Python import statements."""
    symbols: dict[str, str] = {}
    for path in sorted(project_root.rglob("*.py")):
        relative = path.relative_to(project_root)
        if any(part in {".git", ".venv", "venv", "tests", "test", "smarttest_generated", "__pycache__"} for part in relative.parts):
            continue
        if path.name.startswith("test_"):
            continue
        module_parts = list(relative.with_suffix("").parts)
        if len(module_parts) > 1 and module_parts[0] == "src":
            module_parts.pop(0)
        if module_parts[-1] == "__init__":
            module_parts.pop()
        if not module_parts or not all(part.isidentifier() for part in module_parts):
            continue
        module = ".".join(module_parts)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError):
            continue
        for node in tree.body:
            names = []
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.append(node.name)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names.extend(target.id for target in targets if isinstance(target, ast.Name))
            elif isinstance(node, ast.Import):
                names.extend(alias.asname or alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.extend(alias.asname or alias.name for alias in node.names if alias.name != "*")
            for name in names:
                symbols.setdefault(name, f"from {module} import {name}")
    return symbols


def _undefined_test_names(tree: ast.Module) -> set[str]:
    """Find unresolved global names without misreading function-local bindings."""
    module_names = set(dir(builtins))
    has_star_import = False
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            module_names.add(node.name)
        elif isinstance(node, ast.Import):
            module_names.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            has_star_import = has_star_import or any(alias.name == "*" for alias in node.names)
            module_names.update(alias.asname or alias.name for alias in node.names if alias.name != "*")
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            module_names.update(target.id for target in targets if isinstance(target, ast.Name))

    if has_star_import:
        return set()

    source = ast.unparse(tree)
    symbol_root = symtable.symtable(source, "<generated-tests>", "exec")
    undefined = set()
    tables = list(symbol_root.get_children())
    while tables:
        table = tables.pop()
        tables.extend(table.get_children())
        if not (table.get_name().startswith("test_") or table.get_name() in {
            node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any("fixture" in ast.dump(decorator) for decorator in node.decorator_list)
        }):
            continue
        for symbol in table.get_symbols():
            if symbol.is_global() and symbol.is_referenced() and symbol.get_name() not in module_names:
                undefined.add(symbol.get_name())
    return undefined


def _invalid_project_imports(tree: ast.Module, project_root: Path) -> list[str]:
    """Validate imported names when the target module belongs to this project."""
    project_modules: dict[str, set[str]] = {}
    for path in Path(project_root).rglob("*.py"):
        relative = path.relative_to(project_root)
        if any(part in {".git", ".venv", "venv", "tests", "test", "__pycache__", "smarttest_generated"} for part in relative.parts):
            continue
        parts = list(relative.with_suffix("").parts)
        if len(parts) > 1 and parts[0] == "src":
            parts.pop(0)
        is_package = parts[-1] == "__init__"
        if is_package:
            parts.pop()
        if not parts or not all(part.isidentifier() for part in parts):
            continue
        module_name = ".".join(parts)
        try:
            module_tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError):
            continue
        exports: set[str] = set()
        for node in module_tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                exports.add(node.name)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                exports.update(target.id for target in targets if isinstance(target, ast.Name))
            elif isinstance(node, ast.Import):
                exports.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                exports.update(alias.asname or alias.name for alias in node.names if alias.name != "*")
        project_modules[module_name] = exports
        if is_package:
            # `from package import child_module` is valid even without an
            # explicit re-export in __init__.py.
            for child in path.parent.glob("*.py"):
                if child.stem != "__init__" and child.stem.isidentifier():
                    project_modules[module_name].add(child.stem)
    errors = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
            continue
        if node.module not in project_modules:
            continue
        missing = [alias.name for alias in node.names if alias.name != "*"
                   and alias.name not in project_modules[node.module]
                   and f"{node.module}.{alias.name}" not in project_modules]
        if missing:
            errors.append(f"from {node.module} import {', '.join(missing)} (not exported by this project module)")
    return errors


def _failure_repair_context(
    code: str, failure_details: str, failed_names: list[str] | None = None
) -> str:
    """Give the next generation the exact failed test and tell it to replace that case."""
    if failed_names is None:
        headers = re.findall(r"(?m)^_{3,}\s*(.*?)\s*_{3,}\s*$", failure_details)
        names = sorted({
            match.group(1)
            for header in headers
            if (match := re.match(r"(test_[A-Za-z0-9_]+)", header.strip()))
        })
    else:
        names = sorted(set(failed_names))
    if not names:
        return "The current pytest run reports no generated test that can be replaced; existing-suite failures are included below for diagnosis. Do not change the project source or existing tests."
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return "Replace the failing test(s); do not repeat the same failing operation unchanged."
    definitions = {
        node.name: ast.get_source_segment(code, node)
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names
    }
    context = [
        (
        "These generated tests failed and must be replaced or corrected. Do not copy them unchanged. "
        "Use the observed exception as evidence of actual behavior; avoid repeating a side effect "
        "unless the test explicitly expects that exception."
        )
    ]
    for name in names[:3]:
        context.append(f"Failing test {name}:\n{definitions.get(name, '(source unavailable)')}")
    return "\n".join(context)[:900]


def _all_pytest_failure_context(state: dict[str, Any]) -> str:
    """Give generation every baseline and current failure without implying source edits are allowed."""
    sections = []
    for label, result in (
        ("Baseline suite (tests already in the project)", state.get("baseline_results", {})),
        ("Current suite (project tests plus generated tests)", state.get("execution_result", {})),
    ):
        failures = result.get("test_failures", [])
        if failures:
            rendered = []
            for failure in failures[:12]:
                name = failure.get("name", "unknown")
                suite = failure.get("classname", "")
                detail = failure.get("detail", "")
                rendered.append(f"- {suite}::{name} [{failure.get('outcome', 'failure')}]\n{detail[:1800]}")
            sections.append(f"{label}:\n" + "\n".join(rendered))
        elif result.get("failure_details"):
            sections.append(f"{label}:\n{summarize_failure_details(result['failure_details'])}")
        elif result.get("runner_diagnostic"):
            sections.append(f"{label} runner/environment error:\n{result['runner_diagnostic'][-3000:]}")
    if not sections:
        return ""
    return (
        "\n\nObserved pytest problems (diagnostic input; the original project source and its existing tests are immutable):\n"
        + "\n\n".join(sections)
        + "\nDo not edit or delete existing project tests or application code. Correct only generated tests when they are responsible. "
        "If an existing test reveals an environment/dependency/source defect that generated tests cannot repair, report it and generate only independent, valid tests; never hide the failure."
    )[:12_000]


def _baseline_failure_context(state: dict[str, Any]) -> str:
    """Compact baseline diagnostics without turning them into generator repair work."""
    failures = (state.get("baseline_results") or {}).get("test_failures", [])
    rendered = []
    for failure in failures[:4]:
        detail = failure.get("detail", "")
        meaningful = next((line.strip() for line in detail.splitlines() if "Error:" in line or "Exception:" in line or "assert " in line), "failure recorded in JUnit")
        rendered.append(f"{failure.get('classname', '')}::{failure.get('name', 'unknown')}: {meaningful[:180]}")
    if not rendered and (state.get("baseline_results") or {}).get("runner_diagnostic"):
        rendered.append(str(state["baseline_results"]["runner_diagnostic"])[:300])
    return "\n".join(rendered)


def _build_existing_test_context(
    root: Path,
    test_paths: list[Path],
    uncovered: list[dict[str, Any]],
    summaries: list[str],
    *,
    limit: int = 6_000,
) -> str:
    """Provide fixture implementations and relevant test patterns, not just names."""
    target_stems = {Path(item.get("file", "")).stem for item in uncovered}
    ordered = sorted(
        test_paths,
        key=lambda path: (
            0 if path.name == "conftest.py" else
            1 if path.stem.removeprefix("test_") in target_stems else 2,
            path.as_posix(),
        ),
    )
    chunks = []
    used = 0
    for path in ordered:
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        chunk = f"\n\n# Existing test source: {path.relative_to(root).as_posix()}\n```python\n{content}\n```"
        remaining = limit - used
        if remaining < 350:
            break
        if len(chunk) > remaining:
            chunk = chunk[:remaining]
        chunks.append(chunk)
        used += len(chunk)
    if used < limit:
        chunks.append("\n\nDISCOVERED TEST FILES AND FIXTURES:\n" + "\n".join(summaries[:50])[:limit - used])
    return "".join(chunks)


def _generator_failure_context(state: dict[str, Any], exclude_tests: set[str] | None = None) -> str:
    """Forward generated-suite failures; keep baseline/source failures diagnostic-only."""
    execution = state.get("execution_result") or {}
    _, baseline_reproductions = build_problem_ledger(
        execution=execution, baseline=state.get("baseline_results") or {},
        previous=state.get("problem_ledger", []), iteration=int(state.get("iteration", 0)),
    )
    failed_names = set(execution.get("generated_failed_tests", []))
    excluded = exclude_tests or set()
    rendered = []
    for failure in execution.get("test_failures", [])[:12]:
        name = failure.get("name", "unknown")
        if name in excluded:
            continue
        suite = failure.get("classname", "")
        is_generated = failure.get("generated") if "generated" in failure else (name in failed_names or "smarttest_generated" in suite)
        if is_generated:
            rendered.append(f"- {suite}::{name} [{failure.get('outcome', 'failure')}]\n{failure.get('detail', '')[:1000]}")
    for error in execution.get("generation_errors", []):
        rendered.append(f"- Generation validation error: {error}")
    if execution.get("full_suite_repair") or execution.get("collection_errors"):
        for error in execution.get("collection_errors", [])[:4]:
            rendered.append(f"- Generated suite collection error: {error.get('detail', error)}")
    return "\n".join(rendered)[:5000]


def _merge_retry_tests(
    previous_code: str,
    replacement_code: str,
    failed_names: list[str],
    existing_test_names: list[str] | None = None,
    project_root: Path | None = None,
    existing_fixture_names: list[str] | None = None,
) -> str:
    """Retain passing tests and replace failed functions, including class methods."""
    previous_tree = ast.parse(previous_code)
    replacement_tree = ast.parse(replacement_code)
    failed = set(failed_names)
    body: list[ast.stmt] = []
    previous_test_names: set[str] = set()
    class_nodes: dict[str, ast.ClassDef] = {}
    fixture_names = {
        node.name
        for node in previous_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            isinstance(decorator, ast.Attribute) and decorator.attr == "fixture"
            for decorator in node.decorator_list
        )
    }
    for node in previous_tree.body:
        if isinstance(node, ast.ClassDef):
            retained_methods = []
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"):
                    if child.name in failed:
                        continue
                    previous_test_names.add(child.name)
                retained_methods.append(child)
            node.body = retained_methods
            class_nodes[node.name] = node
            body.append(node)
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            if node.name in failed:
                continue
            previous_test_names.add(node.name)
        body.append(node)

    seen_imports = {ast.dump(node, include_attributes=False) for node in body if isinstance(node, (ast.Import, ast.ImportFrom))}
    seen_definitions = {
        node.name for node in body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    for node in replacement_tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            signature = ast.dump(node, include_attributes=False)
            if signature not in seen_imports:
                body.append(node)
                seen_imports.add(signature)
            continue
        if isinstance(node, ast.ClassDef):
            existing_class = class_nodes.get(node.name)
            if existing_class is None:
                filtered_methods = []
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"):
                        if child.name in previous_test_names or child.name in (existing_test_names or []):
                            continue
                        previous_test_names.add(child.name)
                    filtered_methods.append(child)
                node.body = filtered_methods
                body.append(node)
                class_nodes[node.name] = node
                seen_definitions.add(node.name)
                continue
            current_method_names = {
                child.name for child in existing_class.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            }
            for child in node.body:
                is_test = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_")
                if is_test:
                    if child.name in current_method_names:
                        continue
                    if child.name in (existing_test_names or []) and child.name not in failed:
                        continue
                    existing_class.body.append(child)
                    current_method_names.add(child.name)
                    previous_test_names.add(child.name)
                elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if child.name not in current_method_names:
                        existing_class.body.append(child)
                        current_method_names.add(child.name)
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            if node.name in previous_test_names or node.name in (existing_test_names or []):
                continue
            arguments = {
                arg.arg
                for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
            }
            referenced = {item.id for item in ast.walk(node) if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load)}
            node.args.args.extend(
                ast.arg(arg=name)
                for name in sorted((referenced & fixture_names) - arguments)
            )
            body.append(node)
            previous_test_names.add(node.name)
            continue
        if isinstance(node, ast.Assign):
            assigned_names = {
                target.id
                for target in ast.walk(node)
                if isinstance(target, ast.Name) and isinstance(target.ctx, ast.Store)
            }
            if assigned_names & seen_definitions:
                continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in seen_definitions:
                continue
            seen_definitions.add(node.name)
        body.append(node)
    # If a failed test was removed from a class but no replacement was supplied,
    # fail validation instead of silently dropping it from the suite.
    remaining = {node.name for node in _pytest_test_nodes(ast.Module(body=body, type_ignores=[]))}
    if failed - remaining:
        missing = ", ".join(sorted(failed - remaining))
        raise ValueError(f"Generator did not replace failed test(s): {missing}.")
    merged = ast.unparse(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])))
    return _extract_code(merged, existing_test_names, project_root, existing_fixture_names)


def _extract_code(
    response: str,
    existing_test_names: list[str] | None = None,
    project_root: Path | None = None,
    existing_fixture_names: list[str] | None = None,
) -> str:
    blocks = re.findall(r"```(?:python)?\s*(.*?)```", response, re.IGNORECASE | re.DOTALL)
    code = "\n\n".join(blocks).strip() if blocks else response.strip()
    tree = ast.parse(code)
    fixture_definitions = {
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            (isinstance(decorator, ast.Attribute) and decorator.attr == "fixture")
            or (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) and decorator.func.attr == "fixture")
            for decorator in node.decorator_list
        )
    }
    shadowed_fixtures = fixture_definitions.intersection(existing_fixture_names or [])
    if shadowed_fixtures:
        # These definitions would replace the real app/client/auth fixtures
        # when pytest collects the isolated module. Drop only the conflicting
        # fixture functions so generated tests resolve the project's fixtures.
        tree.body = [
            node for node in tree.body
            if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in shadowed_fixtures)
        ]
        code = ast.unparse(ast.fix_missing_locations(tree))
        tree = ast.parse(code)
    tests = _pytest_test_nodes(tree)
    if not tests:
        raise ValueError("The model response contains no pytest test functions.")
    if _duplicate_pytest_test_names(tree):
        raise ValueError("Generated tests contain duplicate function names.")
    duplicate_names = sorted({node.name for node in tests}.intersection(existing_test_names or []))
    if duplicate_names:
        raise ValueError(
            "Generated test function name(s) collide with existing project tests: "
            + ", ".join(duplicate_names)
            + ". Choose distinct names and preserve the planned behavior; do not silently drop the scenario."
        )
    if project_root is not None:
        import_conflicts = _generated_import_conflicts(tree, Path(project_root))
        if import_conflicts:
            corrected = _repair_candidate_import_conflicts(code, Path(project_root))
            if corrected is not None:
                code = corrected
                tree = ast.parse(code)
                import_conflicts = _generated_import_conflicts(tree, Path(project_root))
            if import_conflicts:
                raise ValueError("Generated import conflicts with the project's declared API/dependencies: " + "; ".join(import_conflicts))
        invalid_imports = _invalid_project_imports(tree, Path(project_root))
        if invalid_imports:
            raise ValueError("Generated imports reference missing project symbols: " + "; ".join(invalid_imports))
        unresolved = _undefined_test_names(tree)
        available_symbols = _module_importable_symbols(project_root)
        if "pytest" in unresolved or any(
            isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "pytest"
            for node in ast.walk(tree)
        ):
            available_symbols["pytest"] = "import pytest"
        import_lines = [available_symbols[name] for name in sorted(unresolved) if name in available_symbols]
        unresolved -= set(available_symbols)
        if unresolved:
            raise ValueError(f"Generated tests reference undefined name(s): {', '.join(sorted(unresolved))}.")
        if import_lines:
            code = "\n".join(import_lines) + "\n" + code
            tree = ast.parse(code)
    elif any(
        isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "pytest"
        for node in ast.walk(tree)
    ) and not any(isinstance(node, ast.Import) and any(alias.name == "pytest" for alias in node.names) for node in tree.body):
        code = "import pytest\n" + code
        tree = ast.parse(code)
    forbidden_calls = {"eval", "exec", "compile", "__import__"}
    forbidden_imports = {"os", "subprocess", "socket", "requests", "urllib", "http", "ftplib", "shutil", "ctypes"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in forbidden_calls:
            raise ValueError(f"Forbidden generated code call: {node.func.id}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr.lower() in {"system", "popen", "popen2", "check_call", "check_output"}:
            raise ValueError(f"Forbidden generated process call: {node.func.attr}")
        if isinstance(node, ast.Import):
            names = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [(node.module or "").split(".")[0]]
        else:
            names = []
        blocked = forbidden_imports.intersection(names)
        if blocked:
            raise ValueError(f"Forbidden generated test import: {sorted(blocked)}")
    return code


def _project_source_import_bindings(project_root: Path) -> dict[str, set[tuple[str, str]]]:
    source_bindings: dict[str, set[tuple[str, str]]] = {}
    ignored = {".git", ".venv", "venv", "__pycache__", "site-packages", "node_modules", "build", "dist"}
    for current, directories, filenames in os.walk(project_root):
        relative_dir = Path(current).relative_to(project_root)
        directories[:] = [name for name in directories if name not in ignored and name != "smarttest_generated"]
        if any(part in {"tests", "test"} for part in relative_dir.parts):
            continue
        for filename in filenames:
            if not filename.endswith(".py"):
                continue
            path = Path(current) / filename
            try:
                source_tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
            except (OSError, SyntaxError):
                continue
            parents = {child: parent for parent in ast.walk(source_tree) for child in ast.iter_child_nodes(parent)}
            for node in ast.walk(source_tree):
                if _is_optional_import(node, parents):
                    continue
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        bound = alias.asname or alias.name.split(".", 1)[0]
                        source_bindings.setdefault(bound, set()).add((alias.name.split(".", 1)[0], alias.name))
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        bound = alias.asname or alias.name
                        source_bindings.setdefault(bound, set()).add((node.module.split(".", 1)[0], node.module + "." + alias.name))
    return source_bindings


def _is_optional_import(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """Optional imports guarded by an ImportError handler are not hard requirements."""
    child = node
    parent = parents.get(child)
    while parent:
        if isinstance(parent, (ast.Try, getattr(ast, "TryStar", ast.Try))) and child in parent.body:
            for handler in parent.handlers:
                if handler.type is None:
                    return True
                names = {item.id for item in ast.walk(handler.type) if isinstance(item, ast.Name)}
                if names.intersection({"ImportError", "ModuleNotFoundError"}):
                    return True
        child, parent = parent, parents.get(parent)
    return False


def _declared_project_import_roots(project_root: Path) -> set[str]:
    try:
        declared, _inferred = _project_dependencies(project_root)
    except (OSError, ValueError, TypeError):
        declared = []
    distributions = {re.sub(r"[-_.]+", "-", match.group(1)).lower()
                     for line in declared if (match := re.match(r"\s*([A-Za-z0-9_.-]+)", str(line)))}
    roots = {name.replace("-", "_") for name in distributions}
    roots.update(module for module, distribution in IMPORT_TO_DISTRIBUTION.items()
                 if re.sub(r"[-_.]+", "-", distribution).lower() in distributions)
    return roots


def _repair_candidate_import_conflicts(code: str, project_root: Path) -> str | None:
    """Rewrite a wrong candidate import only when one exact source import proves the replacement."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    bindings = _project_source_import_bindings(project_root)
    declared = _declared_project_import_roots(project_root)
    lines = code.splitlines()
    changed = False
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Import) or len(node.names) != 1:
            continue
        if _is_optional_import(node, parents):
            continue
        alias = node.names[0]
        bound = alias.asname or alias.name.split(".", 1)[0]
        candidate_root = alias.name.split(".", 1)[0]
        providers = bindings.get(bound, set())
        if not providers or candidate_root in declared or any(root == candidate_root for root, _ in providers):
            continue
        if len(providers) != 1:
            continue
        _root, qualified = next(iter(providers))
        if "." not in qualified:
            continue
        module, imported = qualified.rsplit(".", 1)
        replacement = f"from {module} import {imported}"
        if bound != imported:
            replacement += f" as {bound}"
        lines[node.lineno - 1] = " " * node.col_offset + replacement
        changed = True
    if not changed:
        return None
    corrected = "\n".join(lines)
    try:
        ast.parse(corrected)
    except SyntaxError:
        return None
    return corrected


def _generated_import_conflicts(tree: ast.Module, project_root: Path) -> list[str]:
    """Detect a candidate-only package import that conflicts with a source import alias."""
    source_bindings = _project_source_import_bindings(project_root)
    declared_roots = _declared_project_import_roots(project_root)
    conflicts = []
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Import):
            continue
        if _is_optional_import(node, parents):
            continue
        for alias in node.names:
            bound = alias.asname or alias.name.split(".", 1)[0]
            candidate_root = alias.name.split(".", 1)[0]
            providers = source_bindings.get(bound, set())
            if (providers and candidate_root not in declared_roots
                    and all(provider_root != candidate_root for provider_root, _provider in providers)):
                source_provider = sorted(provider for _root, provider in providers)[0]
                conflicts.append(
                    f"`import {alias.name}` is unsupported by the project manifest and conflicts with source binding `{bound}` from `{source_provider}`; use the source-backed import or another declared API"
                )
    return conflicts


def _pytest_test_nodes(tree: ast.Module) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Return pytest-discoverable module functions and class test methods."""
    nodes = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            nodes.append(node)
        elif isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"):
                    nodes.append(child)
    return nodes


def _duplicate_pytest_test_names(tree: ast.Module) -> bool:
    """Reject duplicate names only within one pytest namespace.

    A test method named `test_create` in two different test classes is valid;
    flattening the AST with ast.walk incorrectly rejected that common pattern.
    """
    scopes: list[list[str]] = []
    module_tests = [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")]
    scopes.append(module_tests)
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            scopes.append([child.name for child in node.body if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_")])
    return any(len(names) != len(set(names)) for names in scopes)


def generate_node(state: dict[str, Any]) -> dict[str, Any]:
    context = state.get("source_context", "")
    prior = state.get("critic_feedback", "")
    mutation_targets = state.get("mutation_repair_targets", [])
    if mutation_targets:
        prior += (
            "\nDeterministic mutation gaps not killed by the reference suite or current generated tests:\n"
            + "\n".join(f"- {item}" for item in mutation_targets[:8])
            + "\nAdd independent assertions that distinguish these observed source mutations. Preserve every passing test."
        )
    previous_code = state.get("generated_tests", "")
    previous_execution = state.get("execution_result", {})
    _, baseline_reproductions = build_problem_ledger(
        execution=previous_execution, baseline=state.get("baseline_results") or {},
        previous=state.get("problem_ledger", []), iteration=int(state.get("iteration", 0)),
    )
    failed_names = sorted(set(previous_execution.get("generated_failed_tests", [])))
    unrepairable = set(previous_execution.get("unrepairable_generated_tests", []))
    failed_names = [name for name in failed_names if name not in unrepairable]
    generated_import_defects = set(previous_execution.get("generated_import_defects", []))
    deterministic_import_repair_applied = False
    deterministic_import_only_candidate = False
    resolved_import_tests: set[str] = set(previous_execution.get("generated_import_defect_tests", []))
    if previous_code and generated_import_defects:
        try:
            previous_tree = ast.parse(previous_code)
            conflict_messages = _generated_import_conflicts(previous_tree, Path(state["project_path"]))
            conflict_roots = {
                match.group(1).split(".", 1)[0]
                for item in conflict_messages
                if (match := re.search(r"`import\s+([A-Za-z_][\w.]*)`", item))
            }
            if not resolved_import_tests:
                for test in _pytest_test_nodes(previous_tree):
                    roots = {
                        alias.name.split(".", 1)[0]
                        for node in ast.walk(test) if isinstance(node, ast.Import)
                        for alias in node.names
                    }
                    if roots.intersection(generated_import_defects & conflict_roots):
                        resolved_import_tests.add(test.name)
            corrected = _repair_candidate_import_conflicts(previous_code, Path(state["project_path"]))
            if corrected and not _generated_import_conflicts(ast.parse(corrected), Path(state["project_path"])):
                previous_code = corrected
                deterministic_import_repair_applied = True
                failed_names = [name for name in failed_names if name not in resolved_import_tests]
        except (SyntaxError, OSError):
            pass
    if previous_code and generated_import_defects and not failed_names and not deterministic_import_repair_applied:
        try:
            failed_names = sorted({node.name for node in _pytest_test_nodes(ast.parse(previous_code))})
        except SyntaxError:
            failed_names = []
    critic_targets = [name for name in state.get("critic_repair_targets", []) if name not in resolved_import_tests]
    repair_targets = sorted(set(failed_names) | set(critic_targets))
    deterministic_import_only_candidate = bool(deterministic_import_repair_applied and not repair_targets)
    if deterministic_import_repair_applied:
        generated_import_defects.clear()
    full_suite_repair = bool(previous_execution.get("full_suite_repair") and not generated_import_defects)
    passing_names = [name for name in previous_execution.get("generated_passed_tests", []) if name not in repair_targets]
    # Baseline failures belong to existing project tests; they are diagnostic
    # context, not generated-test repair targets and must not switch the first
    # generation into full-suite replacement mode.
    failure_context = _generator_failure_context(state, exclude_tests=resolved_import_tests)
    if unrepairable:
        failure_context += "\nThese generated tests call explicit source placeholders and are blocked by the project implementation; preserve their real failures and do not rewrite their expected values or project code: " + ", ".join(sorted(unrepairable))
    baseline_diagnostics = _baseline_failure_context(state)
    generation_errors = (previous_execution or {}).get("generation_errors", [])
    if generation_errors:
        failure_context += "\nGeneration validation errors from the previous iteration:\n" + "\n".join(f"- {item}" for item in generation_errors)
    if previous_code and previous_execution:
        if repair_targets or failure_context:
            prior = (
                prior
                + ("\nReplace only these failed or critic-targeted generated tests: " + ", ".join(repair_targets) if repair_targets else "\nNo generated test itself was identified as failing; use the existing-suite failures below as diagnostics, without changing existing tests.")
                + "\nOther passing generated tests are retained automatically: " + ", ".join(passing_names)
                + "\n"
                + (_failure_repair_context(previous_code, previous_execution.get("failure_details", ""), failed_names) if failed_names else "Use only actionable critic evidence to repair; source-placeholder failures are blocked, not generator targets.")
                + failure_context
            )
        else:
            prior = (
                prior
                + "\nAll previous generated tests passed and will be retained. Add only new tests that target the remaining uncovered lines or branches; do not repeat previous test names or behaviors."
            )
    if generated_import_defects:
        prior += (
            "\nConfirmed candidate-only import defect: " + ", ".join(sorted(generated_import_defects))
            + ". Correct only the generated imports/functions from project source or declared dependencies; "
              "do not install a new dependency, change expected behavior, or discard unrelated assertions. "
              "The named functions are unexecuted because module collection stopped, not behaviorally failed."
        )
    if deterministic_import_repair_applied:
        prior += (
            "\nA deterministic source-backed import correction was already applied to the previous suite; "
            "preserve it and do not reintroduce the conflicting import or install a package."
        )
    open_generator_tasks = [
        task for task in state.get("problem_ledger", [])
        if task.get("owner") == "generator" and task.get("status") not in {"VERIFIED", "FIXED"}
    ]
    if open_generator_tasks:
        prior += "\n\nPERSISTENT GENERATOR TASKS (exact targets, prior attempts, and required verification):\n" + json.dumps(
            open_generator_tasks[:20], ensure_ascii=False
        )[:5000]
        if any(int(task.get("attempts", 1)) > 1 for task in open_generator_tasks):
            prior += (
                "\nA prior repair attempt did not verify these tasks. Do not repeat its code or recommendation unchanged; "
                "use the latest execution evidence to choose a different, smaller correction and preserve unrelated passing tests."
            )
    elif baseline_diagnostics:
        prior += "\nExisting-suite baseline failures are diagnostic only; do not reproduce or repair them. Generate independent tests from the analyst plan."
    existing = state.get("existing_tests_context", "") or "\n".join(state.get("existing_test_files", []))
    prompt = build_generic_generation_prompt(
        source=context, uncovered=state.get("uncovered_details", []), existing_tests=existing,
        existing_test_names=state.get("existing_test_names", []), feedback=prior,
        existing_fixture_names=state.get("existing_fixture_names", []), baseline_diagnostics=baseline_diagnostics,
        task_context=state.get("task_context", ""),
        repair_targets=repair_targets if previous_code else [],
        passing_generated_tests=passing_names if previous_code else [],
        analysis_plan=state.get("analysis_plan", {}),
        project_intelligence=state.get("project_intelligence_context", ""),
        iteration=int(state.get("iteration", 0)),
        generation_mode=(
            "FAILURE_REPAIR" if repair_targets or failure_context or full_suite_repair or deterministic_import_repair_applied else
            "QUALITY_IMPROVEMENT" if state.get("critic_repair_targets") else
            "INITIAL_GENERATION" if not previous_code else
            "COVERAGE_IMPROVEMENT"
        ),
        full_suite_repair=full_suite_repair,
    )
    if failure_context and not previous_code:
        prompt += "\n\n" + failure_context
    prompt += _generator_priority_evidence(state)
    prompt += (
        "\n\nRESPONSE-SIZE CONTRACT: return only test code; do not redefine project functions or invent fixtures. "
        "Address every prioritized scenario that has a source-backed oracle; let explicitly uncertain scenarios remain marked as deferred by the post-generation evidence audit. "
        "Use decisive assertions; avoid redundant input lists, prose, and unrelated edge cases. Do not optimize for a fixed test count. "
        "A complete parseable module is more valuable than many tests; never end mid-statement."
    )
    generation_started = time.perf_counter()
    generation_role = "generator_repair" if previous_code and (repair_targets or failure_context or full_suite_repair or deterministic_import_repair_applied) else "generator"
    generation_profile = agent_profile(generation_role, state)
    prompt, _prompt_meta = configure_prompt(prompt, generation_role, generation_profile)
    prompt_dir = Path(state["run_dir"]) / "prompts"
    prompt_dir.mkdir(parents=True, exist_ok=True)
    (prompt_dir / f"generator_iteration-{int(state.get('iteration', 0))}{'_repair-' + str(state.get('repair_attempt', 0)) if state.get('repair_attempt', 0) else ''}.txt").write_text(prompt, encoding="utf-8")
    llm_timeout = _bounded_llm_timeout(state, max(10, int(generation_profile["timeout_seconds"])))
    max_calls = int(state.get("max_llm_calls", max(8, int(state.get("max_iterations", 2)) * 8)))
    if int(state.get("llm_calls", 0)) >= max_calls and not deterministic_import_only_candidate:
        raise RuntimeError(f"LLM call budget exhausted ({max_calls}) before test generation.")
    iteration = int(state.get("iteration", 0))
    repair_attempt = int(state.get("repair_attempt", 0))
    attempt_suffix = f"_repair-{repair_attempt}" if repair_attempt else ""
    prompt_dir = Path(state["run_dir"]) / "prompts"
    prompt_dir.mkdir(parents=True, exist_ok=True)
    (prompt_dir / f"generator_iteration-{iteration}{attempt_suffix}.txt").write_text(prompt, encoding="utf-8")
    raw_path = prompt_dir / f"generator_response_iteration-{iteration}{attempt_suffix}.txt"
    deterministic_plan_repair_applied = False
    deterministic_marker_repair_applied = False
    generation_token_budget = max(64, int(generation_profile["max_output_tokens"]))
    deterministic_candidate = previous_code if deterministic_import_only_candidate else None
    if previous_code and generated_import_defects and not deterministic_import_repair_applied:
        deterministic_candidate = _repair_candidate_import_conflicts(previous_code, Path(state["project_path"]))
        if deterministic_candidate and _generated_import_conflicts(ast.parse(deterministic_candidate), Path(state["project_path"])):
            deterministic_candidate = None
    if deterministic_candidate:
        response = deterministic_candidate
        truncated_response = False
        llm_calls = 0
        persisted_calls = int(state.get("llm_calls", 0))
        deterministic_import_repair_applied = True
        raw_responses = [response, "[Deterministic import repair: unique source-backed import alias substituted; test bodies/assertions preserved; no dependency installed and no LLM call made.]"]
        raw_path.write_text("\n\n".join(raw_responses), encoding="utf-8")
        _record_phase(state, "generator", "deterministic_repair", "Import candidat remplacé par son unique import source déclaré; assertions préservées sans appel LLM ni installation.")
    else:
        persisted_calls = _record_llm_call(state["run_dir"], generation_role, iteration, prompt_chars=len(prompt), max_output_tokens=generation_token_budget)
        response = _timed_llm_call(ask_llm, prompt, run_dir=state["run_dir"], call_number=persisted_calls, timeout_seconds=llm_timeout, max_retries=0, wall_timeout_seconds=llm_timeout, max_output_tokens=generation_token_budget, model_name=generation_profile["model"], num_ctx=generation_profile["num_ctx"], num_thread=generation_profile["num_thread"], keep_alive=generation_profile["keep_alive"], provider=generation_profile["provider"], base_url=generation_profile["base_url"], api_key_env=generation_profile["api_key_env"], api_key_ref=generation_profile.get("api_key_ref"), temperature=generation_profile["temperature"], top_p=generation_profile.get("top_p"), provider_status_callback=_provider_status_callback(state, "generator"), reasoning_effort=generation_profile.get("reasoning_effort"))
        truncated_response = getattr(response, "finish_reason", None) == "length"
        if truncated_response:
            _record_phase(state, "generator", "truncated", f"finish_reason=length à {generation_token_budget} tokens; réponse marquée tronquée et réparation ciblée guidée par son profil indépendant.")
        llm_calls = 1
        raw_responses = [response]
        raw_path.write_text(response, encoding="utf-8")
    fixture_reuse = set()
    try:
        code = _extract_code(response, state.get("existing_test_names", []), Path(state["project_path"]), state.get("existing_fixture_names", []))
        structural_fix = _repair_unambiguous_test_markers(code, state)
        if structural_fix:
            code = _extract_code(structural_fix, state.get("existing_test_names", []), Path(state["project_path"]), state.get("existing_fixture_names", []))
            _record_phase(state, "generator", "deterministic_repair", "Marqueur pytest ajouté depuis le scénario Analyste non ambigu; assertions et comportement laissés intacts.")
            raw_responses.append("[AST repair: added only the analyst-proven unit/integration marker; no extra LLM call.]")
            raw_path.write_text("\n\n".join(raw_responses), encoding="utf-8")
            deterministic_marker_repair_applied = True
        fixture_reuse.update(_test_fixture_arguments(code).intersection(state.get("existing_fixture_names", [])))
        visibility_errors = _validate_fixture_visibility(code, state)
        if visibility_errors:
            raise ValueError(" ".join(visibility_errors))
        if not previous_code:
            plan_gaps = _deterministic_plan_gaps(code, state.get("analysis_plan", {}), state.get("project_intelligence", {}))
            if plan_gaps:
                raise ValueError("Generated suite does not exercise deterministic analyst scenarios: " + " ".join(plan_gaps))
        if state.get("require_test_type_markers"):
            validate_generated_test_types(code)
    except (SyntaxError, ValueError) as first_error:
        if not deterministic_marker_repair_applied and ("test needs exactly one" in str(first_error) or "unclassified:" in str(first_error)):
            structural_fix = _repair_unambiguous_test_markers(locals().get("code", response), state)
            if structural_fix:
                code = _extract_code(structural_fix, state.get("existing_test_names", []), Path(state["project_path"]), state.get("existing_fixture_names", []))
                _record_phase(state, "generator", "deterministic_repair", "Marqueurs pytest ajoutés par preuve du plan Analyste; aucun appel LLM de réparation nécessaire.")
                raw_responses.append("[AST repair: added the single unit/integration marker established by the Analyste plan; no extra LLM call.]")
                raw_path.write_text("\n\n--- deterministic structural repair ---\n\n".join(raw_responses), encoding="utf-8")
                deterministic_marker_repair_applied = True
                first_error = None
        if first_error is None:
            pass
        elif int(state.get("llm_calls", 0)) + llm_calls >= max_calls:
            return _generation_validation_failure(state, first_error, llm_calls, persisted_calls, raw_path)
        if first_error is not None:
            repair_prompt = (
                "Repair this generated pytest module after deterministic local validation failed. Return only a short, complete, parseable test module. "
                "Do not redefine production functions, invent fixtures, repeat broad input lists, or edit existing tests/source. "
                "Address every source-backed planned scenario needed for the remaining gaps. Do not silently drop scenarios or optimize for a fixed test count; defer only when the contract has no reliable oracle. "
                "Use imports/fixtures only when shown below.\n\n"
                "VALIDATION DIAGNOSTIC: " + str(first_error) + "\n\n"
                + _generator_priority_evidence(state)
                + "\n\nVISIBLE SOURCE:\n" + str(context)[:1800]
                + "\n\nTASK CONTRACT:\n" + str(state.get("task_context", ""))[:900]
                + "\n\nACCESSIBLE FIXTURES:\n" + json.dumps(state.get("existing_fixture_names", []), ensure_ascii=False)
                + "\n\nPREVIOUS RESPONSE (repair syntax/validation issue; do not copy excessive cases):\n" + response[:1400]
            )
            repair_profile = agent_profile("generator_repair", state)
            repair_reasoning_effort = repair_profile.get("reasoning_effort")
            if (truncated_response and repair_profile["provider"] == "openai-compatible"
                    and repair_profile["model"].startswith("openai/gpt-oss-")
                    and "api.groq.com" in repair_profile["base_url"]):
                # Keep the independent repair token budget; lower hidden reasoning only after observed truncation.
                repair_reasoning_effort = "low"
                _record_phase(state, "generator", "repair_budget_adapted", "Réparation GPT-OSS Groq en reasoning_effort=low après finish_reason=length; max_output_tokens inchangé.")
            repair_prompt, _ = configure_prompt(repair_prompt, "generator_repair", repair_profile)
            (prompt_dir / f"generator_repair_iteration-{iteration}{attempt_suffix}.txt").write_text(repair_prompt, encoding="utf-8")
            repair_timeout = _bounded_repair_timeout(state, int(repair_profile["timeout_seconds"]))
            repair_token_budget = max(64, int(repair_profile["max_output_tokens"]))
            persisted_calls = _record_llm_call(state["run_dir"], "generator_repair", iteration, prompt_chars=len(repair_prompt), max_output_tokens=repair_token_budget)
            response = _timed_llm_call(ask_llm, repair_prompt, run_dir=state["run_dir"], call_number=persisted_calls, timeout_seconds=repair_timeout, max_retries=0, wall_timeout_seconds=repair_timeout, max_output_tokens=repair_token_budget, model_name=repair_profile["model"], num_ctx=repair_profile["num_ctx"], num_thread=repair_profile["num_thread"], keep_alive=repair_profile["keep_alive"], provider=repair_profile["provider"], base_url=repair_profile["base_url"], api_key_env=repair_profile["api_key_env"], api_key_ref=repair_profile.get("api_key_ref"), temperature=repair_profile["temperature"], top_p=repair_profile.get("top_p"), provider_status_callback=_provider_status_callback(state, "generator"), reasoning_effort=repair_reasoning_effort or repair_profile.get("reasoning_effort"))
            llm_calls += 1
            raw_responses.append(response)
            raw_path.write_text("\n\n--- repair response ---\n\n".join(raw_responses), encoding="utf-8")
            try:
                code = _extract_code(response, state.get("existing_test_names", []), Path(state["project_path"]), state.get("existing_fixture_names", []))
                repair_marker_fix = _repair_unambiguous_test_markers(code, state)
                if repair_marker_fix:
                    code = _extract_code(repair_marker_fix, state.get("existing_test_names", []), Path(state["project_path"]), state.get("existing_fixture_names", []))
                    _record_phase(state, "generator", "deterministic_repair", "Marqueur pytest ajouté au module réparé depuis le scénario Analyste non ambigu; assertions et comportement laissés intacts.")
                    raw_responses.append("[AST repair: added only the analyst-proven unit/integration marker to the repair response; no further LLM call.]")
                    raw_path.write_text("\n\n--- deterministic structural repair ---\n\n".join(raw_responses), encoding="utf-8")
                    deterministic_marker_repair_applied = True
                fixture_reuse.update(_test_fixture_arguments(code).intersection(state.get("existing_fixture_names", [])))
                visibility_errors = _validate_fixture_visibility(code, state)
                if visibility_errors:
                    raise ValueError(" ".join(visibility_errors))
                if not previous_code:
                    plan_gaps = _deterministic_plan_gaps(code, state.get("analysis_plan", {}), state.get("project_intelligence", {}))
                    if plan_gaps:
                        raise ValueError("Repaired suite still misses deterministic analyst scenarios: " + " ".join(plan_gaps))
                if state.get("require_test_type_markers"):
                    validate_generated_test_types(code)
            except (SyntaxError, ValueError) as second_error:
                if not previous_code and "deterministic analyst scenarios" in str(second_error):
                    repaired = _synthesize_simple_exception_branch_test(code, state)
                    if repaired:
                        remaining = [*_validate_fixture_visibility(repaired, state),
                                     *_deterministic_plan_gaps(repaired, state.get("analysis_plan", {}), state.get("project_intelligence", {}))]
                        try:
                            ast.parse(repaired)
                            if state.get("require_test_type_markers"):
                                validate_generated_test_types(repaired)
                        except (SyntaxError, ValueError) as validation_error:
                            remaining.append(str(validation_error))
                        if not remaining:
                            code = repaired
                            deterministic_plan_repair_applied = True
                            raw_responses.append("[Deterministic AST repair appended a source-proven direct-exception branch test; prior tests preserved.]")
                            raw_path.write_text("\n\n--- repair response ---\n\n".join(raw_responses), encoding="utf-8")
                        else:
                            return _generation_validation_failure(state, ValueError("Deterministic scenario repair failed preflight: " + " ".join(remaining)), llm_calls, persisted_calls, raw_path)
                    else:
                        return _generation_validation_failure(state, second_error, llm_calls, persisted_calls, raw_path)
                else:
                    return _generation_validation_failure(state, second_error, llm_calls, persisted_calls, raw_path)
    # A later proposal is a patch to the suite, never an implicit wholesale
    # replacement. Keep all prior tests unless execution evidence identified a
    # collection/syntax defect that requires a full-suite repair. This also
    # protects valid tests when an iteration is resumed without its transient
    # execution state.
    if previous_code and not full_suite_repair and not deterministic_import_only_candidate:
        code = _merge_retry_tests(
            previous_code,
            code,
            repair_targets,
            state.get("existing_test_names", []),
            Path(state["project_path"]),
            state.get("existing_fixture_names", []),
        )
    generation_duration = round(time.perf_counter() - generation_started, 3)
    destination = Path(state["run_dir"]) / "generated_tests" / "test_generated.py"
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Keep the stable path pointed at the latest candidate; every prior
    # iteration remains preserved in its iteration-specific artifact.
    iteration_file = destination.with_name(f"test_generated_iteration-{iteration}{attempt_suffix}.py")
    iteration_file.write_text(code + "\n", encoding="utf-8")
    destination.write_text(code + "\n", encoding="utf-8")
    raw_path.write_text("\n\n--- repair response ---\n\n".join(raw_responses), encoding="utf-8")
    test_count = sum(1 for n in ast.walk(ast.parse(code)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_"))
    generated_types = extract_test_types(code)
    scenario_dispositions = _scenario_dispositions(code, state.get("analysis_plan") or {})
    disposition_path = Path(state["run_dir"]) / f"scenario_dispositions_iteration-{iteration}.json"
    disposition_path.write_text(json.dumps(scenario_dispositions, ensure_ascii=False, indent=2), encoding="utf-8")
    candidate_fingerprint = _candidate_fingerprint(code)
    prior_match = next((record for record in reversed(state.get("iteration_history", []))
                        if record.get("candidate_fingerprint") == candidate_fingerprint), None)
    if prior_match is None and state.get("best_candidate"):
        best_previous = state["best_candidate"]
        if _candidate_fingerprint(best_previous.get("generated_tests", "")) == candidate_fingerprint:
            prior_match = {"iteration": best_previous.get("iteration"), "execution_status": (best_previous.get("execution") or {}).get("execution_status"),
                           "generated_passed": (best_previous.get("execution") or {}).get("generated_passed", 0),
                           "generated_failed": (best_previous.get("execution") or {}).get("generated_failed", 0),
                           "critic_score": (best_previous.get("critic") or {}).get("score")}
    repeated_without_new_evidence = prior_match is not None
    mode = "FAILURE_REPAIR" if repair_targets or failure_context or full_suite_repair or deterministic_import_repair_applied else "INITIAL_GENERATION" if not previous_code else "COVERAGE_IMPROVEMENT"
    suite_contract = validate_generated_suite({"code": code, "test_file": str(iteration_file), "test_count": test_count, "generation_mode": mode, "iteration": iteration})
    trace = AgentTrace(
        agent="generator", role="Generate, repair, and extend only the isolated pytest suite", iteration=iteration,
        status="completed", inputs={"generation_mode": mode, "scenario_count": len(state.get("analysis_plan", {}).get("test_plan", [])),
                                     "repair_targets": repair_targets, "passing_tests_preserved": passing_names,
                                     "uncovered_files": len(state.get("uncovered_details", []))},
        tools_used=(["AST source-proven import repair", "AST syntax/import/name validation", "pytest history and coverage feedback"] if deterministic_import_repair_applied else ["configured LLM test generation", "AST syntax/import/name validation", "pytest history and coverage feedback"]) + (["AST source-proven direct-exception branch synthesis"] if deterministic_plan_repair_applied else []),
        actions=(["Applied deterministic source-backed candidate-import correction; preserved all test bodies and assertions"] if deterministic_import_repair_applied else ["Built iteration-specific prompt from analyst plan and critic/executor evidence", "Removed conflicting generated fixture definitions and reused project fixtures: " + ", ".join(sorted(fixture_reuse)) if fixture_reuse else "Validated generated module without fixture conflicts"]) + (["Preserved passing tests and replaced only targeted failures"] if previous_code else ["Created initial generated suite"]) + (["Preserved model tests and appended a deterministic exception test for the uncovered analyst branch after the model repeated an off-plan candidate"] if deterministic_plan_repair_applied else []),
        output_summary={"test_count": test_count, "test_types": generated_types, "test_file": str(iteration_file), "response_artifact": str(raw_path), "generation_seconds": generation_duration, "project_fixtures_reused": sorted(fixture_reuse), "scenario_dispositions": scenario_dispositions, "scenario_dispositions_path": str(disposition_path), "candidate_fingerprint": candidate_fingerprint, "duplicate_of_evaluated_candidate": bool(repeated_without_new_evidence)},
        messages=[{"to": "validation", "type": "candidate_test_suite", "path": str(iteration_file), "test_count": test_count}],
    )
    return {"generated_tests": suite_contract["code"], "generated_test_file": str(destination), "generated_test_iteration_file": suite_contract["test_file"], "generated_test_count": suite_contract["test_count"], "generation_duration_seconds": generation_duration, "generation_mode": mode, "generator_changes": {"mode": mode, "repair_targets": repair_targets, "full_suite_repair": full_suite_repair, "test_count": test_count, "project_fixtures_reused": sorted(fixture_reuse), "scenario_dispositions": scenario_dispositions, "scenario_dispositions_path": str(disposition_path), "candidate_fingerprint": candidate_fingerprint, "duplicate_of_evaluated_candidate": bool(repeated_without_new_evidence), "previous_result": prior_match}, "scenario_dispositions": scenario_dispositions, "execution_result": state.get("execution_result", {}) if repeated_without_new_evidence else {}, "execution_results": state.get("execution_result", {}) if repeated_without_new_evidence else {}, "generation_error": None, "candidate_repeated": bool(repeated_without_new_evidence), "stagnated": bool(repeated_without_new_evidence), "llm_calls": max(int(state.get("llm_calls", 0)) + llm_calls, int(locals().get("persisted_calls", 0))), "agent_trace": trace.model_dump() if hasattr(trace, "model_dump") else trace.dict(), "stage": "generated_duplicate" if repeated_without_new_evidence else "generated"}


def _fixture_names_defined(source: str) -> set[str]:
    blocks = re.findall(r"```(?:python)?\s*(.*?)```", source, re.IGNORECASE | re.DOTALL)
    source = "\n\n".join(blocks).strip() if blocks else source
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    return {
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            (isinstance(decorator, ast.Attribute) and decorator.attr == "fixture")
            or (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) and decorator.func.attr == "fixture")
            for decorator in node.decorator_list
        )
    }


_PYTEST_BUILTIN_FIXTURES = {
    "request", "tmp_path", "tmp_path_factory", "tmpdir", "tmpdir_factory", "monkeypatch",
    "capsys", "capfd", "caplog", "recwarn", "pytestconfig", "record_property",
    "record_testsuite_property", "record_xml_attribute", "cache", "doctest_namespace",
    "testdir", "event_loop", "anyio_backend", "unused_tcp_port", "unused_udp_port",
    "unused_tcp_port_factory", "unused_udp_port_factory",
}


def _test_fixture_arguments(source: str) -> set[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    return {
        arg.arg for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
        for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
        if arg.arg not in {"self", "cls"}
    }


def _validate_fixture_visibility(source: str, state: dict[str, Any]) -> list[str]:
    intel = state.get("project_intelligence") or {}
    local = {item.get("name") for item in (intel.get("fixtures") or {}).get("module_local_not_reusable", [])}
    accessible = set(state.get("existing_fixture_names", []))
    defined_here = _fixture_names_defined(source)
    unavailable = sorted((_test_fixture_arguments(source) & local) - accessible - defined_here - _PYTEST_BUILTIN_FIXTURES)
    if not unavailable:
        return []
    return ["Generated tests depend on fixtures defined only inside other test modules and unavailable to the generated module: "
            + ", ".join(unavailable) + ". Use a conftest fixture visible to tests/smarttest_generated or a self-contained setup."]


def _scenario_dispositions(source: str, plan: dict[str, Any]) -> list[dict[str, str]]:
    """Record target representation separately from the confidence of its oracle."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return [{"scenario_id": str(item.get("scenario_id", item.get("target", "unknown"))),
                 "status": "blocked_invalid_candidate", "reason": "Candidate did not parse; no target mapping is valid."}
                for item in plan.get("test_plan", [])]
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    outcomes: list[dict[str, str]] = []
    test_nodes = [node for node in _pytest_test_nodes(tree)]
    for scenario in plan.get("test_plan", []):
        target = str(scenario.get("target", ""))
        target_leaf = target.rsplit("::", 1)[-1]
        target_parts = target_leaf.rsplit(".", 1)
        target_owner, symbol = (target_parts if len(target_parts) == 2 else (None, target_leaf))
        matching_tests = []
        for test in test_nodes:
            local_classes: dict[str, set[str]] = {}
            for statement in ast.walk(test):
                if isinstance(statement, (ast.Assign, ast.AnnAssign)) and isinstance(statement.value, ast.Call):
                    func = statement.value.func
                    class_name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
                    targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                    for assigned in targets:
                        if class_name and isinstance(assigned, ast.Name):
                            local_classes.setdefault(assigned.id, set()).add(class_name)
            found = False
            for call in (node for node in ast.walk(test) if isinstance(node, ast.Call)):
                func = call.func
                if isinstance(func, ast.Name) and func.id == symbol:
                    found = True
                elif isinstance(func, ast.Attribute) and func.attr == symbol:
                    if target_owner:
                        receiver = func.value
                        observed_classes = (local_classes.get(receiver.id, set()) | {receiver.id}) if isinstance(receiver, ast.Name) else set()
                        found = target_owner in observed_classes
                    else:
                        found = True
                if found:
                    break
            if found:
                matching_tests.append(test.name)
        included = bool(matching_tests)
        sid = str(scenario.get("scenario_id", target or "unknown"))
        uncertain = str(scenario.get("oracle_confidence", "")).lower() == "uncertain" or bool(
            re.search(r"oracle.{0,50}(?:uncertain|not proven|not established|not proved)|(?:uncertain|not proven|not established|not proved).{0,50}oracle",
                      str(scenario.get("expected_behavior", "")), re.I)
        )
        if included:
            status = "target_in_candidate_behavior_unverified"
            reason = ("A candidate test calls the planned target; pytest and coverage must verify behavior. "
                      + ("The candidate represents this scenario, but its expected behavior remains uncertain." if uncertain else ""))
        elif uncertain:
            status = "deferred_uncertain_oracle"
            reason = "The Analyst did not provide a source-backed expected result; no assertion or fixture was invented."
        else:
            status = "not_addressed"
            reason = "No generated test calls the planned target; this scenario remains outstanding."
        outcomes.append({"scenario_id": sid, "target": target, "test_type": str(scenario.get("test_type", "unit")),
                         "oracle_confidence": "uncertain" if uncertain else str(scenario.get("oracle_confidence", "source_evaluated")),
                         "candidate_tests": ", ".join(sorted(set(matching_tests))), "status": status, "reason": reason})
    return outcomes


def _generator_priority_evidence(state: dict[str, Any]) -> str:
    """Place intact scenario/fixture evidence at the prompt tail so compaction preserves it."""
    plan = state.get("analysis_plan") or {}
    compact_scenarios = []
    for item in plan.get("test_plan", []):
        compact_scenarios.append({key: str(item.get(key, ""))[:140] for key in (
            "scenario_id", "target", "test_type", "priority", "category", "expected_behavior",
            "evidence", "oracle_confidence", "dependencies", "mocking_strategy",
        ) if item.get(key) is not None})
    compact_serialized = json.dumps(compact_scenarios, ensure_ascii=False, separators=(",", ":"))
    if len(compact_serialized) > 2600:
        compact_scenarios = [{key: str(item.get(key, ""))[:80] for key in (
            "scenario_id", "target", "test_type", "priority", "category", "expected_behavior",
            "oracle_confidence", "dependencies",
        ) if item.get(key) is not None} for item in plan.get("test_plan", [])]
        compact_serialized = json.dumps(compact_scenarios, ensure_ascii=False, separators=(",", ":"))
    if len(compact_serialized) > 2600:
        # Keep every scenario identity/type intact when a large plan exceeds
        # the evidence budget; the full plan remains in its run artifact.
        compact_scenarios = [{key: str(item.get(key, ""))[:80] for key in ("scenario_id", "target", "test_type", "priority") if item.get(key) is not None}
                             for item in plan.get("test_plan", [])]
        compact_serialized = json.dumps(compact_scenarios, ensure_ascii=False, separators=(",", ":"))
    fixture_items = (state.get("project_intelligence") or {}).get("fixtures", {}).get("accessible_to_generated_suite", [])
    fixture_names = set(state.get("existing_fixture_names", []))
    fixture_context: list[dict[str, str]] = []
    used = 0
    root = Path(state.get("project_path", "."))
    for item in fixture_items:
        name = str(item.get("name", ""))
        if not name or (fixture_names and name not in fixture_names):
            continue
        relative = str(item.get("path", ""))
        record = {key: str(item.get(key, ""))[:140] for key in ("name", "path", "scope", "async", "dependencies", "evidence")}
        try:
            fixture_path = (root / relative).resolve()
            fixture_path.relative_to(root.resolve())
            lines = fixture_path.read_text(encoding="utf-8", errors="replace").splitlines()
            line = max(1, int(item.get("line", 1)))
            tree = ast.parse("\n".join(lines), filename=relative)
            node = next((entry for entry in ast.walk(tree) if isinstance(entry, (ast.FunctionDef, ast.AsyncFunctionDef))
                         and entry.name == name), None)
            if node is not None:
                excerpt = "\n".join(lines[node.lineno - 1:getattr(node, "end_lineno", node.lineno)])[:650]
                record["definition"] = excerpt
        except (OSError, ValueError, SyntaxError):
            pass
        encoded_size = len(json.dumps(record, ensure_ascii=False))
        if used + encoded_size > 1200:
            continue
        fixture_context.append(record)
        used += encoded_size
    model_records = (state.get("project_intelligence") or {}).get("data_models", [])
    model_evidence = []
    for model in model_records[:16]:
        required = [field for field in model.get("fields", []) if field.get("required_for_persistence") is True]
        if required:
            model_evidence.append({"class": model.get("class"), "file": model.get("file"),
                                   "required_fields": required[:12], "evidence": model.get("evidence")})
    return (
        "\n\nPRIORITIZED ANALYST SCENARIOS (all plan entries; this intact checklist takes precedence over broad inventories):\n"
        + compact_serialized
        + "\nSOURCE-BACKED DATA MODEL CONSTRAINTS (AST evidence; satisfy required fields when persisting model instances; do not infer unspecified behavior):\n"
        + json.dumps(model_evidence, ensure_ascii=False, separators=(",", ":"))[:1800]
        + "\nVISIBLE REUSABLE FIXTURES (definitions are evidence; use only when the scenario needs them):\n"
        + json.dumps(fixture_context, ensure_ascii=False, separators=(",", ":"))
    )


def _deterministic_plan_gaps(source: str, plan: dict[str, Any], intelligence: dict[str, Any]) -> list[str]:
    """Check initial unit tests against concrete AST-derived branch input samples."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    declarations = {
        f"{module.get('file')}::{item.get('qualified_name', item.get('name'))}": item
        for module in intelligence.get("architecture", {}).get("modules", [])
        for item in module.get("declarations", [])
    }
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    gaps = []
    for scenario in plan.get("test_plan", []):
        if scenario.get("category") != "branch" or scenario.get("test_type", "unit") != "unit":
            continue
        # Analyst inputs are free-form hints in the validated contract, not
        # necessarily JSON. A non-JSON explanation must not silently disable
        # the target-presence check.
        if str(scenario.get("oracle_confidence", "")).lower() == "uncertain":
            continue
        declaration = declarations.get(str(scenario.get("target", "")))
        if not declaration:
            continue
        symbol = str(declaration.get("qualified_name", declaration.get("name", ""))).split(".")[-1]
        matching = [call for call in calls if (
            isinstance(call.func, ast.Name) and call.func.id == symbol
            or isinstance(call.func, ast.Attribute) and call.func.attr == symbol
        )]
        if not matching:
            gaps.append(f"{scenario.get('scenario_id', scenario.get('target'))}: generated tests do not call the planned target {scenario.get('target')}.")
            continue
        # The plan's sample inputs are guidance, not an AST-shape contract.
        # Parametrization, fixture values, computed expressions and wrappers
        # are validated by the actual pytest behavior and coverage evidence.
    return gaps


def _synthesize_simple_exception_branch_test(source: str, state: dict[str, Any]) -> str | None:
    """Add a proof-backed test only for an untyped function's direct, first-statement exception branch."""
    plan = state.get("analysis_plan", {})
    intelligence = state.get("project_intelligence", {})
    root = Path(state["project_path"])
    try:
        generated_tree = ast.parse(source)
    except SyntaxError:
        return None
    available_imports: dict[tuple[str, str], str] = {}
    has_pytest = False
    for node in generated_tree.body:
        if isinstance(node, ast.Import):
            has_pytest = has_pytest or any(alias.name == "pytest" for alias in node.names)
            for alias in node.names:
                available_imports[(alias.name, "*")] = alias.asname or alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            has_pytest = has_pytest or node.module == "pytest"
            for alias in node.names:
                available_imports[(node.module or "", alias.name)] = alias.asname or alias.name
    for scenario in plan.get("test_plan", []):
        if scenario.get("test_type", "unit") != "unit" or scenario.get("category") != "branch":
            continue
        try:
            inputs = json.loads(scenario.get("inputs", ""))
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(inputs, dict) or not inputs:
            continue
        filename, separator, qualified = str(scenario.get("target", "")).partition("::")
        if not separator or "." in qualified:
            continue
        module_name = Path(filename).with_suffix("").as_posix().replace("/", ".")
        call_name = available_imports.get((module_name, qualified))
        if not call_name:
            continue
        module = next((item for item in intelligence.get("architecture", {}).get("modules", [])
                       if item.get("file") == filename), None)
        branch = next((item for item in intelligence.get("branches", [])
                       if item.get("target") == scenario.get("target") and item.get("condition_samples", {}).get("true") == inputs), None)
        if not module or not branch or branch.get("then_outcome", {}).get("kind") != "raise":
            continue
        project_file = root / filename
        try:
            source_tree = ast.parse(project_file.read_text(encoding="utf-8", errors="replace"), filename=filename)
        except (OSError, SyntaxError):
            continue
        function = next((node for node in source_tree.body
                         if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == qualified), None)
        if not function or any(arg.arg in {"self", "cls"} for arg in (*function.args.posonlyargs, *function.args.args)):
            continue
        branch_node = next((node for node in ast.walk(function)
                            if isinstance(node, ast.If) and node.lineno == branch.get("line")), None)
        statements = [item for item in function.body if not (isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant) and isinstance(item.value.value, str))]
        if not branch_node or not statements or statements[0] is not branch_node or not branch_node.body or not isinstance(branch_node.body[0], ast.Raise):
            continue
        condition = branch_node.test
        if not isinstance(condition, ast.Compare) or len(condition.ops) != 1 or len(condition.comparators) != 1:
            continue
        left, right, operator = condition.left, condition.comparators[0], condition.ops[0]
        if not isinstance(left, ast.Name) or not isinstance(right, ast.Name):
            continue
        comparison_values = {left.id: inputs.get(left.id), right.id: inputs.get(right.id)}
        left_value, right_value = comparison_values[left.id], comparison_values[right.id]
        try:
            condition_true = (
                left_value < right_value if isinstance(operator, ast.Lt) else
                left_value <= right_value if isinstance(operator, ast.LtE) else
                left_value > right_value if isinstance(operator, ast.Gt) else
                left_value >= right_value if isinstance(operator, ast.GtE) else
                left_value == right_value if isinstance(operator, ast.Eq) else
                left_value != right_value if isinstance(operator, ast.NotEq) else None
            )
        except TypeError:
            continue
        if condition_true is not True:
            continue
        raised = branch_node.body[0].exc
        exception = raised.func.id if isinstance(raised, ast.Call) and isinstance(raised.func, ast.Name) else raised.id if isinstance(raised, ast.Name) else ""
        if exception not in {"ValueError", "TypeError", "KeyError", "IndexError", "RuntimeError", "Exception"}:
            continue
        positional = [*function.args.posonlyargs, *function.args.args]
        if function.args.posonlyargs:
            continue
        default_start = len(positional) - len(function.args.defaults)
        args = []
        for index, argument in enumerate(positional):
            if argument.arg in inputs:
                args.append(f"{argument.arg}={inputs[argument.arg]!r}")
            elif index >= default_start:
                continue
            else:
                observed = next((value for value in inputs.values() if isinstance(value, (int, float, str, bool))), None)
                neutral = 0 if isinstance(observed, (int, float)) and not isinstance(observed, bool) else "" if isinstance(observed, str) else False if isinstance(observed, bool) else None
                args.append(f"{argument.arg}={neutral!r}")
        if function.args.vararg or function.args.kwarg:
            continue
        keyword_defaults = {item.arg: default for item, default in zip(function.args.kwonlyargs, function.args.kw_defaults) if default is not None}
        for argument in function.args.kwonlyargs:
            if argument.arg in inputs:
                args.append(f"{argument.arg}={inputs[argument.arg]!r}")
            elif argument.arg not in keyword_defaults:
                observed = next((value for value in inputs.values() if isinstance(value, (int, float, str, bool))), None)
                neutral = 0 if isinstance(observed, (int, float)) and not isinstance(observed, bool) else "" if isinstance(observed, str) else False if isinstance(observed, bool) else None
                args.append(f"{argument.arg}={neutral!r}")
        scenario_name = re.sub(r"[^A-Za-z0-9_]", "_", str(scenario.get("scenario_id", "branch")))
        test_name = f"test_smarttest_{qualified}_{scenario_name}"
        if test_name in {node.name for node in ast.walk(generated_tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}:
            continue
        marker = "@pytest.mark.smarttest_unit\n" if state.get("require_test_type_markers") else ""
        prefix = "" if has_pytest else "import pytest\n\n"
        call = f"{call_name}({', '.join(args)})"
        addition = f"\n\n{marker}def {test_name}():\n    with pytest.raises({exception}):\n        {call}\n"
        return source.rstrip() + "\n" + prefix + addition
    return None


def _generation_validation_failure(state: dict[str, Any], error: Exception, llm_calls: int, persisted_calls: int, raw_path: Path) -> dict[str, Any]:
    """Route invalid model output through the critic and next repair iteration."""
    message = f"{type(error).__name__}: {error}"
    execution = {
        "execution_status": "generation_error", "exit_code": 1, "timed_out": False,
        "collected_tests": 0, "passed_tests": 0, "failed_tests": 0, "skipped_tests": 0,
        "generation_errors": [message], "failure_details": message,
        "repair_recommendations": ["Return valid, non-duplicate pytest tests that address the analyst plan and critic findings."],
    }
    trace = AgentTrace(
        agent="generator", role="Generate and validate an isolated pytest suite",
        iteration=int(state.get("iteration", 0)), status="partial",
        inputs={"generation_mode": state.get("generation_mode", "initial"), "existing_test_names": state.get("existing_test_names", [])},
        tools_used=["configured LLM test generation", "AST syntax/import/name validation"],
        actions=["Rejected invalid model output", "Forwarded the validation diagnostic to the critic for a targeted retry"],
        output_summary={"generation_status": "invalid_output", "error": message, "response_artifact": str(raw_path)},
        messages=[{"to": "critic", "type": "generation_validation_failure", "error": message}],
    )
    serialized = trace.model_dump() if hasattr(trace, "model_dump") else trace.dict()
    return {
        "generated_tests": state.get("generated_tests", ""),
        "execution_result": execution, "execution_results": execution,
        "generation_error": message, "generated_test_count": 0,
        "generation_mode": state.get("generation_mode", "FAILURE_REPAIR"),
        "llm_calls": max(int(state.get("llm_calls", 0)) + llm_calls, persisted_calls),
        "agent_trace": serialized, "agent_traces": [*state.get("agent_traces", []), serialized],
        "stage": "generation_invalid",
    }


def execute_node(state: dict[str, Any]) -> dict[str, Any]:
    execution_timeout = _bounded_runner_timeout(state, int(state.get("timeout_seconds", 120)))
    repair_attempt = int(state.get("repair_attempt", 0))
    iteration_dir = f"iteration-{state.get('iteration', 0)}" + (f"-repair-{repair_attempt}" if repair_attempt else "")
    # Raw environment values deliberately stay out of the LangGraph state and
    # persisted checkpoints. The runner reconstructs them from project test
    # fixtures plus the run's approved variable-name mappings.
    result = run_in_docker(state["project_path"], Path(state["run_dir"]) / iteration_dir, state["generated_tests"], timeout_seconds=execution_timeout, image=state.get("docker_image", "smarttest-runner:latest"), project_intelligence=state.get("project_intelligence"))
    regression_evidence = None
    fixed_project = state.get("benchmark_regression_project_path")
    if fixed_project:
        buggy_result = result
        fixed_result = run_in_docker(
            fixed_project, Path(state["run_dir"]) / f"{iteration_dir}-fixed",
            state["generated_tests"], timeout_seconds=execution_timeout,
            image=state.get("docker_image", "smarttest-runner:latest"), project_intelligence=state.get("project_intelligence"),
        )
        buggy_failed = {
            failure.get("name") for failure in buggy_result.get("test_failures", [])
            if failure.get("outcome") in {"failure", "failed"}
            and failure.get("name") in set(buggy_result.get("generated_failed_tests", []))
        }
        fixed_passed = set(fixed_result.get("generated_passed_tests", []))
        detected = sorted(buggy_failed & fixed_passed)
        fields = ("execution_status", "exit_code", "collected", "passed", "failed", "errors", "generated_passed_tests", "generated_failed_tests", "coverage")
        regression_evidence = {
            "protocol": "same generated suite on buggy base and fixed commit; reference patch withheld from agents",
            "buggy": {key: buggy_result.get(key) for key in fields},
            "fixed": {key: fixed_result.get(key) for key in fields},
            "detected_regression_tests": detected,
            "detection_success": bool(detected),
        }
        # Validity/coverage are measured on the fixed tree. Failing an
        # assertion on the buggy tree is expected positive regression evidence.
        result = fixed_result
        result["regression_evidence"] = regression_evidence
    output = result.pop("output", "")
    if result.get("exit_code") and not result.get("test_failures"):
        result["runner_diagnostic"] = output[-4000:]
    failures = result.get("test_failures", [])
    generated_file_name = result.get("generated_test_file_name", "")
    generated_import_defects = set(result.get("generated_import_defects", []))
    # A missing import from inside a generated test can fail during the test
    # call; it is still a test defect when the project source proves the
    # correct binding. Detect it from the complete candidate AST without
    # upgrading it to an infrastructure blocker.
    try:
        candidate_tree = ast.parse(state.get("generated_tests", ""))
        source_backed_conflicts = _generated_import_conflicts(candidate_tree, Path(state["project_path"]))
    except (SyntaxError, OSError):
        source_backed_conflicts = []
    conflict_roots = {
        match.group(1).split(".", 1)[0]
        for conflict in source_backed_conflicts
        if (match := re.search(r"`import\s+([A-Za-z_][\w.]*)`", conflict))
    }
    missing_roots = {
        match.group(1).split(".", 1)[0]
        for failure in failures
        if (match := re.search(r"No module named ['\"]([^'\"]+)['\"]", failure.get("detail", ""), re.I))
    }
    confirmed_candidate_imports = conflict_roots.intersection(missing_roots)
    if confirmed_candidate_imports:
        generated_import_defects.update(confirmed_candidate_imports)
        result["generated_import_defects"] = sorted(generated_import_defects)
        result["infrastructure_missing_dependencies"] = sorted(
            set(result.get("infrastructure_missing_dependencies", [])) - confirmed_candidate_imports
        )
        result["generated_import_defect_tests"] = sorted({
            failure.get("name") for failure in failures
            if failure.get("name") and any(
                re.search(rf"No module named ['\"]{re.escape(root)}(?:\.[^'\"]*)?['\"]", failure.get("detail", ""), re.I)
                for root in confirmed_candidate_imports
            )
        })
        for failure in failures:
            detail = failure.get("detail", "")
            if failure.get("generated") and any(
                re.search(rf"No module named ['\"]{re.escape(root)}(?:\.[^'\"]*)?['\"]", detail, re.I)
                for root in confirmed_candidate_imports
            ):
                failure["phase"] = "call" if failure.get("outcome") == "failure" else failure.get("phase")
                failure["category"] = "generated_test_import"
    collection_errors = [
        failure for failure in failures
        if failure.get("outcome") == "error" and any(term in failure.get("detail", "").lower() for term in ("collecting", "collection", "importerror", "modulenotfounderror"))
    ]
    environment_markers = ("no module named", "could not find a version", "dependency", "docker daemon", "permission denied", "network is unreachable", "input/output error", "errno 5")
    environment_errors = [
        detail for detail in [result.get("runner_diagnostic", ""), *[f.get("detail", "") for f in failures]]
        if any(marker in detail.lower() for marker in environment_markers)
        and not (
            any(root in detail for root in (confirmed_candidate_imports | generated_import_defects))
            and any(failure.get("generated") and failure.get("detail", "") == detail
                    and failure.get("category") in {"generated_test_import", "dependency"} for failure in failures)
        )
    ]
    # Candidate-only imports are attributable to the generated module even if
    # older runner adapters omit the explicit `generated` flag in JUnit data.
    if generated_import_defects:
        for failure in collection_errors:
            identity = " ".join((failure.get("file", ""), failure.get("classname", ""), failure.get("name", ""), failure.get("detail", ""))).replace("\\", "/").lower()
            if "smarttest_generated" in identity and any(name.lower() in identity for name in generated_import_defects):
                failure["generated"] = True
                failure["category"] = "generated_test_import"
    repairable_generated_failures = sorted({
        failure.get("name") for failure in failures
        if failure.get("generated") and failure.get("name")
        and failure.get("category") == "generated_test_import"
    })
    full_suite_repair = any(
        bool(failure.get("generated")) if "generated" in failure else (
            bool(generated_file_name) and generated_file_name in (failure.get("file", "") + failure.get("detail", ""))
        )
        for failure in collection_errors
    )
    detailed_failures = []
    unimplemented = state.get("unimplemented_functions", [])
    unrepairable_generated_tests = []
    test_tree = ast.parse(state.get("generated_tests", ""))
    generated_names = {
        node.name: node for node in ast.walk(test_tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    }
    # Zero collected items alone is not evidence that the generated module is
    # broken. It can mean pytest never reached collection (for example, an EIO
    # while loading pytest.ini), so only a JUnit error naming the generated
    # module may trigger a full-suite repair.
    for failure in failures:
        detail = failure.get("detail", "")
        test_name = failure.get("name", "unknown")
        source_test = generated_names.get(test_name)
        tested_symbols = []
        if source_test:
            tested_symbols = sorted({
                call.func.attr if isinstance(call.func, ast.Attribute) else call.func.id
                for call in ast.walk(source_test) if isinstance(call, ast.Call)
                and (isinstance(call.func, ast.Attribute) or isinstance(call.func, ast.Name))
            } - {"assert", "raises", "fixture"})[:12]
        source_stub_calls = _calls_unimplemented(source_test, unimplemented, test_tree) if source_test else []
        if source_stub_calls:
            unrepairable_generated_tests.append(test_name)
        exception_match = re.search(r"([A-Za-z_][\w.]*?(?:Error|Exception)):\s*([^\r\n]+)", detail)
        assertion_line = next((line.strip()[2:].strip() for line in detail.splitlines() if line.lstrip().startswith("E assert ")), None)
        value_match = re.search(r"^assert\s+(.+?)\s*==\s*(.+)$", assertion_line or "")
        if failure in collection_errors:
            probable = "collection_or_import"
            recommendation = "Inspect the first import/setup traceback; if it originates in the project, report a source/setup blocker and do not rewrite the project. If generated, repair the import/setup and rerun collection."
        elif detail in environment_errors:
            probable = "environment_or_dependency"
            recommendation = "Resolve the missing dependency or runner configuration; do not treat this as a behavioral assertion failure."
        elif source_stub_calls:
            probable = "source_placeholder"
            recommendation = "The failing test calls an explicit pass/ellipsis/NotImplementedError source placeholder. Preserve the failed pytest result and report the source defect; do not weaken the assertion or modify project code."
        elif "assertionerror" in detail.lower():
            probable = "assertion_or_behavior_mismatch"
            recommendation = "Compare the asserted expected value with the source contract and observed value; correct the test oracle only when contradicted by evidence."
        else:
            probable = "test_data_or_source_behavior"
            recommendation = "Inspect fixture/setup frames and the source behavior before deciding whether the test data or application behavior is wrong."
        detailed_failures.append({
            "test_name": test_name,
            "function_tested": tested_symbols,
            "error_type": exception_match.group(1) if exception_match else failure.get("outcome", "error"),
            "traceback": detail[-3500:],
            "assertion": assertion_line or next((line.strip() for line in detail.splitlines() if "assert" in line.lower()), None),
            "expected": value_match.group(2).strip() if value_match else None,
            "actual": value_match.group(1).strip() if value_match else None,
            "probable_cause": probable,
            "recommendation": recommendation,
            "candidate_function_calls": tested_symbols,
            "source_placeholder_calls": source_stub_calls,
            "suite": failure.get("classname", ""),
            "outcome": failure.get("outcome"),
        })
    result.update({
        "execution_status": (
            "timeout" if result.get("timed_out") else
            "runner_error" if result.get("execution_status") == "runner_error" else
            "environment_error" if result.get("runner_failure_category") == "environment_configuration" else
            "runner_error" if result.get("runner_failure_category") == "docker_bind_mount_io" else
            "collection_error" if collection_errors else
            "environment_error" if environment_errors else
            "collection_error" if int(result.get("collected", 0)) == 0 and int(result.get("project_test_files_detected", 0) or 0) > 0 else
            "no_tests_collected" if int(result.get("collected", 0)) == 0 else
            "passed" if result.get("exit_code") == 0 and result.get("failed", 0) == 0 and result.get("errors", 0) == 0 else
            "completed_with_failures"
        ),
        "collected_tests": int(result.get("collected", 0)),
        "passed_tests": int(result.get("passed", 0)),
        "failed_tests": int(result.get("failed", 0)),
        "skipped_tests": int(result.get("skipped", 0)),
        "collection_errors": collection_errors,
        "environment_errors": environment_errors,
        "full_suite_repair": full_suite_repair,
        "repairable_generated_collection": bool(full_suite_repair and collection_errors and not environment_errors),
        "repairable_generated_failures": repairable_generated_failures,
        "unimplemented_functions": unimplemented,
        "unrepairable_generated_tests": sorted(set(unrepairable_generated_tests)),
        "detailed_failure_reports": detailed_failures,
        "repair_recommendations": [failure["recommendation"] for failure in detailed_failures],
        "execution_logs": str(Path(state["run_dir"]) / f"iteration-{state.get('iteration', 0)}" / "logs" / "pytest-docker.txt"),
    })
    coverage = result.get("coverage") or {}
    result = validate_execution_result(result)
    mutation_results = state.get("mutation_results", {"status": "not_run"})
    if state.get("mutation_testing") and result.get("execution_status") in {"environment_error", "timeout", "runner_error", "collection_error", "no_tests_collected"}:
        mutation_results = {"status": "unavailable", "reason": "candidate execution/collection did not produce reliable pytest evidence", "mutants": []}
    elif state.get("mutation_testing") and result.get("exit_code") != 0:
        mutation_results = {"status": "skipped", "reason": "candidate suite must pass before mutation testing", "mutants": []}
    elif state.get("mutation_testing"):
        try:
            from experiments.generic_mutation import run_mutation_testing

            mutation_results = run_mutation_testing(
                state.get("benchmark_regression_project_path") or state["project_path"],
                state.get("generated_tests", ""),
                Path(state["run_dir"]) / f"iteration-{state.get('iteration', 0)}" / "mutation",
                image=state.get("docker_image", "smarttest-runner:latest"),
                timeout_seconds=int(state.get("timeout_seconds", 120)),
                max_mutants=int(state.get("max_mutants", 20)),
                baseline_clean=int((state.get("baseline_results") or {}).get("exit_code", 1)) == 0,
                compare_baseline=bool(state.get("mutation_compare_baseline", False)),
            )
        except Exception as mutation_error:  # Mutation is diagnostic; preserve ordinary test execution.
            mutation_results = {"status": "error", "reason": f"{type(mutation_error).__name__}: {mutation_error}", "mutants": []}
    updated_uncovered = _uncovered_from_coverage(coverage) if coverage.get("totals") else state.get("uncovered_details", [])
    trace = AgentTrace(
        agent="validation", role="Run the candidate and report reproducible execution and coverage evidence",
        iteration=int(state.get("iteration", 0)),
        status="completed" if result.get("execution_status") == "passed" else "partial" if result.get("collected_tests", 0) else "failed",
        inputs={"candidate_tests": len(generated_names), "docker_image": state.get("docker_image"), "timeout_seconds": state.get("timeout_seconds", 120)},
        tools_used=["Docker isolated runner", "pytest", "JUnit XML", "coverage.py line/branch report"],
        actions=["Collected and executed existing plus generated tests", "Classified collection/environment/test failures", "Measured coverage and compared with the previous iteration"],
        output_summary={"execution_status": result["execution_status"], "collected": result.get("collected_tests", 0),
                        "passed": result.get("passed_tests", 0), "failed": result.get("failed_tests", 0),
                        "execution_duration_seconds": result.get("duration_seconds"),
                        "mutation_duration_seconds": mutation_results.get("duration_seconds"),
                        "collection_errors": len(collection_errors), "line_coverage": _line_coverage(coverage.get("totals") or {}),
                        "combined_coverage": (coverage.get("totals") or {}).get("percent_covered"),
                        "branch_coverage": (coverage.get("totals") or {}).get("percent_branches_covered")},
        messages=[{"to": "critic", "type": "execution_diagnostics", "failure_count": len(detailed_failures), "status": result["execution_status"]}],
    )
    return {
        "execution_result": result,
        "mutation_results": mutation_results,
        "benchmark_regression_evidence": regression_evidence or state.get("benchmark_regression_evidence"),
        "regression_detection_missing": bool(fixed_project and not (regression_evidence or {}).get("detection_success")),
        "execution_results": result,
        "detailed_failures": detailed_failures,
        "coverage_after": _line_coverage(coverage.get("totals", {})),
        "combined_coverage_after": coverage.get("totals", {}).get("percent_covered"),
        "branch_coverage_after": coverage.get("totals", {}).get("percent_branches_covered"),
        "coverage_available": bool(state.get("coverage_available", False)),
        "coverage_after_available": bool(coverage.get("totals")) and int(result.get("collected_tests", 0)) > 0,
        "uncovered_details": updated_uncovered,
        "coverage_metrics": {"baseline_lines": state.get("coverage_before"), "current_lines": _line_coverage(coverage.get("totals") or {}), "baseline_branches": state.get("branch_coverage_before"), "current_branches": coverage.get("totals", {}).get("percent_branches_covered"), "baseline_combined": state.get("combined_coverage_before"), "current_combined": coverage.get("totals", {}).get("percent_covered"), "uncovered_details": updated_uncovered},
        "coverage_after_report": {"totals": coverage.get("totals", {}), "files": coverage.get("files", {})},
        "agent_trace": trace.model_dump() if hasattr(trace, "model_dump") else trace.dict(),
        "agent_traces": [*state.get("agent_traces", []), trace.model_dump() if hasattr(trace, "model_dump") else trace.dict()],
        "stage": "executed",
    }


def _candidate_rank(candidate: dict[str, Any]) -> tuple[float, ...]:
    execution = candidate.get("execution", {})
    critic = candidate.get("critic", {})
    generated_total = int(execution.get("generated_passed", 0)) + int(execution.get("generated_failed", 0))
    pass_rate = int(execution.get("generated_passed", 0)) / max(1, generated_total)
    all_pass = execution.get("exit_code") == 0 and int(execution.get("generated_failed", 0)) == 0
    return (
        float(all_pass),
        pass_rate,
        float(candidate.get("coverage_after") or 0),
        float(candidate.get("branch_coverage_after") or 0),
        float(critic.get("score") or 0),
    )


def _candidate_fingerprint(code: str) -> str:
    """Ignore formatting when detecting repeated generated test suites."""
    try:
        normalized = ast.dump(ast.parse(code), include_attributes=False)
    except SyntaxError:
        normalized = code.strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _assertion_quality_metrics(tests: list[ast.FunctionDef | ast.AsyncFunctionDef]) -> dict[str, int | float]:
    """Expose simple assertion strength separately from execution and coverage."""
    assertions = [node for test in tests for node in ast.walk(test) if isinstance(node, ast.Assert)]
    weak = 0
    for node in assertions:
        expression = node.test
        if isinstance(expression, ast.Constant) and expression.value is True or isinstance(expression, ast.Compare) and all(isinstance(part, ast.Constant)
                                                        for part in [expression.left, *expression.comparators]):
            weak += 1
    strong = max(0, len(assertions) - weak)
    return {
        "assertion_count": len(assertions),
        "weak_assertion_count": weak,
        "strong_assertion_count": strong,
        "assertion_strength_score": round(min(100, 100 * strong / max(1, len(tests))), 2),
    }


def critic_node(state: dict[str, Any]) -> dict[str, Any]:
    code = state.get("generated_tests", "")
    tree = ast.parse(code)
    tests = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_")]
    classified_test_types = extract_test_types(code)
    test_type_error = None
    if state.get("require_test_type_markers"):
        try:
            classified_test_types = validate_generated_test_types(code)
        except ValueError as error:
            test_type_error = str(error)
    assertions = sum(1 for test in tests for n in ast.walk(test) if isinstance(n, ast.Assert) or isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in {"raises", "approx", "warns"})
    execution = state.get("execution_result", {})
    unrepairable_generated = set(execution.get("unrepairable_generated_tests", []))
    _, known_baseline_reproductions = build_problem_ledger(
        execution=execution, baseline=state.get("baseline_results") or {},
        previous=state.get("problem_ledger", []), iteration=int(state.get("iteration", 0)),
    )
    passed, failed = int(execution.get("passed", 0)), int(execution.get("failed", 0)) + int(execution.get("errors", 0))
    executed_ratio = passed / max(1, passed + failed)
    generated_passed = int(execution.get("generated_passed", 0))
    generated_failed = int(execution.get("generated_failed", 0))
    execution_status = execution.get("execution_status")
    candidate_evaluated = bool(tests) and execution_status not in {
        "generation_error", "collection_error", "environment_error", "timeout", "runner_error", "no_tests_collected",
    } and (generated_passed + generated_failed > 0 or execution_status in {"passed", "completed_with_failures"})
    execution_blocked = execution_status in {"environment_error", "timeout", "runner_error", "no_tests_collected"} or (
        execution_status == "collection_error" and not execution.get("repairable_generated_collection")
    )
    objective_failures = execution.get("exit_code") != 0 or failed > 0 or generated_failed > 0
    if generated_passed + generated_failed:
        executed_ratio = generated_passed / (generated_passed + generated_failed)
    assertion_ratio = min(1, assertions / max(1, len(tests)))
    meaningful = sum(1 for test in tests if any(isinstance(n, ast.Assert) for n in ast.walk(test))) / max(1, len(tests))
    raw_heuristic_score = round(100 * (0.45 * executed_ratio + 0.35 * assertion_ratio + 0.20 * meaningful), 2) if candidate_evaluated else None
    heuristic_score = (min(raw_heuristic_score, 49.0) if objective_failures else raw_heuristic_score) if raw_heuristic_score is not None else None
    feedback = []
    if test_type_error:
        feedback.append(test_type_error)
    if execution_blocked:
        blocker_text = str(execution.get("runner_diagnostic") or execution.get("failure_details") or "Pytest n'a pas produit de collecte valide.")[:1800]
        feedback.append(
            f"Évaluation comportementale bloquée par l'environnement ou la collecte ({execution_status}); "
            f"{int(execution.get('collected_tests', execution.get('collected', 0)) or 0)} test(s) collecté(s). "
            "Aucun score technique/global ni comparaison de couverture n'est calculable sur cette exécution. "
            "Rétablir la configuration puis rejouer le même candidat, sans réparation agentique.\n" + blocker_text
        )
    elif objective_failures:
        if execution.get("execution_status") == "generation_error":
            feedback.append("Generated output failed validation before pytest; no candidate tests were executed or scored.")
        else:
            existing_failures = max(0, failed - generated_failed)
            feedback.append(
                f"Test execution reported {failed} failures/errors ({generated_failed} generated, "
                f"{existing_failures} existing or setup); inspect the classified evidence below."
            )
        for generation_error in execution.get("generation_errors", []):
            feedback.append(f"Generated suite validation failed before pytest: {generation_error}. Correct the generated module without changing source code or dropping existing tests.")
        for finding in execution.get("test_failures", [])[:12]:
            identity = "::".join(part for part in (finding.get("classname", ""), finding.get("name", "unknown")) if part)
            feedback.append(
                f"pytest {finding.get('outcome', 'failure')} [{finding.get('phase', 'phase_unknown')} / {finding.get('category', 'cause_unclassified')}]: {identity}\n{finding.get('detail', '')[:1200]}"
            )
        if execution.get("runner_diagnostic"):
            feedback.append("Docker/pytest runner diagnostic:\n" + execution["runner_diagnostic"][-3000:])
        for report in execution.get("detailed_failure_reports", [])[:12]:
            feedback.append(
                f"Failure diagnosis for {report.get('test_name')}: category={report.get('probable_cause')}; "
                f"error={report.get('error_type')}; recommendation={report.get('recommendation')}\n"
                f"{report.get('traceback', '')[:1000]}"
            )
        details = execution.get("failure_details", "")
        if details:
            feedback.append("Concise pytest failure summary:\n" + summarize_failure_details(details))
            feedback.append(_failure_repair_context(code, details, execution.get("generated_failed_tests", [])))
        failed_names = sorted(set(execution.get("generated_failed_tests", [])))
        if failed_names:
            feedback.append("Replace only these failed generated tests: " + ", ".join(failed_names))
        passed_names = execution.get("generated_passed_tests", [])
        if passed_names:
            feedback.append("Keep these passing generated tests unchanged: " + ", ".join(passed_names))
    infrastructure_dependencies = execution.get("infrastructure_missing_dependencies", execution.get("missing_dependencies", []))
    if infrastructure_dependencies:
        feedback.append("Container dependency errors (declared project imports missing from the prepared image; do not install at runtime): " + ", ".join(infrastructure_dependencies))
    if not assertions: feedback.append("Add meaningful assertions or exception checks; tests currently do not verify outcomes.")
    if len(tests) == 0: feedback.append("No test functions were found.")
    semantic_score = None
    semantic_issues: list[str] = []
    critic_repair_targets: list[str] = []
    semantic_unsupported: list[dict[str, Any]] = []
    semantic_dimensions: dict[str, float] = {}
    semantic_dimension_justifications: dict[str, str] = {}
    semantic_method = "unavailable"
    parsed_critic: dict[str, Any] = {}
    validated_analyst_feedback: list[str] = []
    critic_schema_error = None
    critic_retry_error = None
    provider_suspension = None
    critic_llm_attempted = False
    critic_llm_call_count = 0
    generator_findings: list[dict[str, Any]] = []
    persisted_calls = int(state.get("llm_calls", 0))
    critic_started = time.perf_counter()
    coverage = execution.get("coverage") or {}
    coverage_totals = coverage.get("totals") or {}
    coverage_files = coverage.get("files") or {}
    execution_evidence = {
        key: execution.get(key) for key in (
            "execution_status", "exit_code", "timed_out", "collected_tests", "passed_tests", "failed_tests",
            "skipped_tests", "generated_passed", "generated_failed", "generated_passed_tests",
            "generated_failed_tests", "runner_diagnostic", "generation_errors",
        ) if key in execution
    }
    execution_evidence["failure_details"] = str(execution.get("failure_details", ""))[:700]
    execution_evidence["test_failures"] = (execution.get("test_failures") or [])[:4]
    execution_evidence["test_cases"] = [
        {key: case.get(key) for key in ("name", "status", "phase", "failure_category", "message", "generated") if key in case}
        for case in (execution.get("test_cases") or [])[:12] if isinstance(case, dict)
    ]
    execution_evidence["coverage"] = {
        "totals": {key: coverage_totals.get(key) for key in ("percent_statements_covered", "percent_branches_covered", "percent_covered", "num_statements", "missing_lines", "num_branches", "missing_branches") if key in coverage_totals},
        "files": {name: {key: value.get(key) for key in ("missing_lines", "missing_branches", "executed_branches") if key in value}
                  for name, value in list(coverage_files.items())[:8]},
    }
    execution_evidence["baseline_failures"] = (state.get("baseline_results") or {}).get("test_failures", [])[:8]
    execution_evidence["generated_tests_reproducing_baseline_failures"] = known_baseline_reproductions
    mutation = state.get("mutation_results") or {"status": "not_run"}
    execution_evidence["mutation_results"] = {
        "status": mutation.get("status"), "killed": mutation.get("killed"),
        "survived": mutation.get("survived"), "mutants_executed": mutation.get("mutants_executed"),
        "incremental_mutation_score": mutation.get("incremental_mutation_score"),
        "survivors": [{key: item.get(key) for key in ("id", "file", "mutation", "incremental_status", "failure_details") if key in item}
                      for item in (mutation.get("mutants") or []) if item.get("status") == "survived"][:5],
    }
    critic_profile = agent_profile("critic", state)
    critic_repair_attempt = int(state.get("repair_attempt", 0))
    critic_artifact_suffix = f"_repair-{critic_repair_attempt}" if critic_repair_attempt else ""
    critic_prompt = build_generic_critic_prompt(
        source=state.get("source_context", ""), task_context=(state.get("task_context", "") + "\nEXISTING PROJECT TESTS AND FIXTURE DEFINITIONS (use these to assess independence and already-covered scenarios):\n" + str(state.get("existing_tests_context", ""))[:3500]),
        tests=code, execution=execution_evidence, analysis_plan=state.get("analysis_plan", {}),
        iteration=int(state.get("iteration", 0)), history=state.get("iteration_history", []),
        project_intelligence=state.get("project_intelligence_context", ""),
        require_test_markers=bool(state.get("require_test_type_markers", False)),
        context_limits={key: min(int(critic_profile[f"{key}_chars"]), cap) for key, cap in {
            "source": 1_400, "task": 900, "tests": 1_800, "execution": 1_400,
            "intelligence": 650, "history": 350,
        }.items()},
    )
    critic_prompt, critic_prompt_meta = configure_prompt(
        critic_prompt, "critic", critic_profile | {"max_prompt_chars": min(int(critic_profile["max_prompt_chars"]), 9_000)}
    )
    mutation_result = state.get("mutation_results") or {}
    mutation_repair_targets = [
        f"{item.get('file')} mutation {item.get('mutation')}"
        for item in mutation_result.get("mutants", [])
        if item.get("incremental_status") == "survived"
    ]
    for item in mutation_repair_targets[:8]:
        feedback.append(
            "Mutation-testing gap: the reference suite and this candidate both pass a mutated source version ("
            + item + "). Add a test with an assertion that distinguishes the mutant; retain all current passing tests."
        )
    regression_evidence = state.get("benchmark_regression_evidence") or execution.get("regression_evidence")
    confirmed_regression_tests = set((regression_evidence or {}).get("detected_regression_tests", []))
    regression_critic_conflicts: list[dict[str, Any]] = []
    if regression_evidence and candidate_evaluated:
        critic_prompt += (
            "\n\nSWE-BENCH REGRESSION ORACLE (evaluator evidence; the gold patch is withheld):\n"
            + json.dumps(regression_evidence, ensure_ascii=False)[:4500]
            + "\nA generated test that fails by assertion on the buggy revision and passes on the fixed revision is a correct regression test, not a test defect. "
              "A test that fails on both revisions is not confirmed as a regression test."
        )
    run_dir = state.get("run_dir")
    if run_dir:
        prompt_dir = Path(run_dir) / "prompts"
        prompt_dir.mkdir(parents=True, exist_ok=True)
        (prompt_dir / f"critic_iteration-{state.get('iteration', 0)}{critic_artifact_suffix}.txt").write_text(critic_prompt, encoding="utf-8")
    try:
        max_calls = int(state.get("max_llm_calls", max(8, int(state.get("max_iterations", 2)) * 8)))
        if execution.get("execution_status") == "generation_error" or not tests:
            raise RuntimeError("Semantic critique skipped because no valid generated test candidate was executed; deterministic validation diagnostics are retained.")
        if ("generated_passed_tests" in execution and not execution.get("generated_passed_tests")
                and generated_failed > 0):
            raise RuntimeError("Semantic critique skipped because every generated test failed; exact pytest evidence already supplies the repair targets.")
        if execution.get("execution_status") in {"collection_error", "environment_error", "timeout", "runner_error", "no_tests_collected"}:
            raise RuntimeError("Semantic critique skipped because pytest collection or the execution environment did not produce a valid behavioral run; deterministic diagnostics route recovery.")
        if int(state.get("llm_calls", 0)) >= max_calls:
            raise RuntimeError(f"LLM call budget exhausted ({max_calls}) before critique.")
        critic_llm_attempted = True
        persisted_calls = _record_llm_call(state.get("run_dir", "."), "critic", int(state.get("iteration", 0)), prompt_chars=len(critic_prompt), max_output_tokens=int(critic_profile["max_output_tokens"]))
        critic_llm_call_count += 1
        raw = _timed_llm_call(ask_llm_json,
            critic_prompt,
            run_dir=state.get("run_dir", "."), call_number=persisted_calls,
            timeout_seconds=_bounded_llm_timeout(state, max(10, int(critic_profile["timeout_seconds"]))),
            wall_timeout_seconds=_bounded_llm_timeout(state, max(10, int(critic_profile["timeout_seconds"]))),
            max_output_tokens=int(critic_profile["max_output_tokens"]), model_name=critic_profile["model"],
            num_ctx=critic_profile["num_ctx"], num_thread=critic_profile["num_thread"], keep_alive=critic_profile["keep_alive"],
            provider=critic_profile["provider"], base_url=critic_profile["base_url"], api_key_env=critic_profile["api_key_env"], api_key_ref=critic_profile.get("api_key_ref"), temperature=critic_profile["temperature"], top_p=critic_profile.get("top_p"),
            provider_status_callback=_provider_status_callback(state, "critic"),
            reasoning_effort=critic_profile.get("reasoning_effort"),
            json_schema=critic_response_json_schema(),
        )
        if run_dir:
            (Path(run_dir) / f"critic_response_iteration-{state.get('iteration', 0)}{critic_artifact_suffix}.txt").write_text(raw, encoding="utf-8")
        try:
            parsed_critic = validate_critic_response(raw, code, execution_evidence,
                source_context=state.get("source_context", ""), contract_context=state.get("task_context", ""))
        except (ValueError, json.JSONDecodeError) as first_validation_error:
            critic_retry_error = f"{type(first_validation_error).__name__}: {first_validation_error}"
            if persisted_calls < max_calls and os.getenv("SMARTTEST_CRITIC_JSON_REPAIR", "0").lower() in {"1", "true", "yes"}:
                repair_schema = (
                    '{"dimensions":{"contract":0,"assertions":0,"edge_cases":0,"independence":0},'
                    '"dimension_justifications":{"contract":"...","assertions":"...","edge_cases":"...","independence":"..."},'
                    '"issues":[{"test_name":"exact test name or test suite","severity":"critical|major|minor",'
                    '"category":"test_defect|source_defect|environment_defect|contract_uncertainty",'
                    '"evidence":"exact text from supplied code or execution evidence","reason":"short factual reason",'
                    '"suggestion":"short fix"}],"summary":"short summary","feedback_for_generator":[],'
                    '"feedback_for_analyst":[],"next_iteration_strategy":"one directive"}'
                )
                repair_prompt = (
                    "Correct your previous critic response, which failed validation: " + critic_retry_error + "\n"
                    "Return exactly one JSON object matching this required schema; include every key and use only the "
                    "four dimension names shown. Include a short evidence-grounded `dimension_justifications` entry for each. Each dimension is an integer from 0 to 25; do not return an aggregate score because Python computes the sum. "
                    "Use at most one concise, evidence-grounded issue; use an empty issues list when no defect is proved. "
                    "For every dimension below 10, cite the exact missing behavior or concrete defect in issues; otherwise score the demonstrated quality fairly. "
                    "Never tell the generator to duplicate or include a pre-existing/reference test. Keep all text short. Do not include markdown or prose.\n"
                    "REQUIRED JSON SHAPE:\n" + repair_schema + "\n\n"
                    "Distinguish failures in generated tests from pre-existing project test/source/environment failures. "
                    "Existing and reference tests are context only; never score their absence from GENERATED TESTS as a defect. "
                    "Never direct the generator to change existing tests or production code.\n"
                    "Compact evidence (only these facts may ground a finding):\n"
                    "SOURCE CONTRACT:\n" + str(state.get("source_context", ""))[:1400] + "\n"
                    "TASK:\n" + str(state.get("task_context", ""))[:650] + "\n"
                    "REFERENCE TEST CONTEXT (never score missing copies):\n" + str(state.get("existing_tests_context", ""))[:450] + "\n"
                    "PLAN:\n" + json.dumps(state.get("analysis_plan", {}), ensure_ascii=False)[:700] + "\n"
                    "GENERATED TESTS:\n" + code[:1600] + "\n"
                    "PYTEST / COVERAGE / MUTATION EVIDENCE:\n"
                    + json.dumps(execution_evidence, ensure_ascii=False)[:1300]
                )
                critic_repair_profile = agent_profile("critic_json_repair", state)
                repair_prompt, _ = configure_prompt(repair_prompt, "critic_json_repair", critic_repair_profile)
                if run_dir:
                    (Path(run_dir) / f"prompts/critic_repair_iteration-{state.get('iteration', 0)}{critic_artifact_suffix}.txt").write_text(repair_prompt, encoding="utf-8")
                persisted_calls = _record_llm_call(state.get("run_dir", "."), "critic_json_repair", int(state.get("iteration", 0)), prompt_chars=len(repair_prompt), max_output_tokens=int(critic_repair_profile["max_output_tokens"]))
                critic_llm_call_count += 1
                raw = _timed_llm_call(ask_llm_json,
                    repair_prompt,
                    run_dir=state.get("run_dir", "."), call_number=persisted_calls,
                    timeout_seconds=_bounded_repair_timeout(state, int(critic_repair_profile["timeout_seconds"])),
                    wall_timeout_seconds=_bounded_repair_timeout(state, int(critic_repair_profile["timeout_seconds"])),
                    max_output_tokens=int(critic_repair_profile["max_output_tokens"]), model_name=critic_repair_profile["model"],
                    num_ctx=critic_repair_profile["num_ctx"], num_thread=critic_repair_profile["num_thread"], keep_alive=critic_repair_profile["keep_alive"],
                    provider=critic_repair_profile["provider"], base_url=critic_repair_profile["base_url"], api_key_env=critic_repair_profile["api_key_env"], api_key_ref=critic_repair_profile.get("api_key_ref"), temperature=critic_repair_profile["temperature"], top_p=critic_repair_profile.get("top_p"),
                    provider_status_callback=_provider_status_callback(state, "critic"),
                    reasoning_effort=critic_repair_profile.get("reasoning_effort"),
                    json_schema=critic_response_json_schema(),
                )
                if run_dir:
                    (Path(run_dir) / f"critic_response_iteration-{state.get('iteration', 0)}{critic_artifact_suffix}_repair.json").write_text(raw, encoding="utf-8")
                parsed_critic = validate_critic_response(raw, code, execution_evidence,
                    source_context=state.get("source_context", ""), contract_context=state.get("task_context", ""))
            else:
                raise first_validation_error
        measured_independence = deterministic_independence_score(code, state.get("existing_tests_context", ""))
        if measured_independence is not None:
            original_independence = parsed_critic["dimensions"]["independence"]
            parsed_critic["dimensions"]["independence"] = measured_independence
            parsed_critic["score"] = round(sum(parsed_critic["dimensions"].values()), 2)
            parsed_critic.setdefault("dimension_justifications", {})["independence"] = (
                "Python AST checks found no cross-test calls, mutable module globals, or non-function-scoped shared fixtures."
                if measured_independence == 25 else
                "Python AST/fixture-scope checks found a concrete shared-state or dependency risk."
            )
            parsed_critic["independence_validation"] = {
                "reported": original_independence,
                "deterministic": measured_independence,
                "adjusted_semantic_score": parsed_critic["score"],
                "method": "AST cross-test dependency/global-state scan and pytest fixture-scope inspection",
            }
        semantic_score = parsed_critic["score"]
        regression_critic_conflicts = [
            issue for issue in [*parsed_critic.get("issues", []), *parsed_critic.get("refuted_issues", []), *parsed_critic.get("unsupported_issues", [])]
            if issue.get("test_name") in confirmed_regression_tests
            and issue.get("category", "test_defect") == "test_defect"
        ]
        if regression_critic_conflicts:
            feedback.append(
                "The regression oracle confirms that one or more tests fail on the buggy revision and pass on the fixed revision; contradictory Critic test-defect labels were not routed as repairs."
            )
        for issue in parsed_critic.get("issues", []):
            if issue.get("test_name") in known_baseline_reproductions:
                issue["reason"] += " An exception signature also appears in the baseline; this alone does not prove a project source defect. Compare the traceback frames and contract evidence."
        if not parsed_critic.get("score_consistent", True):
            feedback.append(
                f"Critic score was inconsistent with its rubric ({parsed_critic.get('reported_score')} reported; "
                f"dimensions total {parsed_critic['score']}). The dimension total was used."
            )
        semantic_unsupported = parsed_critic["unsupported_issues"]
        if parsed_critic.get("refuted_issues"):
            feedback.append(
                f"Deterministic critic validation rejected {len(parsed_critic['refuted_issues'])} recommendation(s) because they conflict with the test oracle/source evidence; no repair was routed."
            )
        critic_repair_targets = sorted({
            issue["test_name"] for issue in parsed_critic["issues"]
            if issue.get("test_name") in {test.name for test in tests}
            and issue.get("category", "test_defect") == "test_defect"
            and issue.get("severity") in {"critical", "major"}
            and issue.get("test_name") not in confirmed_regression_tests
        })
        semantic_dimensions = parsed_critic["dimensions"]
        semantic_dimension_justifications = parsed_critic.get("dimension_justifications", {})
        semantic_issues = [
            f"{issue['severity']} issue in {issue['test_name']} ({issue.get('category', 'review')}): {issue['reason']} Fix: {issue['suggestion']} Evidence: {issue['evidence']}"
            for issue in parsed_critic["issues"][:8]
        ]
        semantic_method = "LLM review of test code and execution evidence plus deterministic pytest/AST findings"
        generated_test_names = {test.name for test in tests}
        generator_findings = [
            issue for issue in parsed_critic.get("issues", [])
            if issue.get("test_name") in generated_test_names and issue.get("category") == "test_defect"
            and issue.get("test_name") not in unrepairable_generated
            and issue.get("test_name") not in confirmed_regression_tests
        ]
        # Structured, grounded issues drive routing; free-form instructions
        # are retained for audit but never become an unscoped repair command.
        if not generator_findings and execution.get("generation_errors"):
            feedback.append("Return a valid, non-duplicate pytest module based on the analyst plan; do not copy or repair existing project tests.")
        # Free-form analyst directives are not evidence. Route only a validated,
        # high-severity contract uncertainty that cites an exact source/test fact;
        # unsupported/refuted LLM claims stay in the raw critic artifacts only.
        analyst_contract_issues = [
            issue for issue in parsed_critic.get("issues", [])
            if issue.get("category") == "contract_uncertainty"
            and issue.get("severity") in {"critical", "major"}
            and issue.get("evidence")
        ]
        validated_analyst_feedback = [
            f"Review unresolved contract in {issue['test_name']}: {issue['reason']} Evidence: {issue['evidence']}"
            for issue in analyst_contract_issues[:3]
        ]
        if parsed_critic.get("feedback_for_analyst") and not validated_analyst_feedback:
            feedback.append("Ignored free-form Analyst follow-up because no validated high-severity contract issue supported it.")
    except Exception as error:  # noqa: BLE001 - deterministic evidence still reaches the generator.
        critic_schema_error = f"{type(error).__name__}: {error}"
        if getattr(error, "category", None) == "provider_quota_exhausted" and getattr(error, "quota_kind", None) == "TPD":
            provider_suspension = {
                "kind": "TPD",
                "retry_after_seconds": getattr(error, "retry_after", None),
                "reason": str(error)[:1200],
                "phase": "critic",
            }
        semantic_method = (
            f"Deterministic pytest/AST critique; semantic LLM skipped: {error}"
            if not critic_llm_attempted else
            f"LLM Critic unavailable or schema-invalid: {type(error).__name__}; objective diagnostics retained"
        )
    critic_duration = round(time.perf_counter() - critic_started, 3)
    score = (round(0.25 * semantic_score + 0.75 * heuristic_score, 2)
             if semantic_score is not None and heuristic_score is not None else heuristic_score)
    assertion_metrics = _assertion_quality_metrics(tests)
    generated_execution_rate = round(100 * generated_passed / max(1, generated_passed + generated_failed), 2) if generated_passed + generated_failed else None
    feedback.extend(semantic_issues)
    threshold = float(state.get("min_quality_score", 70))
    if score is not None and score < threshold:
        feedback.append(f"Combined quality score {score:.1f} is below the required {threshold:.1f}.")
    semantic_threshold = float(state.get("min_semantic_score", state.get("min_quality_score", 70.0)))
    if semantic_score is not None and semantic_score < semantic_threshold:
        feedback.append(
            f"Semantic Critic score {semantic_score:.1f} is below the minimum {semantic_threshold:.1f}; "
            "a high execution/heuristic score cannot override this quality gate."
        )
    before = state.get("coverage_before")
    after = state.get("coverage_after") if candidate_evaluated else None
    branch_before = state.get("branch_coverage_before")
    branch_after = state.get("branch_coverage_after") if candidate_evaluated else None
    coverage_not_regressed = candidate_evaluated and (
        (before is None or after is None or float(after) >= float(before))
        and (branch_before is None or branch_after is None or float(branch_after) >= float(branch_before))
    )
    if regression_evidence and candidate_evaluated:
        # Base and fixed commits may have different executable lines, so a
        # percentage delta across those source revisions is descriptive only.
        coverage_not_regressed = True
    if candidate_evaluated and not coverage_not_regressed:
        feedback.append(f"Line/branch coverage regressed (lines {before}% → {after}%, branches {branch_before}% → {branch_after}%); add tests to retain baseline coverage.")
    coverage_saturated = bool(state.get("coverage_saturated"))
    regression_target_met = bool(regression_evidence and regression_evidence.get("detection_success"))
    coverage_available = bool(state.get("coverage_available"))
    line_improved = before is not None and after is not None and float(after) > float(before) + 0.001
    branch_improved = branch_before is not None and branch_after is not None and float(branch_after) > float(branch_before) + 0.001
    coverage_improved = (line_improved or branch_improved) if candidate_evaluated else None
    tests_pass = execution.get("exit_code") == 0 and generated_failed == 0
    coverage_goal_met = candidate_evaluated and (coverage_saturated or not coverage_available or (tests_pass and coverage_improved))
    if not candidate_evaluated:
        coverage_status = "unavailable"
    elif coverage_saturated:
        coverage_status = "already_complete"
    elif not coverage_available:
        coverage_status = "unavailable"
    elif coverage_improved and tests_pass:
        coverage_status = "improved"
    elif coverage_improved:
        coverage_status = "gain_unvalidated"
    else:
        coverage_status = "no_improvement"
        if not regression_target_met and not coverage_saturated:
            feedback.append(
                f"Coverage did not increase from {before}% lines / {branch_before}% branches. "
                "Target the remaining uncovered lines and branches in the next iteration."
            )
    # Minor opportunities are feedback, not defects that reject a passing suite.
    critic_blockers = [
        f"{issue.get('test_name')}: {issue.get('reason')}"
        for issue in parsed_critic.get("issues", [])
        if issue.get("severity") in {"critical", "major"}
        and issue.get("category") in {"test_defect", "source_defect", "environment_defect"}
        and not (issue.get("test_name") in confirmed_regression_tests and issue.get("category") == "test_defect")
    ]
    if test_type_error:
        critic_blockers.append(test_type_error)
    if critic_blockers:
        feedback.append("The critic found grounded issues in named tests; repair those tests before acceptance.")
    passed_generated_names = set(execution.get("generated_passed_tests", []))
    unresolved_critical_claims = [
        issue for issue in [*parsed_critic.get("refuted_issues", []), *parsed_critic.get("unsupported_issues", [])]
        if issue.get("severity") in {"critical", "major"}
        and issue.get("test_name") in passed_generated_names
        and issue.get("test_name") not in confirmed_regression_tests
    ]
    critic_score_conflict = bool(
        semantic_score is not None
        and semantic_score < semantic_threshold
        and execution.get("exit_code") == 0
        and generated_failed == 0
        and unresolved_critical_claims
    )
    unsupported_low_score = bool(
        semantic_score is not None
        and semantic_score < semantic_threshold
        and execution.get("exit_code") == 0
        and generated_failed == 0
        and not parsed_critic.get("issues")
    )
    if unsupported_low_score:
        critic_score_conflict = True
        unresolved_critical_claims.append({
            "test_name": "semantic score",
            "severity": "major",
            "category": "contract_uncertainty",
            "evidence": "Passing generated tests have no grounded Critic issue explaining the below-threshold semantic score.",
            "reason": "The score is not auditable from a concrete finding.",
            "suggestion": "Request a grounded human review or a new evidence-backed assessment.",
        })
    unresolved_uncertainties = [
        issue for issue in parsed_critic.get("uncertain_issues", [])
        if issue.get("test_name") not in confirmed_regression_tests
    ]
    score_contract_invalid = (not parsed_critic.get("score_consistent", True)
                              or not parsed_critic.get("score_rationale_consistent", True))
    if score_contract_invalid:
        if not parsed_critic.get("score_consistent", True):
            feedback.append("Critic score contradicts the sum of its rubric dimensions; the dimension total is retained for audit but cannot support automatic acceptance.")
        if not parsed_critic.get("score_rationale_consistent", True):
            feedback.append("Critic dimension justifications contradict their rubric values; the scores are retained for audit but cannot support automatic acceptance.")
    regression_score_uncertain = bool(
        regression_evidence and regression_evidence.get("detection_success")
        and semantic_score is not None and semantic_score < semantic_threshold
    )
    critic_uncertain = bool(unresolved_uncertainties or critic_score_conflict or regression_score_uncertain or score_contract_invalid)
    if critic_score_conflict:
        feedback.append(
            "Critic score conflicts with verified tests: one or more critical/major claims about passing tests were refuted, or the below-threshold score has no grounded issue explaining it. "
            "The candidate is not accepted or rejected automatically; human review is required."
        )
    if unresolved_uncertainties:
        reasons = [str(item.get("validation") or item.get("reason") or "contract evidence is incomplete") for item in unresolved_uncertainties[:2]]
        feedback.append("Critic contract claim remains unverified: " + "; ".join(reasons) + ". No test repair was routed from this uncertainty.")
    if regression_score_uncertain:
        feedback.append("A confirmed regression detection conflicts with the semantic score; retain the score and request review instead of changing thresholds.")
    if candidate_evaluated and critic_llm_attempted and semantic_score is None:
        critic_uncertain = True
        feedback.append("Semantic assessment failed or returned an invalid contract; candidate relevance is uncertain and requires review.")
    accepted = (execution.get("exit_code") == 0 and candidate_evaluated and score is not None and score >= threshold
                and semantic_score is not None and semantic_score >= semantic_threshold
                and coverage_not_regressed and (coverage_goal_met or regression_target_met)
                and not critic_blockers and not critic_uncertain)
    if regression_evidence:
        regression_detected = bool(regression_evidence.get("detection_success"))
        if not regression_detected:
            accepted = False
            feedback.append("Aucun test généré ne distingue encore la révision défectueuse de la révision corrigée; ajoute un test de régression fondé sur le ticket.")
    if semantic_score is None and not execution_blocked:
        feedback.append("Semantic critique was unavailable; deterministic execution diagnostics were retained for the next generation.")
    generated_names = set(execution.get("generated_failed_tests", []))
    problem_ledger, baseline_reproductions = build_problem_ledger(
        execution=execution,
        baseline=state.get("baseline_results") or {},
        critic_issues=(
            [issue for issue in parsed_critic.get("issues", []) if issue.get("test_name") not in confirmed_regression_tests]
            if semantic_score is not None and not critic_schema_error else []
        ),
        previous=state.get("problem_ledger", []),
        iteration=int(state.get("iteration", 0)),
    )
    if execution_blocked:
        blocker_category = (
            "ENVIRONMENT_CONFIGURATION" if execution_status == "environment_error" or execution.get("runner_failure_category") == "environment_configuration" else
            "TEST_COLLECTION_BLOCKED" if execution_status in {"collection_error", "no_tests_collected"} else
            "EXECUTION_INFRASTRUCTURE"
        )
        blocker_text = str(execution.get("runner_diagnostic") or execution.get("failure_details") or execution_status)
        identity = f"{blocker_category}|{execution_status}|{blocker_text[:240]}"
        problem_ledger = [item for item in problem_ledger if item.get("category") != blocker_category]
        problem_ledger.append({
            "id": hashlib.sha256(identity.encode("utf-8", errors="replace")).hexdigest()[:16],
            "category": blocker_category, "priority": "critical", "owner": "executor",
            "file": "", "test": "", "diagnosis": blocker_text[:1200],
            "context": f"pytest collection did not yield behavioral evidence ({execution_status}).",
            "tools": ["Docker runner classification", "pytest collection/JUnit evidence"],
            "expected_action": "Reconstruct approved test settings and rerun this exact generated candidate; do not route a test repair or semantic judgment.",
            "action_result": "", "status": "BLOCKED", "attempts": 1,
            "first_iteration": int(state.get("iteration", 0)), "last_iteration": int(state.get("iteration", 0)),
            "verification": "awaiting a valid collection and execution", "source": "execution_infrastructure",
        })
    actionable_generated_names = generated_names - unrepairable_generated
    critic_repair_targets = sorted(set(critic_repair_targets) - unrepairable_generated)
    # Collection/setup failures belong to the generated module even when pytest
    # cannot identify individual candidate functions.
    if execution.get("repairable_generated_collection") and execution.get("execution_status") in {"collection_error", "generation_error"}:
        actionable_generated_names.add("__generated_suite__")
    if baseline_reproductions:
        feedback.append("Generated test failures share an exception signature with the baseline; that match is ambiguous and does not establish a source defect. Inspect traceback frames and the test oracle before routing a repair: " + ", ".join(baseline_reproductions))
    if unrepairable_generated:
        feedback.append("Generated tests failed against explicit source placeholders and are blocked as source defects, not generator repairs: " + ", ".join(sorted(unrepairable_generated)))
    if run_dir:
        (Path(run_dir) / "problem_ledger.json").write_text(
            json.dumps(problem_ledger, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with (Path(run_dir) / "events.jsonl").open("a", encoding="utf-8") as stream:
            for task in problem_ledger:
                stream.write(json.dumps({
                    "timestamp": datetime.now(UTC).isoformat(), "node": "problem_router",
                    "status": "completed", "task_status": task["status"],
                    "iteration": int(state.get("iteration", 0)),
                    "repair_attempt": int(state.get("repair_attempt", 0)),
                    "role": f"Routed {task['category']} to {task['owner']}",
                    "inputs": {"problem_id": task["id"], "test": task["test"], "attempts": task["attempts"]},
                    "tools_used": task["tools"], "actions": [task["expected_action"]],
                    "output_summary": {"status": task["status"], "verification": task["verification"]},
                    "messages": [{"to": task["owner"], "task_id": task["id"], "category": task["category"], "status": task["status"]}],
                }, ensure_ascii=False) + "\n")
    handoff_feedback = []
    for generation_error in execution.get("generation_errors", []):
        handoff_feedback.append(f"Generation validation error: {generation_error}. Return valid new pytest tests based on the analyst plan; do not copy existing tests.")
    for finding in execution.get("test_failures", []):
        is_generated = finding.get("generated") if "generated" in finding else (
            finding.get("name") in generated_names or "smarttest_generated" in finding.get("classname", "")
        )
        if is_generated and finding.get("name") not in unrepairable_generated:
            handoff_feedback.append(f"Generated test failure {finding.get('name')}: {finding.get('detail', '')[:900]}")
    for report_item in execution.get("detailed_failure_reports", []):
        if report_item.get("test_name") in actionable_generated_names:
            handoff_feedback.append(f"Repair {report_item.get('test_name')}: {report_item.get('recommendation', '')}")
    if actionable_generated_names and execution.get("failure_details"):
        handoff_feedback.append("Generated test execution evidence:\n" + str(execution["failure_details"])[:1200])
        handoff_feedback.append(_failure_repair_context(code, execution["failure_details"], sorted(actionable_generated_names)))
    elif generated_failed > 0 and execution.get("failure_details"):
        handoff_feedback.append(
            "Generated failure was reported without a stable test identity; inspect this evidence and avoid changing unrelated tests:\n"
            + str(execution["failure_details"])[:1800]
        )
    generator_semantic_issues = [
        f"{issue['severity']} issue in {issue['test_name']} ({issue.get('category', 'review')}): "
        f"{issue['reason']} Fix: {issue['suggestion']} Evidence: {issue['evidence']}"
        for issue in parsed_critic.get("issues", [])
        if issue.get("category") == "test_defect"
        and issue.get("test_name") not in unrepairable_generated
        and issue.get("test_name") not in confirmed_regression_tests
        and issue.get("severity") in {"critical", "major"}
    ]
    handoff_feedback.extend(generator_semantic_issues)
    if len(tests) == 0 and not execution_blocked:
        handoff_feedback.append("No generated test functions were validated; produce new tests from the analyst plan.")
    if candidate_evaluated and not coverage_goal_met and state.get("coverage_available") and not regression_target_met:
        handoff_feedback.append("Add tests only for the remaining uncovered source lines/branches in the analyst plan; coverage data is not itself a behavior oracle.")
    effective_generator_feedback = generator_semantic_issues
    effective_generator_feedback.extend(
        message for message in feedback if message.startswith("Mutation-testing gap:")
    )
    baseline_has_failures = bool((state.get("baseline_results") or {}).get("test_failures"))
    effective_analyst_feedback = validated_analyst_feedback if semantic_score is not None and not baseline_has_failures else []
    if generator_semantic_issues:
        effective_next_strategy = "Repair only the named, evidence-supported generated-test defects."
    elif mutation_repair_targets:
        effective_next_strategy = "Add a minimal assertion for each observed surviving source mutant; preserve passing tests."
    elif actionable_generated_names:
        effective_next_strategy = "Repair the failed generated tests identified by pytest evidence."
    elif effective_analyst_feedback:
        effective_next_strategy = "Investigate the validated contract uncertainties before proposing further tests."
    elif parsed_critic.get("refuted_issues"):
        effective_next_strategy = "No repair routed: the Critic recommendations were contradicted by source or test evidence."
    else:
        effective_next_strategy = "No targeted repair is supported by the current evidence."
    result = validate_critic_assessment({"score": score, "assessment_status": "uncertain" if critic_uncertain else "evaluated" if candidate_evaluated else "not_evaluated_no_valid_suite", "heuristic_score": heuristic_score, "raw_heuristic_score": raw_heuristic_score, "semantic_score": semantic_score, "semantic_minimum_score": semantic_threshold, "critic_reported_score": parsed_critic.get("reported_score"), "semantic_score_consistent": parsed_critic.get("score_consistent"), "semantic_score_rationale_consistent": parsed_critic.get("score_rationale_consistent"), "semantic_score_rationale_conflicts": parsed_critic.get("score_rationale_conflicts", []), "semantic_dimensions": semantic_dimensions, "semantic_dimension_justifications": semantic_dimension_justifications, "semantic_independence_validation": parsed_critic.get("independence_validation"), "semantic_unsupported_issues": semantic_unsupported, "semantic_refuted_issues": parsed_critic.get("refuted_issues", []), "regression_confirmed_critic_conflicts": regression_critic_conflicts, "semantic_uncertain_issues": parsed_critic.get("uncertain_issues", []), "critic_evidence_conflict": {"requires_human_review": critic_score_conflict or score_contract_invalid, "unresolved_claims": unresolved_critical_claims, "score_rationale_conflicts": parsed_critic.get("score_rationale_conflicts", [])}, "critic_schema_error": critic_schema_error, "critic_retry_error": critic_retry_error, "accepted": accepted, "test_functions": len(tests), "assertions": assertions, **assertion_metrics, "generated_tests_passed": generated_passed, "generated_tests_failed": generated_failed, "generated_passed_tests": execution.get("generated_passed_tests", []), "generated_failed_tests": execution.get("generated_failed_tests", []), "execution_pass_rate": round(100 * executed_ratio, 2) if candidate_evaluated else None, "generated_execution_pass_rate": generated_execution_rate, "line_coverage": _line_coverage(((execution.get("coverage") or {}).get("totals") or {})) if candidate_evaluated else None, "combined_coverage": ((execution.get("coverage") or {}).get("totals") or {}).get("percent_covered") if candidate_evaluated else None, "branch_coverage": ((execution.get("coverage") or {}).get("totals") or {}).get("percent_branches_covered") if candidate_evaluated else None, "mutation_status": (state.get("mutation_results") or {}).get("status", "not_run"), "mutation_score": (state.get("mutation_results") or {}).get("mutation_score"), "mutation_killed": (state.get("mutation_results") or {}).get("killed"), "mutation_survived": (state.get("mutation_results") or {}).get("survived"), "coverage_status": coverage_status, "coverage_goal_met": coverage_goal_met, "coverage_improved": coverage_improved, "coverage_comparison_interpretable": candidate_evaluated and not bool(regression_evidence), "regression_target_met": regression_target_met, "feedback": feedback, "feedback_for_generator": effective_generator_feedback, "feedback_for_analyst": effective_analyst_feedback, "next_iteration_strategy": effective_next_strategy, "issues": parsed_critic.get("issues", []), "method": semantic_method, "duration_seconds": critic_duration})
    candidate = {
        "iteration": int(state.get("iteration", 0)) + 1,
        "generated_tests": code,
        "execution": execution,
        "critic": result,
        "coverage_after": after,
        "combined_coverage_after": state.get("combined_coverage_after"),
        "branch_coverage_after": branch_after,
    }
    previous_best = state.get("best_candidate")
    fingerprints = list(state.get("candidate_fingerprints", []))
    fingerprint = _candidate_fingerprint(code)
    repeated_candidate = fingerprint in fingerprints
    candidate_stagnated = bool(
        candidate_evaluated and repeated_candidate and previous_best
        and _candidate_rank(candidate) <= _candidate_rank(previous_best)
    )
    if candidate_evaluated and not repeated_candidate:
        fingerprints.append(fingerprint)
    fingerprints = fingerprints[-10:]
    result["stagnated"] = candidate_stagnated
    if candidate_stagnated:
        feedback.append("The same generated suite has already run without measurable improvement; stopping to avoid an unproductive retry.")
    best_candidate = (
        candidate if candidate_evaluated and (previous_best is None or _candidate_rank(candidate) > _candidate_rank(previous_best))
        else previous_best
    )
    iteration_record = {
        "iteration": int(state.get("iteration", 0)) + 1,
        "repair_attempt": int(state.get("repair_attempt", 0)),
        "candidate_evaluated": candidate_evaluated,
        "generation_mode": state.get("generation_mode", "unknown"),
        "test_count": len(tests),
        "execution_status": execution.get("execution_status", "passed" if execution.get("exit_code") == 0 else "failed"),
        "collected_tests": execution.get("collected_tests", execution.get("passed", 0) + execution.get("failed", 0) + execution.get("errors", 0)),
        "passed": execution.get("passed_tests", execution.get("passed", 0)),
        "failed": execution.get("failed_tests", execution.get("failed", 0) + execution.get("errors", 0)),
        "generated_passed": generated_passed,
        "generated_failed": generated_failed,
        "coverage_after": after,
        "branch_coverage_after": branch_after,
        "critic_score": score,
        "semantic_score": semantic_score,
        "semantic_independence_validation": parsed_critic.get("independence_validation"),
        "repair_targets": sorted(actionable_generated_names | set(critic_repair_targets)),
        "feedback_for_generator": feedback,
        "next_iteration_strategy": effective_next_strategy,
        "accepted": accepted,
        "candidate_fingerprint": fingerprint,
        "test_file": state.get("generated_test_iteration_file"),
    }
    history = [*state.get("iteration_history", []), iteration_record]
    trace = AgentTrace(
        agent="critic", role="Diagnose execution, assess test strength, and route precise improvements",
        iteration=int(state.get("iteration", 0)), status="completed" if semantic_score is not None else "partial",
        inputs={"test_count": len(tests), "execution_status": iteration_record["execution_status"],
                "failure_count": len(execution.get("detailed_failure_reports", execution.get("test_failures", []))),
                "uncovered_files": len(state.get("uncovered_details", []))},
        tools_used=["AST assertion/redundancy inspection", "JUnit/pytest diagnostic review", "coverage comparison", "LLM semantic review" if semantic_score is not None else "deterministic critic fallback"],
        actions=["Classified each grounded issue and distinguished execution from semantic evidence", "Selected test repair targets", "Set next-iteration strategy"],
        output_summary={"score": score, "semantic_score": semantic_score, "accepted": accepted,
                        "repair_targets": iteration_record["repair_targets"], "feedback_count": len(feedback),
                        "next_iteration_strategy": effective_next_strategy},
        messages=[
            {"to": "generator", "type": "repair_and_improvement_feedback", "issues": [issue for issue in parsed_critic.get("issues", []) if issue.get("test_name") in {test.name for test in tests} and issue.get("category") == "test_defect" and issue.get("test_name") not in unrepairable_generated], "instructions": handoff_feedback[:12]},
            {"to": "analyst", "type": "remaining_coverage_and_scenario_gaps", "instructions": effective_analyst_feedback},
        ],
    )
    run_dir = state.get("run_dir")
    if run_dir:
        (Path(run_dir) / "iteration_history.json").write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
    unvalidated_candidate = ({"generated_tests": code, "execution": execution, "status": "execution_blocked" if execution_blocked else "not_evaluated", "assessment_status": result.get("assessment_status"), "candidate_fingerprint": fingerprint}
                            if not candidate_evaluated and code.strip() else None)
    return {"critic_result": result, "critic_feedback": "\n".join([*handoff_feedback, *[message for message in feedback if message.startswith("Mutation-testing gap:")]]), "critic_feedback_structured": parsed_critic, "critic_repair_targets": critic_repair_targets, "mutation_repair_targets": mutation_repair_targets, "actionable_generator_targets": sorted(actionable_generated_names | set(critic_repair_targets) | ({"mutation_survivor"} if mutation_repair_targets else set())), "critic_uncertain": critic_uncertain, "provider_suspension": provider_suspension, "generator_feedback": handoff_feedback, "analyst_feedback": effective_analyst_feedback, "unresolved_issues": semantic_issues + [failure.get("recommendation", "") for failure in execution.get("detailed_failure_reports", [])], "problem_ledger": problem_ledger, "accepted": accepted, "best_candidate": best_candidate, "unvalidated_candidate": unvalidated_candidate, "candidate_fingerprints": fingerprints, "stagnated": candidate_stagnated, "iteration_history": history, "current_iteration": int(state.get("iteration", 0)), "llm_calls": max(persisted_calls, int(state.get("llm_calls", 0)) + critic_llm_call_count), "agent_trace": trace.model_dump() if hasattr(trace, "model_dump") else trace.dict(), "agent_traces": [*state.get("agent_traces", []), trace.model_dump() if hasattr(trace, "model_dump") else trace.dict()], "stage": "criticized"}


def finalize_node(state: dict[str, Any]) -> dict[str, Any]:
    run_dir = Path(state["run_dir"])
    run_dir.mkdir(parents=True, exist_ok=True)
    best = state.get("best_candidate")
    unvalidated_candidate = state.get("unvalidated_candidate")
    unvalidated_tests_path = None
    if best:
        coverage_after = best.get("coverage_after")
        combined_coverage_after = best.get("combined_coverage_after")
        branch_after = best.get("branch_coverage_after")
        critic = best.get("critic")
        execution = best.get("execution")
        accepted = bool(critic and critic.get("accepted"))
        best_iteration = best.get("iteration")
        best_tests_path = run_dir / "generated_tests" / "test_generated_best.py"
        best_tests_path.parent.mkdir(parents=True, exist_ok=True)
        best_tests_path.write_text(best.get("generated_tests", "") + "\n", encoding="utf-8")
        final_test_suite_path = run_dir / "generated_tests" / "test_generated_final.py"
        final_test_suite_path.write_text(best.get("generated_tests", "") + "\n", encoding="utf-8")
    else:
        candidate_not_evaluated = bool((state.get("critic_result") or {}).get("assessment_status") == "not_evaluated_no_valid_suite")
        coverage_after = None if candidate_not_evaluated else state.get("coverage_after", state.get("coverage_before"))
        combined_coverage_after = None if candidate_not_evaluated else state.get("combined_coverage_after", state.get("combined_coverage_before"))
        branch_after = None if candidate_not_evaluated else state.get("branch_coverage_after", state.get("branch_coverage_before"))
        critic = state.get("critic_result")
        execution = state.get("execution_result")
        accepted = bool(state.get("accepted"))
        best_iteration = None
        best_tests_path = None
        final_test_suite_path = None
        candidate_code = (unvalidated_candidate or {}).get("generated_tests") or state.get("generated_tests", "")
        if candidate_code.strip():
            unvalidated_tests_path = run_dir / "generated_tests" / "test_generated_unvalidated.py"
            unvalidated_tests_path.parent.mkdir(parents=True, exist_ok=True)
            unvalidated_tests_path.write_text(candidate_code.rstrip() + "\n", encoding="utf-8")
    coverage_saturated = bool(state.get("coverage_saturated"))
    coverage_status = (
        critic.get("coverage_status") if critic else
        "already_complete" if coverage_saturated else
        "unavailable" if not state.get("coverage_available") else "no_improvement"
    )
    global_timeout_hit = "global workflow timeout" in str(state.get("run_error", "")).lower()
    execution_timed_out = bool((execution or {}).get("timed_out"))
    baseline = state.get("baseline_results") or {}
    baseline_status = baseline.get("execution_status")
    baseline_blocked = baseline_status in {"environment_error", "timeout", "runner_error", "collection_error"} or (
        baseline_status == "no_tests_collected" and int(baseline.get("project_test_files_detected", 0) or 0) > 0
    )
    execution_status = (execution or {}).get("execution_status")
    execution_blocked = execution_status in {"environment_error", "timeout", "runner_error"} or (
        execution_status in {"collection_error", "no_tests_collected"}
        and not (execution or {}).get("repairable_generated_collection")
    )
    evidence_blocked = baseline_blocked or execution_blocked
    diagnostic = (
        state.get("run_error")
        or baseline.get("runner_diagnostic")
        or ((execution or {}).get("runner_diagnostic") if evidence_blocked else None)
        or ("Baseline pytest did not collect existing tests." if baseline_blocked else None)
    )
    usage_path = run_dir / "llm_calls.json"
    llm_usage = json.loads(usage_path.read_text(encoding="utf-8")) if usage_path.is_file() else {"total": 0}
    if state.get("provider_suspension"):
        status = "PROVIDER_SUSPENDED"
    elif global_timeout_hit or execution_timed_out:
        status = "TIMEOUT"
    elif state.get("run_error"):
        status = "ERROR"
    elif evidence_blocked:
        status = "ERROR"
    elif execution and (
        execution.get("exit_code") != 0
        or int(execution.get("failed", 0)) > 0
        or int(execution.get("errors", 0)) > 0
        or int(execution.get("generated_failed", 0)) > 0
    ):
        status = "REJECTED"
    elif critic and critic.get("assessment_status") == "uncertain":
        status = "UNCERTAIN"
    elif accepted:
        status = "ACCEPTED"
    elif best and best.get("critic", {}).get("semantic_score") is not None:
        status = "REJECTED"
    else:
        status = "PARTIAL"
    problem_ledger = [
        {**task, "status": "UNRESOLVED"}
        if task.get("status") in {"OPEN", "ASSIGNED", "IN_PROGRESS"} else task
        for task in state.get("problem_ledger", [])
    ]
    unresolved_tasks = [task for task in problem_ledger if task.get("status") not in {"VERIFIED", "FIXED"}]
    used_llm_calls = max(int(state.get("llm_calls", 0)), int(llm_usage.get("total", 0)))
    llm_budget = int(state.get("max_llm_calls", max(8, int(state.get("max_iterations", 2) or 2) * 8)))
    if state.get("provider_suspension"):
        run_outcome = "provider_quota_suspended"
    elif global_timeout_hit or execution_timed_out:
        run_outcome = "resource_limit"
    elif state.get("run_error"):
        run_outcome = "technical_block"
    elif evidence_blocked:
        run_outcome = "technical_block"
    elif not accepted and used_llm_calls >= llm_budget:
        run_outcome = "resource_limit"
    elif critic and critic.get("assessment_status") == "uncertain":
        run_outcome = "critic_uncertainty_review_required"
    elif accepted:
        run_outcome = "fully_validated"
    elif any(task.get("category") == "SOURCE_DEFECT" for task in unresolved_tasks):
        run_outcome = "project_or_baseline_defect"
    elif execution and execution.get("execution_status") == "generation_error":
        run_outcome = "generation_block"
    elif best and (
        bool((critic or {}).get("coverage_improved"))
        or int((critic or {}).get("generated_tests_passed", 0)) > 0
    ):
        run_outcome = "partially_improved"
    else:
        run_outcome = "not_validated"
    profile_roles = ("analyst", "analyst_repair", "generator", "generator_repair", "critic", "critic_json_repair")
    effective_agent_profiles = {}
    for role in profile_roles:
        try:
            effective_agent_profiles[role] = agent_profile(role, state)
        except (TypeError, ValueError):
            continue
    persisted_stop = {}
    try:
        stop_path = run_dir / "stop_reason.json"
        if stop_path.is_file():
            persisted_stop = json.loads(stop_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        persisted_stop = {}
    report = {
        "run_id": state.get("run_id"), "project": state.get("project_info"), "adapter": state.get("adapter"),
        "status": status, "outcome": run_outcome,
        "candidate_evaluated": bool(critic and critic.get("assessment_status") in {"evaluated", "uncertain"}),
        "error": diagnostic, "coverage_before": state.get("coverage_before"),
        "provider_suspension": state.get("provider_suspension"),
        "combined_coverage_before": state.get("combined_coverage_before"),
        "coverage_metric_version": "2.0",
        "error_attribution": state.get("run_blocker") or (
            {"category": "workflow_error", "phase": state.get("stage"), "message": state.get("run_error")}
            if state.get("run_error") else
            {"category": (execution or {}).get("runner_failure_category") or ("environment_configuration" if (execution or {}).get("execution_status") == "environment_error" else "test_collection" if (execution or {}).get("execution_status") in {"collection_error", "no_tests_collected"} else "execution_infrastructure"), "phase": (execution or {}).get("runner_failure_phase") or (execution or {}).get("failure_phase") or "candidate_execution", "message": diagnostic or (execution or {}).get("runner_diagnostic") or (execution or {}).get("failure_details"), "execution_status": (execution or {}).get("execution_status")}
            if execution_blocked and not baseline_blocked else
            {"category": (baseline.get("runner_failure_category") or ("environment_configuration" if baseline_status == "environment_error" else "execution_infrastructure")) if baseline_status in {"environment_error", "timeout", "runner_error"} else "test_collection", "phase": baseline.get("runner_failure_phase", "baseline"), "message": diagnostic, "execution_status": baseline_status}
            if baseline_blocked else
            {"category": "generation_validation", "phase": "generator_output_validation", "message": (execution or {}).get("failure_details") or "; ".join((execution or {}).get("generation_errors", []))}
            if (execution or {}).get("execution_status") == "generation_error" else {}
        ),
        "coverage_after": coverage_after, "combined_coverage_after": combined_coverage_after,
        "branch_coverage_before": state.get("branch_coverage_before"),
        "branch_coverage_after": branch_after,
        "coverage_delta_percentage_points": round(float(coverage_after) - float(state["coverage_before"]), 2) if coverage_after is not None and state.get("coverage_before") is not None else None,
        "coverage_goal": {
            "status": coverage_status,
            "already_complete_at_baseline": coverage_saturated,
            "improved": bool(critic and critic.get("coverage_improved")),
            "target_met": bool(critic and critic.get("coverage_goal_met")) or coverage_saturated,
            "best_iteration": best_iteration,
        },
        "best_generated_tests_file": str(best_tests_path) if best_tests_path else None,
        "unvalidated_generated_tests_file": str(unvalidated_tests_path) if unvalidated_tests_path else None,
        "unvalidated_candidate_status": (unvalidated_candidate or {}).get("status"),
        "scenario_dispositions": state.get("scenario_dispositions", []),
        "final_test_suite": str(final_test_suite_path) if final_test_suite_path else None,
        "generated_test_types": extract_test_types(best.get("generated_tests", "") if best else state.get("generated_tests", "")),
        "generated_tests_by_type": {
            "unit": sum(kind == "unit" for kind in extract_test_types(best.get("generated_tests", "") if best else state.get("generated_tests", "")).values()),
            "integration": sum(kind == "integration" for kind in extract_test_types(best.get("generated_tests", "") if best else state.get("generated_tests", "")).values()),
        },
        "generation_duration_seconds": state.get("generation_duration_seconds"),
        "llm_usage": llm_usage,
        "critic": critic, "execution": execution,
        "iterations": len(state.get("iteration_history", [])),
        "iteration_history": state.get("iteration_history", []),
        "agent_traces_file": str(run_dir / "agent_traces.jsonl"),
        "prompts_directory": str(run_dir / "prompts"),
        "analysis_plan": state.get("analysis_plan", {}),
        "agent_roles": {
            "analyst": "Build and refresh a source-backed prioritized scenario plan.",
            "generator": "Create, repair, and extend only generated pytest files.",
            "validation": "Run pytest and coverage in isolated Docker; classify failures and retain logs/JUnit.",
            "critic": "Review execution plus assertion relevance; route grounded feedback to generator and analyst.",
        },
        "agent_tools": {
            "analyst": ["Python AST/source reader", "pytest/JUnit baseline reader", "line and branch coverage reader", "structured LLM planner with deterministic fallback"],
            "generator": ["LLM test generator", "project module/export index", "pytest fixture and existing-test context", "AST/symtable syntax, import, duplicate and name validation"],
            "validation": ["dependency manifest/import scanner", "isolated Docker runner", "pytest collection/JUnit parser", "coverage.py", "timeout and runner diagnostics"],
            "critic": ["deterministic execution and baseline-signature classifier", "AST assertion analysis", "structured LLM review with schema repair", "persistent problem ledger and targeted routing"],
        },
        "unresolved_issues": state.get("unresolved_issues", []),
        "problem_ledger": problem_ledger,
        "environment_plan": state.get("environment_plan", {}),
        "problem_summary": {
            "total": len(problem_ledger),
            "verified": sum(task.get("status") == "VERIFIED" for task in problem_ledger),
            "open": sum(task.get("status") in {"OPEN", "ASSIGNED", "IN_PROGRESS"} for task in problem_ledger),
            "blocked_or_unresolved": sum(task.get("status") in {"BLOCKED", "UNRESOLVED"} for task in problem_ledger),
        },
        "mutation_results": state.get("mutation_results", {"status": "not_run", "reason": "Generic workflow does not run mutation testing."}),
        "final_test_suite_code": best.get("generated_tests", "") if best else state.get("generated_tests", ""),
        "baseline_status": (
            "no_tests_in_project" if int((state.get("baseline_results") or {}).get("collected", 0)) == 0 and int((state.get("baseline_results") or {}).get("project_test_files_detected", 0) or 0) == 0 else
            (state.get("baseline_results") or {}).get("execution_status") if (state.get("baseline_results") or {}).get("execution_status") in {"environment_error", "timeout", "runner_error", "collection_error", "no_tests_collected"} else
            "completed" if (state.get("baseline_results") or {}).get("exit_code") == 0 else "completed_with_failures"
        ),
        "llm_calls": max(int(state.get("llm_calls", 0)), int(llm_usage.get("total", 0))),
        "max_llm_calls": state.get("max_llm_calls", max(8, int(state.get("max_iterations", 2) or 2) * 8)),
        "workflow_timeout_seconds": state.get("workflow_timeout_seconds"),
        "stop_reason": (
            "provider_quota_suspended" if state.get("provider_suspension") else
            "global_workflow_timeout" if global_timeout_hit else
            persisted_stop.get("reason") if persisted_stop.get("reason") else
            baseline_status if baseline_blocked else
            state.get("run_error") if state.get("run_error") else
            "quality_accepted" if accepted else
            "semantic_uncertainty_review_required" if critic and critic.get("assessment_status") == "uncertain" else
            "source_placeholders_blocked" if execution and execution.get("unrepairable_generated_tests") and not state.get("actionable_generator_targets") else
            "repair_attempts_exhausted" if int(state.get("repair_attempt", 0)) >= int(state.get("max_repair_attempts", 2)) and state.get("actionable_generator_targets") else
            "stagnation_no_improvement" if state.get("stagnated") else
            "llm_call_budget_exhausted" if max(int(state.get("llm_calls", 0)), int(llm_usage.get("total", 0))) >= int(state.get("max_llm_calls", max(8, int(state.get("max_iterations", 2) or 2) * 8))) else
            "iteration_limit_reached"
        ),
        "stopped_early_no_progress": bool(state.get("stagnated")),
        "last_iteration_critic": state.get("critic_result"),
        "model": os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b"),
        "configuration": {
            "llm_provider": os.getenv("SMARTTEST_LLM_PROVIDER", "ollama"),
            "llm_base_url": os.getenv("SMARTTEST_LLM_BASE_URL", os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")),
            "llm_api_key_env": os.getenv("SMARTTEST_LLM_API_KEY_ENV", "OPENAI_API_KEY"),
            "llm_api_key_ref": os.getenv("SMARTTEST_LLM_API_KEY_REF"),
            "llm_temperature": float(os.getenv("SMARTTEST_LLM_TEMPERATURE", "0")),
            "llm_top_p": float(os.getenv("SMARTTEST_LLM_TOP_P")) if os.getenv("SMARTTEST_LLM_TOP_P") else None,
            "llm_model": os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b"),
            "max_iterations": state.get("max_iterations"),
            "timeout_seconds": state.get("timeout_seconds"),
            "llm_timeout_seconds": state.get("llm_timeout_seconds"),
            "max_llm_calls": state.get("max_llm_calls", max(8, int(state.get("max_iterations", 2) or 2) * 8)),
            "workflow_timeout_seconds": state.get("workflow_timeout_seconds"),
            "min_quality_score": state.get("min_quality_score"),
            "docker_image": state.get("docker_image"),
            "agent_profiles": state.get("agent_profiles", {}),
            "effective_agent_profiles": effective_agent_profiles,
        },
        "timings": {
            "generation_seconds": state.get("generation_duration_seconds"),
            "execution_seconds": (execution or {}).get("duration_seconds"),
            "critic_seconds": (critic or {}).get("duration_seconds") if critic else None,
        },
        "errors": state.get("errors", []), "limitations": [
            f"Only registered generic-workflow adapters are executable; active adapters: {', '.join(item['id'] for item in available_adapters()) or 'none'}.",
            "Language/framework detection does not imply execution support; unsupported ecosystems are rejected before generation.",
            "LLM critique is evidence-grounded but is not a proof of functional correctness.",
            "Mutation testing is not run in the generic path unless explicitly requested.",
            "Container isolation depends on Docker daemon/kernel security.",
        ],
    }
    (run_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "report.md").write_text(
        "# SmartTest-AI run\n\n" + "```json\n" + json.dumps(report, ensure_ascii=False, indent=2) + "\n```\n", encoding="utf-8"
    )
    return {"final_report": report, "accepted": accepted, "stage": "completed"}
