"""Unified comparative test-generation protocol for HumanEval, MBPP and SWE-bench.

This reports a research protocol for generated tests. It is not an official
HumanEval pass@k, MBPP score, or SWE-bench resolution score.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import random
import shutil
import subprocess
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from config.settings import BASE_DIR
from experiments import humaneval, mbpp, swebench
from experiments.generic_mutation import run_mutation_testing
from sandbox.generic_runner import run_in_docker
from tools import llm_client
from tools.llm_client import ask_llm
from tools.llm_usage import begin_capture, end_capture

STRATEGIES = ("reference", "direct", "multiagent")
DEFAULT_IMAGE = "smarttest-runner:latest"


def _default_output_dir() -> str:
    configured = os.getenv("SMARTTEST_BENCHMARK_OUTPUT")
    if configured:
        return configured
    try:
        if shutil.disk_usage(BASE_DIR).free < 5 * 1024**3 and Path("E:/").exists() and shutil.disk_usage("E:/").free > 5 * 1024**3:
            return "E:/SmartTest-AI/benchmark-pipeline"
    except OSError:
        pass
    return str(BASE_DIR / "experiments" / "benchmark-pipeline")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _coverage(execution: dict[str, Any] | None) -> tuple[float | None, float | None]:
    totals = ((execution or {}).get("coverage") or {}).get("totals") or {}
    return totals.get("percent_covered"), totals.get("percent_branches_covered")


def _coverage_delta(before: Any, after: Any) -> float | None:
    return round(float(after) - float(before), 2) if before is not None and after is not None else None


def _test_pass_metrics(execution: dict[str, Any] | None, *, generated_only: bool = True) -> dict[str, Any]:
    result = execution or {}
    if generated_only and ("generated_passed" in result or "generated_failed" in result):
        passed = int(result.get("generated_passed", 0) or 0)
        failed = int(result.get("generated_failed", 0) or 0)
    else:
        passed = int(result.get("passed", result.get("passed_tests", 0)) or 0)
        failed = int(result.get("failed", result.get("failed_tests", 0)) or 0)
    total = passed + failed
    return {"tests_passed": passed, "tests_failed": failed,
            "test_success_rate_percent": round(100 * passed / total, 2) if total else None}


def _safe_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", value)
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"Unsafe benchmark task ID: {value!r}")
    return cleaned


def _mean(values: list[Any]) -> float | None:
    numeric = [float(value) for value in values if isinstance(value, (int, float))]
    return round(sum(numeric) / len(numeric), 2) if numeric else None


def _load(benchmark: str, swe_split: str = "test") -> tuple[list[dict[str, Any]], str]:
    if benchmark == "humaneval":
        return humaneval.load_tasks()
    if benchmark == "mbpp":
        return mbpp.load_tasks()
    rows, fingerprint = swebench.load_instances(swe_split, with_metadata=True)
    return rows, str(fingerprint or "")


def _task_id(benchmark: str, task: dict[str, Any]) -> str:
    return str(task.get("task_id") if benchmark != "swebench" else task.get("instance_id"))


def _solution(benchmark: str, task: dict[str, Any]) -> str:
    return humaneval._solution_source(task) if benchmark == "humaneval" else mbpp._solution_source(task)


def _reference_tests(benchmark: str, task: dict[str, Any]) -> str:
    return humaneval._reference_test_source(task) if benchmark == "humaneval" else mbpp._reference_test_source(task)


def _partial_reference_split(benchmark: str, task: dict[str, Any], seed: int) -> tuple[str, str, dict[str, Any]]:
    """Deterministically separate visible reference assertions from evaluator-only checks."""
    if benchmark == "mbpp":
        checks = list(task.get("test_list", []))
        if len(checks) < 2:
            full = _reference_tests(benchmark, task)
            return full, "", {"profile": "partial", "fallback": "fewer_than_two_reference_checks", "initial_checks": len(checks), "holdout_checks": 0}
        indexed = sorted(range(len(checks)), key=lambda i: hashlib.sha256(f"{seed}:{task['task_id']}:{i}".encode()).hexdigest())
        held = set(indexed[: max(1, len(checks) // 2)])
        initial_task = dict(task, test_list=[check for i, check in enumerate(checks) if i not in held])
        held_task = dict(task, test_list=[check for i, check in enumerate(checks) if i in held])
        return mbpp._reference_test_source(initial_task), mbpp._reference_test_source(held_task), {
            "profile": "partial", "seed": seed, "initial_checks": len(checks) - len(held), "holdout_checks": len(held),
        }
    full = _reference_tests(benchmark, task)
    tree = ast.parse(full)
    wrapper = next((node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "test_humaneval_reference"), None)
    check = next((node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "check"), None)
    if not wrapper or not check:
        return full, "", {"profile": "partial", "fallback": "reference_structure_unrecognized", "initial_checks": 0, "holdout_checks": 0}
    checks = [node for node in check.body if isinstance(node, ast.Assert)]
    if len(checks) < 2:
        return full, "", {"profile": "partial", "fallback": "fewer_than_two_reference_checks", "initial_checks": len(checks), "holdout_checks": 0}
    indexed = sorted(range(len(checks)), key=lambda i: hashlib.sha256(f"{seed}:{task['task_id']}:{i}".encode()).hexdigest())
    held = set(indexed[: max(1, len(checks) // 2)])
    lines = full.splitlines()
    shared_top_level = [node for node in tree.body if node not in {wrapper, check}]
    shared_source = "\n\n".join(ast.get_source_segment(full, node) or "" for node in shared_top_level).strip()
    common = [node for node in check.body if node not in checks]
    def build(selected: set[int], suffix: str) -> str:
        body = [*common, *(node for i, node in enumerate(checks) if (i in selected))]
        # Preserve original check order and exact assertion text; helpers/imports remain shared.
        body = sorted(body, key=lambda node: node.lineno)
        rendered = "\n".join("\n".join(lines[node.lineno - 1:node.end_lineno]) for node in body)
        imports = (shared_source + "\n\n") if shared_source else ""
        return f"{imports}def check_{suffix}(candidate):\n{rendered}\n\n" + f"def test_humaneval_{suffix}():\n    check_{suffix}({task['entry_point']})\n"
    initial_ids = set(range(len(checks))) - held
    return build(initial_ids, "initial"), build(held, "holdout"), {
        "profile": "partial", "seed": seed, "initial_checks": len(initial_ids), "holdout_checks": len(held),
    }


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _usage(path: Path) -> dict[str, int]:
    value = _read_json(path, {}) or {}
    calls = value.get("calls", [])
    return {
        "calls": len(calls),
        "prompt": sum(int(call.get("prompt_tokens") or 0) for call in calls),
        "output": sum(int(call.get("output_tokens") or 0) for call in calls),
    }


def _swe_source_context(task: dict[str, Any], root: Path) -> tuple[str, list[str]]:
    words = {word.lower() for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", str(task.get("problem_statement", "")))}
    ranked: list[tuple[int, Path, str]] = []
    ignored = {".git", ".venv", "venv", "tests", "test", "site-packages", "__pycache__", "node_modules"}
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(name for name in dirs if name not in ignored)
        for filename in files:
            if not filename.endswith(".py"):
                continue
            path = Path(current) / filename
            rel = path.relative_to(root)
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            score = sum(1 for word in words if re.search(rf"\b{re.escape(word)}\b", text, re.IGNORECASE))
            if score:
                ranked.append((score, rel, text))
    ranked.sort(key=lambda row: (-row[0], str(row[1])))
    context = "\n\n".join(f"# {rel.as_posix()}\n{text[:5000]}" for _, rel, text in ranked[:4])[:12000]
    if not context:
        context = "No source file could be associated deterministically with issue terms."
    return context, [rel.as_posix() for _, rel, _ in ranked[:4]]


def _common_critic(
    benchmark: str, task: dict[str, Any], generated: str, execution: dict[str, Any],
    mutation: dict[str, Any], baseline: dict[str, Any] | None, source: str,
    reference: str, run_dir: Path, quality: float, regression_evidence: dict[str, Any] | None = None,
    agent_profiles: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Post-hoc shared evaluator used unchanged for direct and agent candidates."""
    from agents.generic_pipeline import critic_node

    baseline = baseline or {}
    base_line, base_branch = _coverage(baseline)
    line, branch = _coverage(execution)
    state = {
        "run_dir": str(run_dir), "project_name": _task_id(benchmark, task), "benchmark": benchmark,
        "iteration": 0, "generated_tests": generated, "source_context": source,
        "task_context": _task_statement(benchmark, task), "existing_tests_context": reference,
        "execution_result": execution, "baseline_results": baseline, "mutation_results": mutation,
        "coverage_before": base_line, "coverage_after": line,
        "branch_coverage_before": base_branch, "branch_coverage_after": branch,
        "coverage_available": base_line is not None,
        "coverage_saturated": base_line is not None and base_line >= 99.99 and (base_branch is None or base_branch >= 99.99),
        "min_quality_score": quality, "min_semantic_score": quality,
        "llm_calls": 0, "max_llm_calls": 3, "max_iterations": 1,
        "require_test_type_markers": False, "benchmark_evaluator": True,
        "benchmark_regression_evidence": regression_evidence,
        "agent_profiles": agent_profiles or {},
    }
    result = critic_node(state)["critic_result"]
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "evaluation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    usage = _usage(run_dir / "llm_calls.json")
    return {
        "status": "accepted" if result.get("accepted") else "uncertain" if result.get("assessment_status") == "uncertain" else "not_accepted",
        "score": result.get("score"), "semantic_score": result.get("semantic_score"),
        "accepted": result.get("accepted"), "critic": result,
        "llm_calls": usage["calls"], "tokens": {"prompt": usage["prompt"], "output": usage["output"]},
        "evaluator": "same post-hoc Critique-Pertinence node, schema, evidence validator, and thresholds for all generated candidates",
    }


