import argparse
import ast
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

from agents.generic_pipeline import critic_node
from experiments import benchmark_pipeline, generic_mutation
from experiments.coverage_pilot import _rank_screened
from graph.generic_workflow import _retry_or_finish
from sandbox.dependency_image import _python_version, _system_dependencies


def test_humaneval_and_mbpp_task_selection_is_seeded_and_id_based():
    tasks = [{"task_id": value} for value in range(10)]
    first = benchmark_pipeline._select("mbpp", tasks, [], 4, 12)
    second = benchmark_pipeline._select("mbpp", tasks, [], 4, 12)
    assert [item["task_id"] for item in first] == [item["task_id"] for item in second]
    assert benchmark_pipeline._select("humaneval", tasks, ["3", "1"], 9, 1) == [tasks[3], tasks[1]]


def test_cross_benchmark_selection_file_resolves_ids_per_adapter():
    from argparse import Namespace
    args = Namespace(selection={"humaneval": ["HumanEval/127"], "mbpp": [16], "swebench": ["django__django-13551"]}, task_id=[])
    assert benchmark_pipeline._selected_ids(args, "humaneval") == ["HumanEval/127"]
    assert benchmark_pipeline._selected_ids(args, "mbpp") == ["16"]
    assert benchmark_pipeline._selected_ids(args, "swebench") == ["django__django-13551"]


def test_usage_aggregates_provider_retries_separately_from_llm_calls(tmp_path):
    path = tmp_path / "llm_calls.json"
    path.write_text(json.dumps({"calls": [{"prompt_tokens": 10, "output_tokens": 4, "provider_retries": 2, "provider_retry_wait_seconds": 3.5}]}))
    usage = benchmark_pipeline._usage(path)
    assert usage["calls"] == 1 and usage["prompt"] == 10 and usage["output"] == 4
    assert usage["provider_retries"] == 2 and usage["provider_retry_wait_seconds"] == 3.5
    assert usage["provider_attempts"] == 3  # first send plus two retries in the archived call row


def test_coverage_delta_includes_branch_metric_when_both_measurements_exist():
    assert benchmark_pipeline._coverage_delta(50, 100) == 50
    assert benchmark_pipeline._coverage_delta(None, 100) is None


def test_coverage_metrics_do_not_mislabel_coveragepy_combined_ratio_as_lines():
    execution = {"coverage": {"totals": {
        "covered_lines": 5, "num_statements": 6,
        "percent_statements_covered": 83.3333, "percent_branches_covered": 50,
        "percent_covered": 75,
    }}}
    assert benchmark_pipeline._coverage(execution) == (83.3333, 50)
    assert benchmark_pipeline._coverage_details(execution) == {"line": 83.3333, "branch": 50, "combined": 75}


def test_mutation_metrics_expose_denominators_and_no_incremental_rate_when_empty():
    result = benchmark_pipeline._mutation_metrics({
        "mutation_score": 100, "killed": 3, "mutants_executed": 3,
        "incremental_mutation_score": None, "incremental_killed": 0,
        "incremental_mutants_executed": 0, "baseline_already_killed": 3,
    })
    assert result["global_score"] == 100 and result["global_killed"] == 3 and result["global_denominator"] == 3
    assert result["incremental_score"] is None and result["incremental_comparable"] is False
    assert result["baseline_already_killed"] == 3


def test_multiagent_docker_duration_includes_each_candidate_attempt_once(tmp_path):
    first = tmp_path / "iteration-0" / "logs" / "execution-result.json"
    repaired = tmp_path / "iteration-0-repair-1" / "logs" / "execution-result.json"
    mutation_run = tmp_path / "iteration-0" / "mutation" / "mutants" / "M001" / "candidate" / "logs" / "execution-result.json"
    for path, duration in ((first, 14.457), (repaired, 14.684), (mutation_run, 50.0)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"duration_seconds": duration}), encoding="utf-8")
    total = benchmark_pipeline._multiagent_docker_duration(
        tmp_path, {"duration_seconds": 14.684}, {"duration_seconds": 13.081})
    assert total == 42.222  # baseline plus both regular pytest attempts; mutant containers stay in mutation duration