def _task_statement(benchmark: str, task: dict[str, Any]) -> str:
    if benchmark == "humaneval":
        return f"Official HumanEval task {task['task_id']}\n{task.get('prompt', '')}"
    if benchmark == "mbpp":
        return f"Official MBPP task {task['task_id']}\n{task.get('prompt', '')}"
    return f"SWE-bench issue {task.get('instance_id')}\n{task.get('problem_statement', '')}"


def _write_case(root: Path, source: str, reference: str) -> None:
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "solution.py").write_text(source, encoding="utf-8")
    (root / "tests" / "test_reference.py").write_text(reference.rstrip() + "\n", encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\npython_files = test_*.py\n", encoding="utf-8")


def _agent_visible_reference(project: Path, fallback: str) -> str:
    """Return only the suite installed for agents, never the evaluator holdout."""
    visible = project / "tests" / "test_reference.py"
    return visible.read_text(encoding="utf-8") if visible.is_file() else fallback


def _holdout_prompt_overlap(holdout_reference: str, prompt_root: Path) -> dict[str, Any]:
    """Audit exact assertion-expression exposure in saved agent prompts."""
    if not holdout_reference:
        return {"checked": False, "overlapping_assertions": [], "prompt_files": 0}
    try:
        tree = ast.parse(holdout_reference)
    except SyntaxError:
        return {"checked": False, "overlapping_assertions": [], "prompt_files": 0, "reason": "holdout_parse_error"}
    expressions = {re.sub(r"\s+", "", ast.unparse(node.test)) for node in ast.walk(tree) if isinstance(node, ast.Assert)}
    files = sorted(prompt_root.rglob("*.txt")) if prompt_root.is_dir() else []
    overlaps = []
    for path in files:
        text = re.sub(r"\s+", "", path.read_text(encoding="utf-8", errors="replace"))
        for index, expression in enumerate(sorted(expressions)):
            if expression and expression in text:
                overlaps.append({"expression_index": index, "prompt_file": path.name})
    return {"checked": True, "overlapping_assertions": overlaps, "prompt_files": len(files),
            "interpretation": "Exact-match prompt audit only; cannot rule out semantic leakage or pretraining knowledge."}


def _direct(
    benchmark: str, task: dict[str, Any], root: Path, run_dir: Path,
    image: str, timeout: int, token_budget: int, quality: float,
    baseline_execution: dict[str, Any] | None = None,
    agent_profiles: dict[str, Any] | None = None,
    visible_reference_tests: str | None = None,
) -> dict[str, Any]:
    total_started = time.perf_counter()
    source = _solution(benchmark, task)
    reference = visible_reference_tests
    if reference is None:
        reference = _agent_visible_reference(root, _reference_tests(benchmark, task))
    baseline = baseline_execution or run_in_docker(root, run_dir / "pytest", "", image=image, timeout_seconds=timeout)
    if baseline.get("execution_status") in {"environment_error", "timeout", "runner_error"}:
        raise RuntimeError(f"Reference-suite Docker preflight failed: {baseline.get('runner_diagnostic') or baseline.get('execution_status')}")
    coverage = baseline.get("coverage") or {}
    solution_file = (coverage.get("files") or {}).get("/app/solution.py") or (coverage.get("files") or {}).get("solution.py") or {}
    missing_lines = solution_file.get("missing_lines", [])
    prompt = (
        humaneval._generator_prompt(task, source, reference, missing_lines)
        if benchmark == "humaneval" else mbpp._generator_prompt(task, source, reference, missing_lines)
    )
    prompt += "\nResearch protocol: add only issue/specification-grounded pytest tests. Do not change production code or existing reference tests."
    from tools.agent_runtime import agent_profile, configure_prompt
    generation_state = {"agent_profiles": agent_profiles or {}, "max_generation_tokens": token_budget}
    profile = agent_profile("generator", generation_state)
    prompt, prompt_meta = configure_prompt(prompt, "generator", profile)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "generation_prompt.txt").write_text(prompt, encoding="utf-8")
    usage, token = begin_capture()
    started = time.perf_counter()
    try:
        response = ask_llm(prompt, max_output_tokens=int(profile["max_output_tokens"]), max_retries=0,
                           model_name=profile["model"], timeout_seconds=profile["timeout_seconds"],
                           num_ctx=profile["num_ctx"], num_thread=profile["num_thread"], keep_alive=profile["keep_alive"],
                           provider=profile["provider"], base_url=profile["base_url"], api_key_env=profile["api_key_env"], api_key_ref=profile.get("api_key_ref"), temperature=profile["temperature"], top_p=profile.get("top_p"))
    finally:
        end_capture(token)
    elapsed = round(time.perf_counter() - started, 3)
    generated = humaneval.extract_python_code(response)
    names = humaneval.validate_generated_code(generated)
    execution = run_in_docker(root, run_dir / "pytest-generated", generated, image=image, timeout_seconds=timeout)
    tests_ast = ast.parse(generated)
    has_assertions = sum(isinstance(node, ast.Assert) for node in ast.walk(tests_ast))
    mutation = run_mutation_testing(
        root, generated, run_dir / "mutation", image=image, timeout_seconds=timeout,
        max_mutants=3, baseline_clean=baseline.get("exit_code") == 0 and execution.get("exit_code") == 0,
        compare_baseline=True,
    )
    before_line, before_branch = _coverage(baseline)
    after_line, after_branch = _coverage(execution)
    common = _common_critic(benchmark, task, generated, execution, mutation, baseline,
                            source, reference, run_dir / "common-evaluator", quality, agent_profiles=agent_profiles)
    return {
        "status": "passed" if execution.get("exit_code") == 0 else "failed",
        "quality_status": common["status"], "common_evaluation": common,
        "relevance": common.get("semantic_score"),
        "false_diagnostic_count": len(common["critic"].get("semantic_refuted_issues") or []),
        "unsupported_diagnostic_count": len(common["critic"].get("semantic_unsupported_issues") or []),
        "generated_tests": generated,
        "test_names": names,
        "assertions": has_assertions,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "prompt_chars": len(prompt), "prompt_profile": {"role": "generator", "model": profile["model"], "max_output_tokens": profile["max_output_tokens"], "timeout_seconds": profile["timeout_seconds"], "context_truncated": prompt_meta["prompt_truncated"]},
        "llm_duration_seconds": elapsed,
        "duration_seconds": round(time.perf_counter() - total_started, 3),
        "llm_calls": 1 + common["llm_calls"], "generation_llm_calls": 1,
        "common_evaluator_llm_calls": common["llm_calls"],
        "tokens": {"prompt": int(usage.get("prompt_tokens") or 0) + common["tokens"]["prompt"],
                   "output": int(usage.get("output_tokens") or 0) + common["tokens"]["output"]},
        "execution": execution,
        **_test_pass_metrics(execution),
        "mutation": mutation,
        "line_coverage_before": before_line, "line_coverage": after_line,
        "line_coverage_delta": round(after_line - before_line, 2) if before_line is not None and after_line is not None else None,
        "branch_coverage_before": before_branch, "branch_coverage": after_branch,
        "branch_coverage_delta": round(after_branch - before_branch, 2) if before_branch is not None and after_branch is not None else None,
        "relevance_protocol": common["evaluator"],
    }


def _swe_direct(task: dict[str, Any], base: Path, fixed: Path, run_dir: Path, image: str, timeout: int, token_budget: int, quality: float, agent_profiles: dict[str, Any] | None = None) -> dict[str, Any]:
    """One-shot issue-based generation; source context comes from the buggy tree only."""
    total_started = time.perf_counter()
    issue = str(task.get("problem_statement", ""))
    context, context_files = _swe_source_context(task, base)
    prompt = (
        "Write independent pytest regression tests for this official SWE-bench issue.\n"
        "Use only the buggy revision source excerpts below and the issue statement. Do not edit production code. "
        "The evaluator will later run this exact test suite on the buggy and fixed revisions. A useful regression test "
        "should fail by assertion on the buggy revision and pass on the fixed revision. Do not assume the reference patch.\n\n"
        f"ISSUE:\n{issue[:8000]}\n\nBUGGY SOURCE CONTEXT:\n{context}\n\n"
        "Return only a Python module of pytest test_* functions with explicit assertions. No network, subprocess, filesystem changes, or patch requests."
    )
    usage, token = begin_capture()
    started = time.perf_counter()
    try:
        from tools.agent_runtime import agent_profile, configure_prompt
        direct_state = {"agent_profiles": agent_profiles or {}, "max_generation_tokens": token_budget}
        direct_profile = agent_profile("generator", direct_state)
        prompt, _ = configure_prompt(prompt, "generator", direct_profile)
        response = ask_llm(prompt, max_output_tokens=int(direct_profile["max_output_tokens"]), max_retries=0,
                           model_name=direct_profile["model"], timeout_seconds=direct_profile["timeout_seconds"],
                           num_ctx=direct_profile["num_ctx"], num_thread=direct_profile["num_thread"], keep_alive=direct_profile["keep_alive"],
                           provider=direct_profile["provider"], base_url=direct_profile["base_url"], api_key_env=direct_profile["api_key_env"], api_key_ref=direct_profile.get("api_key_ref"), temperature=direct_profile["temperature"], top_p=direct_profile.get("top_p"))
    finally:
        end_capture(token)
    elapsed = round(time.perf_counter() - started, 3)
    generated = humaneval.extract_python_code(response)
    names = humaneval.validate_generated_code(generated)
    buggy = run_in_docker(base, run_dir / "buggy", generated, image=image, timeout_seconds=timeout)
    fixed_result = run_in_docker(fixed, run_dir / "fixed", generated, image=image, timeout_seconds=timeout)
    bug_failures = {f.get("name") for f in buggy.get("test_failures", []) if f.get("outcome") in {"failure", "failed"} and f.get("name") in set(buggy.get("generated_failed_tests", []))}
    detected = sorted(bug_failures & set(fixed_result.get("generated_passed_tests", [])))
    fixed_baseline = _read_json(run_dir.parent / "reference" / "fixed" / "logs" / "execution-result.json", {}) or {}
    mutation = run_mutation_testing(fixed, generated, run_dir / "mutation", image=image, timeout_seconds=timeout,
                                    max_mutants=3, baseline_clean=fixed_result.get("exit_code") == 0,
                                    compare_baseline=True)
    buggy_line, buggy_branch = _coverage(buggy)
    fixed_line, fixed_branch = _coverage(fixed_result)
    regression_evidence = {"protocol": "same tests on buggy and gold-fixed trees; gold patch withheld",
                           "detected_regression_tests": detected, "detection_success": bool(detected)}
    common = _common_critic("swebench", task, generated, fixed_result, mutation, fixed_baseline, context,
                            "SWE-bench repository tests are immutable context; never ask to reproduce them.",
                            run_dir / "common-evaluator", quality, regression_evidence, agent_profiles)
    return {
        "status": (
            "error" if buggy.get("execution_status") in {"environment_error", "timeout", "runner_error", "collection_error"}
            or fixed_result.get("execution_status") in {"environment_error", "timeout", "runner_error", "collection_error"}
            else "regression_detected" if detected else "no_regression_detected"
        ),
        "generated_tests": generated, "test_names": names, "llm_duration_seconds": elapsed,
        "quality_status": common["status"], "common_evaluation": common,
        "relevance": common.get("semantic_score"),
        "false_diagnostic_count": len(common["critic"].get("semantic_refuted_issues") or []),
        "unsupported_diagnostic_count": len(common["critic"].get("semantic_unsupported_issues") or []),
        "duration_seconds": round(time.perf_counter() - total_started, 3),
        "llm_calls": 1 + common["llm_calls"], "generation_llm_calls": 1,
        "common_evaluator_llm_calls": common["llm_calls"],
        "tokens": {"prompt": int(usage.get("prompt_tokens") or 0) + common["tokens"]["prompt"],
                   "output": int(usage.get("output_tokens") or 0) + common["tokens"]["output"]},
        "line_coverage": (fixed_result.get("coverage") or {}).get("totals", {}).get("percent_covered"),
        "branch_coverage": (fixed_result.get("coverage") or {}).get("totals", {}).get("percent_branches_covered"),
        "line_coverage_before": buggy_line,
        "line_coverage_delta": round(fixed_line - buggy_line, 2) if fixed_line is not None and buggy_line is not None else None,
        "branch_coverage_before": buggy_branch,
        "branch_coverage_delta": round(fixed_branch - buggy_branch, 2) if fixed_branch is not None and buggy_branch is not None else None,
        "coverage_comparison_interpretable": False,
        **_test_pass_metrics(fixed_result),
        "execution": {"buggy": buggy, "fixed": fixed_result}, "mutation": mutation,
        "regression_evidence": regression_evidence,
        "source_context_files": context_files,
    }