def test_direct_syntax_error_keeps_generation_call_and_raw_response(tmp_path, monkeypatch):
    from tools import agent_runtime
    monkeypatch.setattr(agent_runtime, "agent_profile", lambda *_: {
        "max_output_tokens": 750, "model": "model-test", "timeout_seconds": 5,
        "num_ctx": 2048, "num_thread": 1, "keep_alive": "1m", "provider": "openai-compatible",
        "base_url": "https://llm.invalid/v1", "api_key_env": "TEST_KEY", "api_key_ref": None,
        "temperature": 0, "top_p": None,
    })
    monkeypatch.setattr(agent_runtime, "configure_prompt", lambda prompt, *_: (prompt, {"prompt_truncated": False}))
    monkeypatch.setattr(benchmark_pipeline, "ask_llm", lambda *_args, **_kwargs: "def test_broken(:\n    assert True")
    docker_calls = []
    monkeypatch.setattr(benchmark_pipeline, "run_in_docker", lambda *_args, **_kwargs: docker_calls.append("unexpected"))
    task = {"task_id": 16, "prompt": "test", "code": "def f(): return 1", "test_imports": [], "test_list": ["assert f() == 1"]}
    result = benchmark_pipeline._direct("mbpp", task, tmp_path / "project", tmp_path / "direct", "unused", 10, 750, 70,
                                        baseline_execution={"exit_code": 0, "execution_status": "passed", "coverage": {"totals": {}}})
    assert result["status"] == "error" and result["error_phase"] == "generation_syntax"
    assert result["llm_calls"] == 1 and result["generation_llm_calls"] == 1
    assert "def test_broken" in (tmp_path / "direct" / "generation_response_attempt-01.txt").read_text()
    call = json.loads((tmp_path / "direct" / "llm_calls.json").read_text())["calls"][0]
    assert call["agent"] == "generator" and call["outcome"] == "completed" and call["effective_output_tokens"] == 750
    assert call["error_type"] is None
    assert docker_calls == []


def test_common_critic_uncertain_has_no_comparable_global_score(tmp_path, monkeypatch):
    response = {"score": 100, "heuristic_score": 100, "semantic_score": None, "accepted": False,
                "assessment_status": "uncertain", "critic_schema_error": "provider error"}
    monkeypatch.setattr("agents.generic_pipeline.critic_node", lambda _state: {"critic_result": response})
    result = benchmark_pipeline._common_critic("mbpp", {"task_id": 453}, "def test_x(): pass",
                                              {"execution_status": "passed", "collected": 1,
                                               "generated_passed": 1, "generated_failed": 0},
                                              {}, {}, "", "", tmp_path / "eval", 70)
    assert result["technical_score"] == 100
    assert result["semantic_score"] is None and result["global_score"] is None and result["score"] is None
    assert result["critic"]["reported_score"] == 100 and result["critic"]["score"] is None


def test_partial_mbpp_suite_is_deterministic_and_hides_holdout():
    task = {"task_id": 455, "prompt": "number", "code": "def f(x): return x", "test_imports": [],
            "test_list": ["assert f(1) == 1", "assert f(2) == 2", "assert f(3) == 3"]}
    initial, holdout, meta = benchmark_pipeline._partial_reference_split("mbpp", task, 17)
    again = benchmark_pipeline._partial_reference_split("mbpp", task, 17)
    assert (initial, holdout, meta) == again
    assert meta["initial_checks"] == 2 and meta["holdout_checks"] == 1
    assert initial.count("assert ") == 2 and holdout.count("assert ") == 1
    assert set(line for line in initial.splitlines() if line.strip().startswith("assert")) .isdisjoint(
        line for line in holdout.splitlines() if line.strip().startswith("assert")
    )


def test_partial_humaneval_suite_splits_assertions_and_preserves_official_fallback():
    task = {"task_id": "HumanEval/61", "entry_point": "f", "prompt": "def f(x):\n    pass\n",
            "canonical_solution": "    return x\n", "test": "def check(candidate):\n    assert candidate(1) == 1\n    assert candidate(2) == 2\n    assert candidate(3) == 3\n"}
    initial, holdout, meta = benchmark_pipeline._partial_reference_split("humaneval", task, 5)
    assert meta["initial_checks"] == 2 and meta["holdout_checks"] == 1
    assert "check_initial" in initial and "check_holdout" in holdout
    assert len([node for node in ast.walk(ast.parse(initial)) if isinstance(node, ast.Assert)]) == 2
    assert len([node for node in ast.walk(ast.parse(holdout)) if isinstance(node, ast.Assert)]) == 1
    task["test"] = "def check(candidate):\n    assert candidate(1) == 1\n"
    visible, hidden, fallback = benchmark_pipeline._partial_reference_split("humaneval", task, 5)
    assert visible == benchmark_pipeline._reference_tests("humaneval", task)
    assert hidden == "" and fallback["fallback"] == "fewer_than_two_reference_checks"