def _multiagent(
    benchmark: str, task: dict[str, Any], project: Path, run_dir: Path, image: str,
    *, iterations: int, llm_budget: int, timeout: int, quality: float,
    generation_tokens: int,
    fixed_project: Path | None = None,
    agent_profiles: dict[str, Any] | None = None,
    tool_first_enabled: bool = True,
) -> dict[str, Any]:
    from graph.generic_workflow import build_generic_workflow

    initial = {
        "project_path": str(project), "project_name": _task_id(benchmark, task),
        "benchmark": benchmark, "mode": "multiagent-test-generation",
        "run_id": run_dir.name, "run_dir": str(run_dir), "iteration": 0,
        "max_iterations": iterations, "max_repair_attempts": max(1, iterations),
        "max_llm_calls": llm_budget, "min_quality_score": quality,
        # The pipeline Critic and the shared post-hoc evaluator must use the
        # same configured semantic gate; otherwise identical evidence can be
        # accepted by one and rejected/left uncertain by the other.
        "min_semantic_score": quality,
        "max_generation_tokens": generation_tokens,
        "max_repair_tokens": min(350, generation_tokens),
        "mutation_testing": True, "max_mutants": 3,
        "mutation_compare_baseline": True,
        "timeout_seconds": timeout, "docker_image": image,
        "agent_profiles": agent_profiles or {},
        "tool_first_enabled": tool_first_enabled,
        "task_context": _task_statement(benchmark, task), "errors": [],
    }
    if fixed_project:
        initial["benchmark_regression_project_path"] = str(fixed_project)
    before = time.perf_counter()
    state = build_generic_workflow().invoke(initial)
    elapsed = round(time.perf_counter() - before, 3)
    report = state.get("final_report", {})
    generated_path = Path(
        report.get("best_generated_tests_file") or report.get("final_test_suite")
        or state.get("generated_test_file") or run_dir / "generated_tests" / "test_generated.py"
    )
    generated = generated_path.read_text(encoding="utf-8") if generated_path.is_file() else state.get("generated_tests", "")
    tokens = {"prompt": 0, "output": 0}
    usage = report.get("llm_usage") or {}
    for call in usage.get("calls", []):
        tokens["prompt"] += int(call.get("prompt_tokens") or 0)
        tokens["output"] += int(call.get("output_tokens") or 0)
    history = state.get("iteration_history", [])
    repair_rows = [index for index, row in enumerate(history) if int(row.get("repair_attempt", 0)) > 0]
    repair_successes = 0
    for index in repair_rows:
        current = history[index]
        previous = history[index - 1] if index else {}
        if (current.get("accepted") or int(current.get("generated_failed", 0)) < int(previous.get("generated_failed", 0))
                or int(current.get("generated_passed", 0)) > int(previous.get("generated_passed", 0))
                or float(current.get("critic_score") or 0) > float(previous.get("critic_score") or 0)):
            repair_successes += 1
    execution = report.get("execution") or state.get("execution_result") or {}
    mutation = state.get("mutation_results") or {"status": "not_run"}
    if not mutation.get("incremental_mutation_score"):
        iteration_dir = run_dir / f"iteration-{max(0, int((report.get('coverage_goal') or {}).get('best_iteration') or 1) - 1)}"
        mutation = _read_json(iteration_dir / "mutation" / "mutation_results.json", mutation) or mutation
    baseline_path = (run_dir.parent / "reference" / "fixed" / "logs" / "execution-result.json"
                     if benchmark == "swebench" else run_dir / "baseline" / "logs" / "execution-result.json")
    baseline = _read_json(baseline_path, {}) or {}
    source = _solution(benchmark, task) if benchmark != "swebench" else _swe_source_context(task, project)[0]
    reference = (_agent_visible_reference(project, _reference_tests(benchmark, task)) if benchmark != "swebench"
                 else "SWE-bench repository tests are immutable context; never ask to reproduce them.")
    regression = report.get("benchmark_regression_evidence") or state.get("benchmark_regression_evidence")
    common = _common_critic(benchmark, task, generated, execution, mutation, baseline, source,
                            reference, run_dir / "common-evaluator", quality, regression, state.get("agent_profiles"))
    graph_calls = int(report.get("llm_calls", state.get("llm_calls", 0)) or 0)
    graph_tokens = tokens.copy()
    tokens = {"prompt": graph_tokens["prompt"] + common["tokens"]["prompt"],
              "output": graph_tokens["output"] + common["tokens"]["output"]}
    elapsed = round(time.perf_counter() - before, 3)
    return {
        "status": report.get("status"), "accepted": report.get("accepted"),
        "quality_status": common["status"], "common_evaluation": common,
        "generated_tests": generated, "test_count": state.get("generated_test_count"),
        "critic": report.get("critic"), "execution": execution,
        **_test_pass_metrics(execution),
        "mutation": mutation,
        "line_coverage_before": report.get("coverage_before"), "line_coverage": report.get("coverage_after"),
        "line_coverage_delta": report.get("coverage_delta_percentage_points"),
        "branch_coverage_before": report.get("branch_coverage_before"), "branch_coverage": report.get("branch_coverage_after"),
        "branch_coverage_delta": _coverage_delta(report.get("branch_coverage_before"), report.get("branch_coverage_after")),
        "coverage_comparison_interpretable": (report.get("critic") or {}).get("coverage_comparison_interpretable", True),
        "relevance": common.get("semantic_score"), "agent_critic_relevance": (report.get("critic") or {}).get("semantic_score"),
        "false_diagnostic_count": len(common["critic"].get("semantic_refuted_issues") or []),
        "unsupported_diagnostic_count": len(common["critic"].get("semantic_unsupported_issues") or []),
        "llm_calls": graph_calls + common["llm_calls"], "pipeline_llm_calls": graph_calls,
        "common_evaluator_llm_calls": common["llm_calls"], "tokens": tokens,
        "duration_seconds": elapsed, "run_error": state.get("run_error"),
        "regression_evidence": report.get("benchmark_regression_evidence") or state.get("benchmark_regression_evidence"),
        "autonomous_repair_attempts": len(repair_rows),
        "autonomous_repair_successes": repair_successes,
        "tool_first_enabled": tool_first_enabled,
        "autonomous_repair_success_rate_percent": round(100 * repair_successes / len(repair_rows), 2) if repair_rows else None,
        "stop_reason": (run_dir / "stop_reason.json").read_text(encoding="utf-8") if (run_dir / "stop_reason.json").is_file() else None,
    }


def _select(benchmark: str, tasks: list[dict[str, Any]], ids: list[str], limit: int, seed: int) -> list[dict[str, Any]]:
    by_id = {_task_id(benchmark, task): task for task in tasks}
    if ids:
        missing = sorted(set(ids) - by_id.keys())
        if missing:
            raise ValueError(f"Unknown {benchmark} task ID(s): {missing}")
        return [by_id[item] for item in ids]
    import random
    selected = list(tasks)
    random.Random(seed).shuffle(selected)
    return selected[:min(limit, len(selected))]


def _swe_prepare(task: dict[str, Any], work: Path) -> tuple[Path, Path, str]:
    repo = str(task.get("repo", ""))
    commit = str(task.get("base_commit", ""))
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or not re.fullmatch(r"[0-9a-fA-F]{7,64}", commit):
        raise ValueError("Invalid SWE-bench repository or base commit")
    patch = task.get("patch")
    if not isinstance(patch, str) or not patch.strip():
        raise ValueError("Official SWE-bench instance has no code patch; cannot establish the fixed-revision oracle")
    base, fixed = work / "buggy", work / "fixed"
    base.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", str(base)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(base), "remote", "add", "origin", f"https://github.com/{repo}.git"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(base), "fetch", "--depth", "1", "origin", commit], check=True, capture_output=True, timeout=900)
    subprocess.run(["git", "-C", str(base), "checkout", "--detach", "FETCH_HEAD"], check=True, capture_output=True)
    shutil.copytree(base, fixed, ignore=shutil.ignore_patterns(".git"))
    # The gold patch remains in memory and is applied only to the evaluator's
    # separate fixed tree after the agent-facing buggy checkout is prepared.
    applied = subprocess.run(["git", "apply", "-"], cwd=fixed, input=patch, check=False, capture_output=True, text=True, timeout=60)
    if applied.returncode:
        raise RuntimeError(f"SWE-bench gold code patch did not apply (git apply exit {applied.returncode}); oracle setup aborted.")
    return base, fixed, commit


def _swe_runner_image(task: dict[str, Any], base: Path, folder: Path, mode: str) -> tuple[str, dict[str, Any]]:
    if mode in {"official", "auto"}:
        try:
            from swebench.task.checks import expected_image
        except ImportError as error:
            official_error = f"Missing optional SWE-bench package: {error}. Install requirements-swebench.txt."
            if mode == "official":
                raise RuntimeError(official_error) from error
        else:
            from sandbox.dependency_image import build_swe_runner_image
            official = expected_image(str(task["instance_id"]))
            try:
                inspected = subprocess.run(["docker", "image", "inspect", official], capture_output=True, text=True, check=False, timeout=10)
                if inspected.returncode:
                    pulled = subprocess.run(["docker", "pull", official], capture_output=True, text=True,
                                            encoding="utf-8", errors="replace", check=False, timeout=1800)
                    (folder / "environment" / "official-image-pull.log").parent.mkdir(parents=True, exist_ok=True)
                    (folder / "environment" / "official-image-pull.log").write_text(
                        (pulled.stdout or "") + "\n" + (pulled.stderr or ""), encoding="utf-8")
                    if pulled.returncode:
                        raise RuntimeError("Official SWE-bench image pull failed: " + ((pulled.stdout or "") + (pulled.stderr or ""))[-3000:])
                runner = build_swe_runner_image(official, folder / "environment")
                return runner, {"mode": "official", "official_image": official, "runner_image": runner}
            except Exception as error:
                if mode == "official":
                    raise
                official_error = f"{type(error).__name__}: {error}"
    else:
        official_error = None

    from sandbox.dependency_image import build_project_image
    try:
        image, inferred = build_project_image(base, folder / "environment")
    except Exception as fallback_error:
        if official_error:
            raise RuntimeError(
                f"Official SWE-bench image preparation failed: {official_error}\n"
                f"Dependency-aware fallback image preparation failed: {type(fallback_error).__name__}: {fallback_error}"
            ) from fallback_error
        raise
    return image, {"mode": "generic_dependency_fallback", "runner_image": image,
                   "inferred_imports": inferred, "official_image_error": official_error}


def _error_record(error: Exception, phase: str) -> dict[str, Any]:
    return {"status": "error", "error_phase": phase,
            "error_type": type(error).__name__, "error": str(error),
            "llm_calls": 0, "tokens": {"prompt": 0, "output": 0},
            "duration_seconds": 0.0}


def _needs_execution(result: dict[str, Any], strategies: list[str]) -> bool:
    retryable = {"error", "interrupted", "ERROR", "TIMEOUT"}
    return any(
        name not in result.get("strategies", {})
        or result["strategies"][name].get("status") in retryable
        for name in strategies
    )


def _run_swe_strategy(strategy: str, task: dict[str, Any], base: Path, fixed: Path,
                      folder: Path, image: str, commit: str, args: argparse.Namespace,
                      agent_profiles: dict[str, Any] | None = None) -> dict[str, Any]:
    if strategy == "reference":
        started = time.perf_counter()
        buggy = run_in_docker(base, folder / "reference" / "buggy", "", image=image, timeout_seconds=args.timeout)
        fixed_result = run_in_docker(fixed, folder / "reference" / "fixed", "", image=image, timeout_seconds=args.timeout)
        mutation = run_mutation_testing(fixed, "", folder / "reference" / "mutation", image=image,
                                        timeout_seconds=args.timeout, max_mutants=3,
                                        baseline_clean=fixed_result.get("exit_code") == 0)
        buggy_line, buggy_branch = _coverage(buggy)
        fixed_line, fixed_branch = _coverage(fixed_result)
        status = "error" if any(item.get("execution_status") in {"environment_error", "timeout", "runner_error", "collection_error"}
                                 for item in (buggy, fixed_result)) else "executed"
        return {"status": status, "base_commit": commit, "buggy": buggy, "fixed": fixed_result,
                "mutation": mutation, **_test_pass_metrics(fixed_result, generated_only=False),
                "line_coverage": fixed_line, "line_coverage_before": buggy_line,
                "line_coverage_delta": round(fixed_line - buggy_line, 2) if fixed_line is not None and buggy_line is not None else None,
                "branch_coverage": fixed_branch, "branch_coverage_before": buggy_branch,
                "branch_coverage_delta": round(fixed_branch - buggy_branch, 2) if fixed_branch is not None and buggy_branch is not None else None,
                "coverage_comparison_interpretable": False, "llm_calls": 0,
                "tokens": {"prompt": 0, "output": 0}, "duration_seconds": round(time.perf_counter() - started, 3)}
    if strategy == "direct":
        record = _swe_direct(task, base, fixed, folder / "direct", image, args.timeout,
                             args.generation_tokens, args.min_quality, agent_profiles)
        record["base_commit"] = commit
        return record
    record = _multiagent("swebench", task, base, folder / "multiagent", image,
                         iterations=args.iterations, llm_budget=args.llm_budget, timeout=args.timeout,
                         quality=args.min_quality, generation_tokens=args.generation_tokens, fixed_project=fixed,
                         agent_profiles=agent_profiles, tool_first_enabled=args.tool_first)
    record.update({"base_commit": commit,
                   "fixed_tree_created_from": "base_commit + official code patch (patch content withheld)",
                   "test_patch_used": False, "official_swebench_resolution_score": None})
    return record