def test_agent_reference_reader_cannot_fall_back_to_full_suite_when_partial_suite_exists(tmp_path):
    partial = tmp_path / "tests" / "test_reference.py"
    partial.parent.mkdir()
    partial.write_text("def test_visible(): assert f(1) == 1\n", encoding="utf-8")
    assert "visible" in benchmark_pipeline._agent_visible_reference(tmp_path, "def test_holdout(): assert f(9) == 9")
    assert "holdout" not in benchmark_pipeline._agent_visible_reference(tmp_path, "def test_holdout(): assert f(9) == 9")


def test_holdout_prompt_audit_detects_exact_hidden_assertion_exposure(tmp_path):
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "generator.txt").write_text("Check candidate(9) == 81", encoding="utf-8")
    result = benchmark_pipeline._holdout_prompt_overlap("def test_holdout():\n    assert candidate(9) == 81\n", prompts)
    assert result["checked"] is True
    assert result["overlapping_assertions"] == [{"expression_index": 0, "prompt_file": "generator.txt"}]


def test_swe_issue_context_excludes_gold_patch():
    issue = {"instance_id": "owner__repo-12", "problem_statement": "Fix parsing", "patch": "GOLD SECRET", "test_patch": "TEST SECRET"}
    context = benchmark_pipeline._task_statement("swebench", issue)
    assert "Fix parsing" in context
    assert "SECRET" not in context
    assert "patch" not in json.dumps(benchmark_pipeline.swebench.public_instance(issue)).lower()