def run(args: argparse.Namespace) -> int:
    output_root = Path(args.output_dir).expanduser().resolve()
    runtime_config = {"provider": os.getenv("SMARTTEST_LLM_PROVIDER", "ollama"),
                      "base_url": os.getenv("SMARTTEST_LLM_BASE_URL", os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")),
                      "temperature": float(os.getenv("SMARTTEST_LLM_TEMPERATURE", "0")),
                      "top_p": os.getenv("SMARTTEST_LLM_TOP_P"), "num_ctx": llm_client.NUM_CTX,
                      "num_thread": llm_client.NUM_THREAD, "keep_alive": llm_client.KEEP_ALIVE,
                      "timeout_seconds": llm_client.REQUEST_TIMEOUT_SECONDS}
    agent_profiles = json.loads(Path(args.agent_config).read_text(encoding="utf-8")) if args.agent_config else {}
    if not isinstance(agent_profiles, dict):
        raise ValueError("--agent-config must contain a JSON object keyed by agent role")
    runtime_config["agent_providers"] = {role: profile.get("provider", runtime_config["provider"])
                                         for role, profile in agent_profiles.items() if isinstance(profile, dict)}
    run_dir = output_root / args.run_id if args.run_id else None
    if args.run_id and run_dir.exists():
        manifest_path = run_dir / "manifest.json"
        if not manifest_path.is_file():
            raise ValueError(f"Cannot resume: {manifest_path} is missing")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (manifest.get("benchmarks") != args.benchmarks or manifest.get("seed") != args.seed
                or manifest.get("model") != args.model or manifest.get("docker_image") != args.docker_image
                or manifest.get("strategies") != args.strategies
                or manifest.get("swe_environment", "auto") != args.swe_environment
                or manifest.get("ollama_runtime") != runtime_config
                or manifest.get("iterations") != args.iterations or manifest.get("llm_budget") != args.llm_budget
                or manifest.get("generation_token_budget") != args.generation_tokens
                or manifest.get("timeout_seconds") != args.timeout or manifest.get("quality_threshold") != args.min_quality
                or manifest.get("swe_split", "test") != args.swe_split
                or manifest.get("suite_profile", "official") != args.suite_profile
                or manifest.get("agent_profiles", {}) != agent_profiles
                or manifest.get("tool_first_enabled", True) != args.tool_first):
            raise ValueError("Resume configuration differs from the original benchmark manifest")
        run_id = args.run_id
    else:
        run_id = args.run_id or (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8])
        run_dir = output_root / run_id
        run_dir.mkdir(parents=True, exist_ok=False)
        manifest = {
            "run_id": run_id, "benchmarks": args.benchmarks, "selected_ids": {}, "swe_split": args.swe_split,
            "swe_environment": args.swe_environment,
            "protocol_version": 4,
            "shared_evaluator": "post-hoc Critique-Pertinence; same prompt/schema/evidence validator and thresholds for direct and multiagent candidates",
            "mutation_metric": "incremental source mutants killed beyond the reference suite alone",
            "seed": args.seed, "model": args.model, "docker_image": args.docker_image,
            "strategies": args.strategies,
            "ollama_runtime": runtime_config,
            "iterations": args.iterations, "llm_budget": args.llm_budget,
            "generation_token_budget": args.generation_tokens,
            "suite_profile": args.suite_profile,
            "agent_profiles": agent_profiles,
            "tool_first_enabled": args.tool_first,
            "timeout_seconds": args.timeout, "quality_threshold": args.min_quality,
            "created_at": datetime.now(UTC).isoformat(),
            "protocol": "same official task IDs and agent-visible partial suite; reference vs one-shot direct vs LangGraph; all candidates receive the same post-hoc Critique-Pertinence evaluator at the configured quality threshold; evaluator-only holdout is a partition of public official checks and is not an independent private oracle; metrics are not official benchmark scores",
        }
    os.environ["OLLAMA_MODEL"] = args.model
    # llm_client reads its model at import time; synchronize both strategies.
    llm_client.MODEL_NAME = args.model
    overall = {"run_id": run_id, "benchmark_metrics_type": "adapted test-generation protocol; not official benchmark score", "tasks": []}
    names = ("humaneval", "mbpp", "swebench") if args.benchmarks == "all" else (args.benchmarks,)
    for benchmark in names:
        tasks, fingerprint = _load(benchmark, args.swe_split)
        selected = _select(benchmark, tasks, args.task_id, args.limit, args.seed)
        prior_ids = manifest.get("selected_ids", {}).get(benchmark)
        selected_ids = [_task_id(benchmark, task) for task in selected]
        if args.run_id and prior_ids is not None and prior_ids != selected_ids:
            raise ValueError(f"Resume task selection differs for {benchmark}: {prior_ids} != {selected_ids}")
        manifest["selected_ids"][benchmark] = selected_ids
        manifest.setdefault("dataset_fingerprints", {})[benchmark] = fingerprint
        (run_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        for task in selected:
            task_id = _task_id(benchmark, task)
            folder = run_dir / benchmark / _safe_id(task_id)
            folder.mkdir(parents=True, exist_ok=True)
            result_path = folder / "task_results.json"
            result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.is_file() else {
                "benchmark": benchmark, "task_id": task_id, "dataset_fingerprint": fingerprint,
                "strategies": {},
            }
            if benchmark != "swebench":
                image = DEFAULT_IMAGE if args.docker_image == "auto" else args.docker_image
                source, reference = _solution(benchmark, task), _reference_tests(benchmark, task)
                holdout_reference = ""
                suite_split = {"profile": "official", "initial_checks": None, "holdout_checks": 0}
                if args.suite_profile == "partial":
                    reference, holdout_reference, suite_split = _partial_reference_split(benchmark, task, args.seed)
                suite_split["independence_claim"] = (
                    "Agent-hidden partition of the public official checks; not a private or statistically independent oracle, "
                    "and may be known from model pretraining."
                )
                suite_split["agent_visible_reference_sha256"] = hashlib.sha256(reference.encode("utf-8")).hexdigest()
                suite_split["evaluator_holdout_sha256"] = hashlib.sha256(holdout_reference.encode("utf-8")).hexdigest() if holdout_reference else None
                result["reference_suite_split"] = suite_split
                result["reference_tests_sha256"] = hashlib.sha256(reference.encode("utf-8")).hexdigest()
                result["holdout_tests_sha256"] = hashlib.sha256(holdout_reference.encode("utf-8")).hexdigest() if holdout_reference else None
                for strategy in args.strategies:
                    if strategy in result["strategies"] and result["strategies"][strategy].get("status") not in {"error", "interrupted", "ERROR", "TIMEOUT"}:
                        continue
                    project = folder / strategy / "project"
                    project.mkdir(parents=True, exist_ok=True)
                    if not (project / "solution.py").exists():
                        _write_case(project, source, reference)
                    result["source_sha256"] = hashlib.sha256(source.encode("utf-8")).hexdigest()
                    result["reference_tests_sha256"] = hashlib.sha256(reference.encode("utf-8")).hexdigest()
                    started = time.perf_counter()
                    try:
                        if strategy == "reference":
                            execution = run_in_docker(project, folder / strategy / "pytest", "", image=image, timeout_seconds=args.timeout)
                            mutation = run_mutation_testing(project, "", folder / strategy / "mutation", image=image,
                                                            timeout_seconds=args.timeout, max_mutants=3,
                                                            baseline_clean=execution.get("exit_code") == 0)
                            base_line, base_branch = _coverage(execution)
                            reference_status = "error" if execution.get("execution_status") in {"environment_error", "timeout", "runner_error", "collection_error"} else "passed" if execution.get("exit_code") == 0 else "failed"
                            record = {"status": reference_status, "execution": execution,
                                      "mutation": mutation,
                                      **_test_pass_metrics(execution, generated_only=False),
                                      "line_coverage_before": base_line, "line_coverage_delta": 0.0,
                                      "branch_coverage_before": base_branch, "branch_coverage_delta": 0.0,
                                      "coverage_comparison_interpretable": True,
                                      "line_coverage": (execution.get("coverage") or {}).get("totals", {}).get("percent_covered"),
                                      "branch_coverage": (execution.get("coverage") or {}).get("totals", {}).get("percent_branches_covered"),
                                      "llm_calls": 0, "tokens": {"prompt": 0, "output": 0}, "duration_seconds": round(time.perf_counter()-started, 3)}
                        elif strategy == "direct":
                            reference_execution = (result.get("strategies", {}).get("reference") or {}).get("execution")
                            record = _direct(benchmark, task, project, folder / strategy, image, args.timeout,
                                             args.generation_tokens, args.min_quality, baseline_execution=reference_execution,
                                             agent_profiles=agent_profiles, visible_reference_tests=reference)
                        else:
                            record = _multiagent(benchmark, task, project, folder / strategy / "graph", image,
                                                 iterations=args.iterations, llm_budget=args.llm_budget, timeout=args.timeout,
                                                 quality=args.min_quality, generation_tokens=args.generation_tokens,
                                                 agent_profiles=agent_profiles, tool_first_enabled=args.tool_first)
                    except Exception as error:  # noqa: BLE001 - persist per-strategy errors and continue the corpus.
                        record = _error_record(error, "strategy_execution")
                    record["duration_seconds"] = round(time.perf_counter() - started, 3)
                    if strategy != "reference" and holdout_reference:
                        prompt_root = folder / strategy if strategy == "direct" else folder / strategy / "graph"
                        record["holdout_visibility_audit"] = _holdout_prompt_overlap(holdout_reference, prompt_root)
                    if holdout_reference and strategy != "reference" and record.get("generated_tests"):
                        holdout_project = folder / "evaluator_holdout" / strategy / "project"
                        _write_case(holdout_project, source, holdout_reference)
                        holdout_execution = run_in_docker(
                            holdout_project, folder / "evaluator_holdout" / strategy / "pytest",
                            record["generated_tests"], image=image, timeout_seconds=args.timeout,
                        )
                        record["evaluator_holdout"] = {
                            "hidden_reference_checks": suite_split["holdout_checks"],
                            "passed": holdout_execution.get("exit_code") == 0,
                            "execution": holdout_execution,
                            "agent_visible": False,
                        }
                    elif holdout_reference and strategy == "reference":
                        holdout_project = folder / "evaluator_holdout" / "reference" / "project"
                        _write_case(holdout_project, source, holdout_reference)
                        holdout_execution = run_in_docker(holdout_project, folder / "evaluator_holdout" / "reference" / "pytest", "", image=image, timeout_seconds=args.timeout)
                        record["evaluator_holdout"] = {"hidden_reference_checks": suite_split["holdout_checks"], "passed": holdout_execution.get("exit_code") == 0, "execution": holdout_execution, "agent_visible": False}
                    result["strategies"][strategy] = record
                    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                    print(f"{benchmark}/{task_id} {strategy}: {record.get('status')}", flush=True)
            else:
                if _needs_execution(result, args.strategies):
                    work = folder / "swe-oracle"
                    preparation_started = time.perf_counter()
                    try:
                        base, fixed, commit = _swe_prepare(task, work)
                        image, environment = (
                            _swe_runner_image(task, base, folder, args.swe_environment)
                            if args.docker_image == "auto"
                            else (args.docker_image, {"mode": "user_supplied", "runner_image": args.docker_image})
                        )
                    except Exception as error:  # noqa: BLE001 - persist environment failures instead of aborting the run.
                        for strategy in args.strategies:
                            if strategy in result["strategies"] and result["strategies"][strategy].get("status") not in {"error", "interrupted", "ERROR", "TIMEOUT"}:
                                continue
                            result["strategies"][strategy] = _error_record(error, "environment_preparation")
                            result["strategies"][strategy]["duration_seconds"] = round(time.perf_counter() - preparation_started, 3)
                            result["strategies"][strategy]["environment"] = {"mode": args.swe_environment}
                            result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                            print(f"swebench/{task_id} {strategy}: error (environment preparation)", flush=True)
                        overall["tasks"].append(result)
                        shutil.rmtree(work, ignore_errors=True)
                        continue
                    try:
                        for strategy in args.strategies:
                            if strategy in result["strategies"] and result["strategies"][strategy].get("status") not in {"error", "interrupted", "ERROR", "TIMEOUT"}:
                                continue
                            started = time.perf_counter()
                            try:
                                record = _run_swe_strategy(strategy, task, base, fixed, folder, image, commit, args, agent_profiles)
                            except Exception as error:  # noqa: BLE001 - keep later strategies/tasks runnable.
                                record = _error_record(error, "strategy_execution")
                            record["duration_seconds"] = round(time.perf_counter() - started, 3)
                            record["environment"] = environment
                            result["strategies"][strategy] = record
                            result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                            print(f"swebench/{task_id} {strategy}: {record.get('status')}", flush=True)
                    finally:
                        # Remove the private evaluator worktrees even after a
                        # Docker/model failure. Only generated tests and proof
                        # summaries remain in the experiment artifacts.
                        shutil.rmtree(work, ignore_errors=True)
            overall["tasks"].append(result)
    manifest["finished_at"] = datetime.now(UTC).isoformat()
    errors = [
        (task["benchmark"], task["task_id"], name)
        for task in overall["tasks"] for name, item in task.get("strategies", {}).items()
        if item.get("status") in {"error", "interrupted", "ERROR", "TIMEOUT"}
    ]
    manifest["status"] = "partial_or_failed" if errors else "completed"
    manifest["errors"] = errors
    (run_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_reports(run_dir, overall)
    print(json.dumps({"run_id": run_id, "run_dir": str(run_dir), "tasks": len(overall["tasks"]), "status": manifest["status"]}, indent=2))
    return 1 if errors else 0


def _write_reports(run_dir: Path, overall: dict[str, Any]) -> None:
    (run_dir / "benchmark_results.json").write_text(json.dumps(overall, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    lines = [
        "# Comparative benchmark protocol: test generation", "",
        "> These are adapted test-generation metrics, not official HumanEval pass@k, MBPP scores, or SWE-bench resolution scores. False diagnostics count claims deterministically refuted by source/JUnit/oracle evidence; unsupported claims are reported separately and are not automatically called false. Mutation results prefer the incremental score: mutants killed by generated tests when the reference suite alone survives. SWE-bench coverage deltas cross source revisions and are descriptive only.",
        "> The partial-profile holdout is evaluator-only and exact prompt exposure is audited, but its checks come from the public official suite; it is not a private or statistically independent oracle and cannot rule out model-pretraining leakage.", "",
        "## Aggregate by benchmark and strategy", "",
        "| Benchmark | Strategy | Tasks | Pytest pass % | Holdout pass % | Common evaluator | Line % (mean Δ) | Branch % (mean Δ) | Incremental mutation % | Bug detection % | Relevance | Refuted / unsupported claims | Repairs/success | LLM calls | Tokens in/out | Duration s |",
        "|---|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for benchmark in sorted({task["benchmark"] for task in overall["tasks"]}):
        tasks = [task for task in overall["tasks"] if task["benchmark"] == benchmark]
        strategies = sorted({name for task in tasks for name in task.get("strategies", {})})
        for strategy in strategies:
            rows = [task["strategies"][strategy] for task in tasks if strategy in task.get("strategies", {})]
            mutations = [row.get("mutation", {}).get("incremental_mutation_score", row.get("mutation", {}).get("mutation_score")) for row in rows if isinstance(row.get("mutation"), dict)]
            regressions = [row.get("regression_evidence", {}).get("detection_success") for row in rows if row.get("regression_evidence")]
            token_in = sum(int((row.get("tokens") or {}).get("prompt") or 0) for row in rows)
            token_out = sum(int((row.get("tokens") or {}).get("output") or 0) for row in rows)
            repairs = sum(int(row.get("autonomous_repair_attempts") or 0) for row in rows)
            repair_successes = sum(int(row.get("autonomous_repair_successes") or 0) for row in rows)
            evaluated = [row for row in rows if row.get("quality_status") is not None]
            accepted_rate = round(100 * sum(row.get("quality_status") == "accepted" for row in evaluated) / len(evaluated), 2) if evaluated else "n/a"
            holdouts = [row["evaluator_holdout"]["passed"] for row in rows if isinstance(row.get("evaluator_holdout"), dict) and isinstance(row["evaluator_holdout"].get("passed"), bool)]
            holdout_rate = round(100 * sum(holdouts) / len(holdouts), 2) if holdouts else "n/a"
            lines.append(f"| {benchmark} | {strategy} | {len(rows)} | {_mean([row.get('test_success_rate_percent') for row in rows])} | {holdout_rate} | {accepted_rate} | {_mean([row.get('line_coverage') for row in rows])} ({_mean([row.get('line_coverage_delta') for row in rows])}) | {_mean([row.get('branch_coverage') for row in rows])} ({_mean([row.get('branch_coverage_delta') for row in rows])}) | {_mean(mutations)} | {round(100*sum(bool(x) for x in regressions)/len(regressions),2) if regressions else 'n/a'} | {_mean([row.get('relevance', (row.get('critic') or {}).get('semantic_score')) for row in rows])} | {sum(int(row.get('false_diagnostic_count') or 0) for row in rows)} / {sum(int(row.get('unsupported_diagnostic_count') or 0) for row in rows)} | {repairs}/{repair_successes} | {sum(int(row.get('llm_calls') or 0) for row in rows)} | {token_in}/{token_out} | {sum(float(row.get('duration_seconds') or 0) for row in rows):.2f} |")
    lines.extend(["", "## Results by task", "", "| Benchmark/task | Strategy | Pipeline status | Common evaluator | Test pass % | Holdout | Line % (Δ) | Branch % (Δ) | Incremental mutation % | Bug detected | Relevance | Refuted / unsupported | Repairs/success | LLM calls | Tokens in/out | Duration s |", "|---|---|---|---|---:|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|"])
    for task in overall["tasks"]:
        for strategy, value in task.get("strategies", {}).items():
            mutation = value.get("mutation") or {}
            regression = value.get("regression_evidence") or {}
            tokens = value.get("tokens") or {}
            holdout = (value.get("evaluator_holdout") or {}).get("passed", "n/a")
            lines.append(f"| {task['benchmark']}/{task['task_id']} | {strategy} | {value.get('status')} | {value.get('quality_status', 'n/a')} | {value.get('test_success_rate_percent')} | {holdout} | {value.get('line_coverage')} ({value.get('line_coverage_delta')}) | {value.get('branch_coverage')} ({value.get('branch_coverage_delta')}) | {mutation.get('incremental_mutation_score', mutation.get('mutation_score'))} | {regression.get('detection_success', 'n/a')} | {value.get('relevance', (value.get('critic') or {}).get('semantic_score', (value.get('critic') or {}).get('score')))} | {value.get('false_diagnostic_count', 0)} / {value.get('unsupported_diagnostic_count', 0)} | {value.get('autonomous_repair_attempts', 0)}/{value.get('autonomous_repair_successes', 0)} | {value.get('llm_calls')} | {tokens.get('prompt')}/{tokens.get('output')} | {value.get('duration_seconds')} |")
    (run_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmarks", choices=("humaneval", "mbpp", "swebench", "all"), default="all")
    parser.add_argument("--task-id", action="append", default=[], help="Exact official task/instance ID; repeat for multiple. IDs must belong to selected benchmark(s).")
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--strategies", nargs="+", choices=STRATEGIES, default=list(STRATEGIES))
    parser.add_argument("--baseline-only", action="store_true", help="Compatibility option: run only reference suites without LLM calls.")
    parser.add_argument("--model", default=os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b"))
    parser.add_argument("--suite-profile", choices=("official", "partial"), default="official",
                        help="official retains full public reference checks; partial reserves a deterministic evaluator-only holdout for HumanEval/MBPP.")
    parser.add_argument("--agent-config", help="JSON map of per-role settings (model, timeout_seconds, num_ctx, max_output_tokens, prompt_suffix/file and context limits).")
    parser.add_argument("--docker-image", default="auto", help="auto selects the official SWE-bench environment image or a dependency-aware fallback; HumanEval/MBPP use the base runner image.")
    parser.add_argument("--swe-environment", choices=("auto", "official", "project"), default="auto",
                        help="Prefer/pull the official per-instance SWE-bench image (auto falls back to dependency-aware build).")
    parser.add_argument("--swe-split", default="test", help="Official SWE-bench split (default: test).")
    parser.add_argument("--iterations", type=int, default=2, help="Maximum graph iterations; with 2, evidence-backed repairs can be attempted.")
    parser.add_argument("--tool-first", action=argparse.BooleanOptionalAction, default=True,
                        help="Enable deterministic Tool-First planning (use --no-tool-first for the controlled Analyst ablation).")
    parser.add_argument("--llm-budget", type=int, default=6)
    parser.add_argument("--generation-tokens", type=int, default=600)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--min-quality", type=float, default=70)
    parser.add_argument("--output-dir", default=_default_output_dir())
    parser.add_argument("--run-id", help="Resume an existing manifest run. All protocol settings must match.")
    args = parser.parse_args()
    if args.baseline_only:
        args.strategies = ["reference"]
    args.strategies = [strategy for strategy in STRATEGIES if strategy in args.strategies]
    if args.limit < 1 or args.iterations < 1 or args.llm_budget < 1 or args.timeout < 1 or args.generation_tokens < 64:
        parser.error("limit, iterations, llm-budget and timeout must be positive; generation-tokens must be at least 64")
    if args.benchmarks == "all" and args.task_id:
        parser.error("--task-id can be used with one selected benchmark, not --benchmarks all")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