def test_swe_oracle_applies_code_patch_only_to_private_fixed_tree(tmp_path, monkeypatch):
    repository = tmp_path / "upstream"
    repository.mkdir()
    subprocess.run(["git", "init", str(repository)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.name", "Benchmark Test"], check=True)
    source_file = repository / "service.py"
    source_file.write_text("def value(): return 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repository), "add", "service.py"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-m", "buggy"], check=True, capture_output=True)
    base_commit = subprocess.run(["git", "-C", str(repository), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    source_file.write_text("def value(): return 2\n", encoding="utf-8")
    patch_text = subprocess.run(["git", "-C", str(repository), "diff"], check=True, capture_output=True, text=True).stdout
    real_run = subprocess.run

    def local_remote(command, *args, **kwargs):
        command = list(command)
        if len(command) >= 6 and command[:2] == ["git", "-C"] and command[3:6] == ["remote", "add", "origin"]:
            command[-1] = str(repository)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(benchmark_pipeline.subprocess, "run", local_remote)
    work = tmp_path / "oracle"
    base, fixed, _ = benchmark_pipeline._swe_prepare(
        {"repo": "owner/repo", "base_commit": base_commit, "patch": patch_text}, work,
    )
    assert (base / "service.py").read_text(encoding="utf-8") == "def value(): return 1\n"
    assert (fixed / "service.py").read_text(encoding="utf-8") == "def value(): return 2\n"
    assert not (work / ".evaluator-gold.patch").exists()


def test_swe_regression_evidence_is_positive_not_a_generated_test_failure(tmp_path, monkeypatch):
    project = tmp_path / "buggy"
    fixed = tmp_path / "fixed"
    project.mkdir()
    fixed.mkdir()
    calls = []

    def fake_run(root, *_args, **_kwargs):
        calls.append(Path(root))
        common = {
            "output": "", "timed_out": False, "collected": 1,
            "passed": 1, "failed": 0, "errors": 0, "skipped": 0,
            "coverage": {"totals": {"percent_covered": 100, "percent_branches_covered": 100}, "files": {}},
            "test_failures": [], "generated_passed_tests": [], "generated_failed_tests": [],
        }
        if Path(root) == project:
            return common | {"exit_code": 1, "failed": 1,
                             "test_failures": [{"outcome": "failure", "name": "test_regression", "detail": "AssertionError"}],
                             "generated_failed_tests": ["test_regression"]}
        return common | {"exit_code": 0, "generated_passed_tests": ["test_regression"]}

    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", fake_run)
    result = __import__("agents.generic_pipeline", fromlist=["execute_node"]).execute_node({
        "project_path": str(project), "benchmark_regression_project_path": str(fixed),
        "run_dir": str(tmp_path / "run"), "generated_tests": "def test_regression():\n    assert True\n",
        "timeout_seconds": 5, "docker_image": "test",
    })
    assert calls == [project, fixed]
    assert result["benchmark_regression_evidence"]["detection_success"] is True
    assert result["benchmark_regression_evidence"]["detected_regression_tests"] == ["test_regression"]
    assert result["regression_detection_missing"] is False
    assert result["execution_result"]["exit_code"] == 0


def test_swe_missing_regression_signal_routes_to_repair(tmp_path):
    state = {
        "regression_detection_missing": True, "actionable_generator_targets": [],
        "critic_repair_targets": [], "execution_result": {"execution_status": "passed"},
        "llm_calls": 0, "max_llm_calls": 6, "repair_attempt": 0,
        "max_repair_attempts": 1, "iteration": 0, "max_iterations": 2,
        "run_dir": str(tmp_path),
    }
    assert _retry_or_finish(state) == "repair"


def test_swe_oracle_prevents_critic_from_repairing_a_confirmed_regression_test(tmp_path, monkeypatch):
    test_source = "def test_regression():\n    assert add(2, 3) == 5\n"
    response = {
        "score": 85,
        "dimensions": {"contract": 25, "assertions": 25, "edge_cases": 20, "independence": 15},
        "issues": [{
            "test_name": "test_regression", "severity": "critical", "category": "test_defect",
            "evidence": "assert add(2, 3) == 5",
            "reason": "This assertion should be removed.",
            "suggestion": "Delete the regression test.",
        }],
    }
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: json.dumps(response))
    result = critic_node({
        "run_dir": str(tmp_path), "iteration": 0, "generated_tests": test_source,
        "source_context": "def add(a, b):\n    return a + b\n",
        "execution_result": {
            "execution_status": "passed", "exit_code": 0, "generated_passed": 1,
            "generated_failed": 0, "generated_passed_tests": ["test_regression"],
            "generated_failed_tests": [], "coverage": {"totals": {}},
        },
        "benchmark_regression_evidence": {
            "detection_success": True, "detected_regression_tests": ["test_regression"],
        },
        "coverage_available": False, "llm_calls": 0, "max_llm_calls": 6,
    })
    assert result["critic_repair_targets"] == []
    assert result["accepted"] is True


def test_mutation_score_counts_only_incremental_kills(tmp_path, monkeypatch):
    project = tmp_path / "source"
    project.mkdir()
    (project / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    calls = []

    def fake_run(_project, run_dir, _tests, **_kwargs):
        calls.append(Path(run_dir).name)
        if Path(run_dir).name == "baseline":
            return {"exit_code": 0, "execution_status": "passed", "collected": 1,
                    "errors": 0, "generated_failed_tests": []}
        return {"exit_code": 1, "execution_status": "completed_with_failures", "collected": 1,
                "errors": 0, "generated_failed_tests": ["test_add"], "failure_details": "assertion"}

    monkeypatch.setattr(generic_mutation, "run_in_docker", fake_run)
    result = generic_mutation.run_mutation_testing(
        project, "def test_add(): assert add(2, 3) == 5", tmp_path / "mutation",
        image="test", max_mutants=1, compare_baseline=True,
    )
    assert calls == ["baseline", "candidate"]
    assert result["incremental_mutants_executed"] == 1
    assert result["incremental_killed"] == 1
    assert result["incremental_mutation_score"] == 100


def test_diverse_mutant_sampling_covers_classes_deterministically():
    rows = [{"file": "m.py", "target": ("Add", 1, "operator")},
            {"file": "m.py", "target": ("Sub", 2, "operator")},
            {"file": "m.py", "target": ("Lt", 3, "compare:0")},
            {"file": "m.py", "target": ("Constant", 4, "literal")}]
    first = generic_mutation._diverse_mutant_sample(rows, 3, seed=4)
    second = generic_mutation._diverse_mutant_sample(rows, 3, seed=4)
    assert first == second
    assert {row["target"][2].split(":")[0] for row in first} == {"operator", "compare", "literal"}


def test_agent_profiles_are_independent_and_prompt_is_bounded(monkeypatch):
    from tools.agent_runtime import agent_profile, configure_prompt

    state = {"agent_profiles": {"critic": {"model": "qwen2.5-coder:3b", "max_output_tokens": 90,
                                              "provider": "openai-compatible", "base_url": "https://llm.example/v1",
                                              "api_key_env": "TEST_LLM_KEY", "temperature": 0.2,
                                              "max_prompt_chars": 1200, "prompt_suffix": "cite evidence"}}}
    profile = agent_profile("critic", state)
    prompt, metadata = configure_prompt("Start instructions. " + "x" * 3000 + " End JSON schema.", "critic", profile)
    assert profile["model"] == "qwen2.5-coder:3b" and profile["max_output_tokens"] == 90
    assert (profile["provider"], profile["base_url"], profile["api_key_env"], profile["temperature"]) == (
        "openai-compatible", "https://llm.example/v1", "TEST_LLM_KEY", 0.2)
    assert len(prompt) <= 1200 and metadata["prompt_truncated"] is True
    assert prompt.startswith("Start instructions") and "End JSON schema" in prompt
    monkeypatch.setenv("SMARTTEST_AGENT_ANALYST_MAX_OUTPUT_TOKENS", "77")
    assert agent_profile("analyst", {})["max_output_tokens"] == 77


def test_coverage_pilot_only_selects_passed_instances_with_measurable_gaps():
    rows = [
        {"task_id": "full", "status": "passed", "line_coverage": 100, "branch_coverage": 100},
        {"task_id": "line-gap", "status": "passed", "line_coverage": 75, "branch_coverage": 100},
        {"task_id": "branch-gap", "status": "passed", "line_coverage": 95, "branch_coverage": 50},
        {"task_id": "broken", "status": "failed", "line_coverage": 0, "branch_coverage": 0},
    ]
    selected = _rank_screened(rows, 2)
    assert [row["task_id"] for row in selected] == ["branch-gap", "line-gap"]


def test_same_post_hoc_critic_is_used_as_shared_candidate_evaluator(tmp_path, monkeypatch):
    expected = {"accepted": True, "assessment_status": "evaluated", "score": 90,
                "semantic_score": 80, "semantic_refuted_issues": [], "semantic_unsupported_issues": []}
    captured_state = {}
    def fake_critic(state):
        captured_state.update(state)
        return {"critic_result": expected}
    monkeypatch.setattr("agents.generic_pipeline.critic_node", fake_critic)
    outcome = benchmark_pipeline._common_critic(
        "mbpp", {"task_id": 455, "prompt": "a function"}, "def test_x(): assert True",
        {"execution_status": "passed", "exit_code": 0, "collected": 1,
         "generated_passed": 1, "generated_failed": 0, "coverage": {"totals": {}}},
        {"status": "completed"}, {}, "def f(): return 1", "def test_reference(): pass",
        tmp_path / "direct" / "common-evaluator", 70,
    )
    assert outcome["status"] == "accepted"
    assert outcome["evaluator"].startswith("same post-hoc Critique-Pertinence")
    assert outcome["critic"]["score"] == expected["score"]
    assert outcome["critic"]["global_score"] == expected["score"]
    assert outcome["critic"]["reported_score"] == expected["score"]
    assert captured_state["min_semantic_score"] == 70


def test_common_critic_skips_collection_blocker_without_llm(tmp_path, monkeypatch):
    monkeypatch.setattr("agents.generic_pipeline.critic_node", lambda _state: pytest.fail("common Critic must not run without pytest evidence"))
    result = benchmark_pipeline._common_critic(
        "humaneval", {"task_id": 127}, "def test_candidate(): assert True",
        {"execution_status": "runner_error", "exit_code": 1, "collected": 0,
         "runner_diagnostic": "OSError: [Errno 5] Input/output error: '/app/pytest.ini'"},
        {}, {}, "def solution(): pass", "def test_reference(): pass", tmp_path / "eval", 70,
    )
    assert result["status"] == "not_evaluated"
    assert result["global_score"] is None and result["semantic_score"] is None
    assert result["llm_calls"] == 0
    assert "Input/output error" in result["reason"]


def test_multiagent_uses_same_semantic_gate_as_shared_evaluator(tmp_path, monkeypatch):
    captured = {}

    class FakeGraph:
        def invoke(self, state):
            captured.update(state)
            state["final_report"] = {"status": "uncertain", "accepted": False,
                                     "critic": {"assessment_status": "uncertain"},
                                     "iteration_history": [], "llm_calls": 0,
                                     "execution": {"execution_status": "passed", "exit_code": 0,
                                                   "generated_passed": 1, "generated_failed": 0},
                                     "best_generated_tests_file": str(tmp_path / "candidate.py")}
            state["accepted"] = False
            return state

    (tmp_path / "candidate.py").write_text("def test_value(): assert 1 == 1\n", encoding="utf-8")
    monkeypatch.setattr("graph.generic_workflow.build_generic_workflow", lambda: FakeGraph())
    monkeypatch.setattr(benchmark_pipeline, "_common_critic", lambda *args, **kwargs: {
        "status": "uncertain", "score": None, "semantic_score": None, "accepted": False,
        "critic": {}, "llm_calls": 0, "tokens": {"prompt": 0, "output": 0},
    })
    benchmark_pipeline._multiagent(
        "mbpp", {"task_id": 16, "code": "def f(): return 1", "test_imports": [],
                 "test_list": ["assert f() == 1"]}, tmp_path, tmp_path / "graph", "image",
        iterations=2, llm_budget=4, timeout=120, quality=70, generation_tokens=350,
    )
    assert captured["min_quality_score"] == 70
    assert captured["min_semantic_score"] == 70


def test_multiagent_daily_quota_does_not_call_shared_evaluator(tmp_path, monkeypatch):
    class FakeGraph:
        def invoke(self, state):
            state["final_report"] = {
                "status": "PROVIDER_SUSPENDED", "provider_suspension": {
                    "kind": "TPD", "retry_after_seconds": 7200, "reason": "daily token limit"
                },
                "critic": {"assessment_status": "uncertain", "semantic_score": None},
                "execution": {"execution_status": "passed", "exit_code": 0,
                              "generated_passed": 1, "generated_failed": 0},
                "llm_calls": 1, "llm_usage": {"calls": []},
                "best_generated_tests_file": str(tmp_path / "candidate.py"),
            }
            return state

    candidate = tmp_path / "candidate.py"
    candidate.write_text("def test_value(): assert 1 == 1\n", encoding="utf-8")
    monkeypatch.setattr("graph.generic_workflow.build_generic_workflow", lambda: FakeGraph())
    monkeypatch.setattr(benchmark_pipeline, "_common_critic", lambda *_args, **_kwargs: pytest.fail(
        "The common evaluator must not issue another request after TPD suspension"
    ))
    result = benchmark_pipeline._multiagent(
        "mbpp", {"task_id": 16, "code": "def f(): return 1", "test_imports": [],
                 "test_list": ["assert f() == 1"]}, tmp_path, tmp_path / "graph", "image",
        iterations=2, llm_budget=4, timeout=120, quality=70, generation_tokens=350,
    )

    assert result["operational_status"] == "provider_suspended"
    assert result["provider_suspension"]["kind"] == "TPD"
    assert result["common_verdict"] == "not_evaluated_provider_suspended"
    assert result["common_evaluator_llm_calls"] == 0
    assert result["best_candidate_preserved"] is True


def test_langgraph_state_declares_experiment_policy_fields():
    from graph.state import TestingState

    assert "tool_first_enabled" in TestingState.__annotations__
    assert "min_semantic_score" in TestingState.__annotations__


def test_unsupported_low_critic_score_requires_review_instead_of_rejection(tmp_path, monkeypatch):
    response = {
        "score": 25,
        "dimensions": {"contract": 0, "assertions": 0, "edge_cases": 0, "independence": 25},
        "issues": [], "summary": "No concrete issue identified.",
        "feedback_for_generator": [], "feedback_for_analyst": [],
        "next_iteration_strategy": "No change suggested.",
    }
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: json.dumps(response))
    result = critic_node({
        "run_dir": str(tmp_path), "iteration": 0,
        "generated_tests": "def test_add():\n    assert add(2, 3) == 5\n",
        "source_context": "def add(a, b):\n    return a + b\n",
        "task_context": "add two numbers", "existing_tests_context": "",
        "execution_result": {"execution_status": "passed", "exit_code": 0,
                             "generated_passed": 1, "generated_failed": 0,
                             "generated_passed_tests": ["test_add"], "generated_failed_tests": [],
                             "coverage": {"totals": {}}},
        "coverage_available": False, "llm_calls": 0, "max_llm_calls": 3,
    })["critic_result"]
    assert result["assessment_status"] == "uncertain"
    assert result["accepted"] is False
    assert result["critic_evidence_conflict"]["requires_human_review"] is True


def test_mutation_gaps_can_route_repair_even_if_semantic_score_needs_review(tmp_path):
    state = {
        "critic_uncertain": True, "mutation_repair_targets": ["calc.py mutation ('Add', 2, 'operator')"],
        "actionable_generator_targets": ["mutation_survivor"], "execution_result": {"execution_status": "passed"},
        "llm_calls": 0, "max_llm_calls": 6, "repair_attempt": 0, "max_repair_attempts": 1,
        "iteration": 0, "max_iterations": 2, "run_dir": str(tmp_path),
    }
    assert _retry_or_finish(state) == "repair"


def test_python_and_system_dependency_detection_uses_project_metadata(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nrequires-python = ">=3.8,<3.11"\n', encoding="utf-8"
    )
    assert _python_version(tmp_path) == "3.10"
    system = _system_dependencies(["mysqlclient>=2.2", "lxml", "Flask>=3"])
    assert {"pkg-config", "default-libmysqlclient-dev", "libxml2-dev", "libxslt1-dev"}.issubset(system)


def test_official_swebench_image_is_preferred_and_wrapped_for_the_runner(tmp_path, monkeypatch):
    pytest.importorskip("swebench")
    from swebench.task.checks import expected_image

    assert expected_image("django__django-13551") == "swebench/sweb.eval.x86_64.django_1776_django-13551:latest"
    monkeypatch.setattr(benchmark_pipeline.subprocess, "run", lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, "image", ""))
    monkeypatch.setattr("sandbox.dependency_image.build_swe_runner_image", lambda official, _folder: "smarttest-swe-runner:official")
    image, metadata = benchmark_pipeline._swe_runner_image(
        {"instance_id": "django__django-13551"}, tmp_path / "unused", tmp_path / "run", "auto"
    )
    assert image == "smarttest-swe-runner:official"
    assert metadata["mode"] == "official"
    assert metadata["official_image"] == "swebench/sweb.eval.x86_64.django_1776_django-13551:latest"


def test_swe_auto_environment_preserves_official_and_fallback_failures(tmp_path, monkeypatch):
    checks = types.ModuleType("swebench.task.checks")
    checks.expected_image = lambda _instance_id: "swebench/example:latest"
    task_module = types.ModuleType("swebench.task")
    package = types.ModuleType("swebench")
    monkeypatch.setitem(sys.modules, "swebench", package)
    monkeypatch.setitem(sys.modules, "swebench.task", task_module)
    monkeypatch.setitem(sys.modules, "swebench.task.checks", checks)
    commands = []

    def docker_run(command, **_kwargs):
        commands.append(command)
        if command[1:3] == ["image", "inspect"]:
            return subprocess.CompletedProcess(command, 1, "", "missing")
        return subprocess.CompletedProcess(command, 1, "", "registry unavailable")

    def fallback(*_args, **_kwargs):
        raise RuntimeError("containerd metadata I/O error")

    monkeypatch.setattr(benchmark_pipeline.subprocess, "run", docker_run)
    monkeypatch.setattr("sandbox.dependency_image.build_project_image", fallback)
    with pytest.raises(RuntimeError) as error:
        benchmark_pipeline._swe_runner_image(
            {"instance_id": "django__django-13551"}, tmp_path / "project", tmp_path / "run", "auto"
        )
    assert "official swe-bench image pull failed" in str(error.value).lower()
    assert "dependency-aware fallback image preparation failed" in str(error.value).lower()


def test_resume_retries_failed_strategies_but_skips_successful_ones():
    result = {"strategies": {"reference": {"status": "error"}, "direct": {"status": "passed"}}}
    assert benchmark_pipeline._needs_execution(result, ["reference", "direct", "multiagent"])
    result["strategies"]["reference"]["status"] = "passed"
    result["strategies"]["multiagent"] = {"status": "UNCERTAIN"}
    assert not benchmark_pipeline._needs_execution(result, ["reference", "direct", "multiagent"])


def test_daily_quota_is_detected_when_common_critic_captures_provider_error():
    block = benchmark_pipeline._provider_suspension({"common_evaluation": {"critic": {
        "assessment_status": "uncertain",
        "critic_retry_error": 'LLM provider HTTP 429: {"message":"tokens per day (TPD) limit 200000; try again in 12h", "retry_after_seconds":43200}',
    }}})
    assert block == {"kind": "TPD", "retry_after_seconds": 43200.0,
                     "reason": 'LLM provider HTTP 429: {"message":"tokens per day (TPD) limit 200000; try again in 12h", "retry_after_seconds":43200}'}
    assert benchmark_pipeline._provider_suspension({"error": "tokens per minute quota"}) is None


def test_daily_quota_suspends_corpus_and_keeps_successful_strategy_for_resume(tmp_path, monkeypatch):
    args = argparse.Namespace(
        output_dir=str(tmp_path), run_id=None, benchmarks="humaneval", seed=42,
        model="openai/gpt-oss-120b", docker_image="auto", strategies=["reference", "direct", "multiagent"],
        swe_environment="official", iterations=1, llm_budget=1, generation_tokens=64, timeout=30,
        min_quality=70, swe_split="test", suite_profile="official", agent_config=None,
        tool_first=True, selection={"humaneval": ["HumanEval/127"]}, task_id=[], limit=1,
    )
    monkeypatch.setattr(benchmark_pipeline, "_load", lambda *_: ([{"task_id": "HumanEval/127", "prompt": "def f(x): ..."}], "dataset-fp"))
    monkeypatch.setattr(benchmark_pipeline, "_solution", lambda *_: "def f(x): return x")
    monkeypatch.setattr(benchmark_pipeline, "_reference_tests", lambda *_: "def test_ref(): assert f(1) == 1")
    execution = {"exit_code": 0, "passed": 1, "failed": 0, "errors": 0, "collected": 1,
                 "coverage": {"totals": {"percent_statements_covered": 100, "percent_branches_covered": 100,
                                              "percent_covered": 100, "num_statements": 1, "covered_lines": 1,
                                              "num_branches": 0, "covered_branches": 0}}}
    monkeypatch.setattr(benchmark_pipeline, "run_in_docker", lambda *_args, **_kwargs: execution)
    monkeypatch.setattr(benchmark_pipeline, "run_mutation_testing", lambda *_args, **_kwargs: {"status": "not_run", "duration_seconds": 0})
    monkeypatch.setattr(benchmark_pipeline, "_direct", lambda *_args, **_kwargs: {
        "status": "error", "error_phase": "generation", "error": "Daily token limit",
        "provider_quota_kind": "TPD", "provider_retry_after_seconds": 3600,
        "llm_calls": 1, "tokens": {"prompt": 10, "output": 0},
    })
    monkeypatch.setattr(benchmark_pipeline, "_multiagent", lambda *_args, **_kwargs: pytest.fail("Later strategy must not run after daily quota exhaustion"))
    assert benchmark_pipeline.run(args) == 0
    manifest_path = next(tmp_path.glob("*/manifest.json"))
    manifest = json.loads(manifest_path.read_text())
    assert manifest["status"] == "provider_suspended"
    assert manifest["provider_suspension"]["kind"] == "TPD"
    assert manifest["provider_suspension"]["retry_after_seconds"] == 3600
    task = json.loads(manifest_path.parent.joinpath("humaneval/HumanEval_127/task_results.json").read_text())
    assert task["strategies"]["reference"]["status"] == "passed"
    assert task["strategies"]["direct"]["operational_status"] == "provider_suspended"
    assert benchmark_pipeline._strategy_is_complete(task["strategies"]["reference"])
    assert not benchmark_pipeline._strategy_is_complete(task["strategies"]["direct"])
