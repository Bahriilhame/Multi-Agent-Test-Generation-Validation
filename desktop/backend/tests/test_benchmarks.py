from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from desktop.backend.app.benchmarks import BenchmarkService, PILOT7


def test_catalog_reads_only_local_official_datasets_and_never_downloads(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    data = tmp_path / "data"
    output = tmp_path / "results"
    (repo / "datasets/humaneval").mkdir(parents=True)
    (repo / "datasets/mbpp").mkdir(parents=True)
    with gzip.open(repo / "datasets/humaneval/HumanEval.jsonl.gz", "wt", encoding="utf-8") as stream:
        stream.write(json.dumps({"task_id": "HumanEval/1"}) + "\n")
    (repo / "datasets/mbpp/sanitized-mbpp.json").write_text(json.dumps([{"task_id": 16, "code": "def f(): pass", "test_list": ["assert True"]}]))
    monkeypatch.setenv("SMARTTEST_BENCHMARK_OUTPUT", str(output))
    service = BenchmarkService(repo, data)
    catalog = service.catalog()
    assert catalog["benchmarks"][0]["available_instances"] == ["HumanEval/1"]
    assert catalog["benchmarks"][1]["available_instances"] == ["16"]
    assert catalog["benchmarks"][2]["readiness"] == "not_checked_no_download"
    assert catalog["pilot"]["selection"] == PILOT7
    assert not (tmp_path / "out").exists()


def test_pilot_defaults_are_groq_and_profiles_are_independent(tmp_path):
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    config = service.configuration_defaults()
    assert config["benchmark"] == "pilot7"
    assert config["model"] == "openai/gpt-oss-120b"
    assert set(config["agent_profiles"]) == {"analyst", "analyst_repair", "generator", "generator_repair", "critic", "critic_json_repair"}
    assert config["agent_profiles"]["generator"]["max_output_tokens"] != config["agent_profiles"]["critic"]["max_output_tokens"]
    assert config["selection"] == PILOT7


def test_agent_profiles_preserve_role_specific_models_and_reject_prompt_paths(tmp_path):
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    config = service._validate_config({"agent_profiles": {"generator": {"provider": "ollama", "model": "qwen2.5-coder:7b", "base_url": "http://localhost:11434", "max_output_tokens": 600}}})
    assert config["agent_profiles"]["generator"]["provider"] == "ollama"
    assert config["agent_profiles"]["generator"]["model"] == "qwen2.5-coder:7b"
    assert config["agent_profiles"]["critic"]["provider"] == "openai-compatible"
    with pytest.raises(HTTPException):
        service._validate_config({"agent_profiles": {"generator": {"prompt_file": "C:/private.txt"}}})


def test_configuration_validation_and_prepare_do_not_launch_work(tmp_path, monkeypatch):
    from desktop.backend.app import main
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    monkeypatch.setattr(main, "benchmark_service", service)
    monkeypatch.setenv("SMARTTEST_BENCHMARK_OUTPUT", str(tmp_path / "out"))
    from fastapi.testclient import TestClient
    client = TestClient(main.app)
    response = client.post("/api/benchmarks/prepare", json={"benchmark": "pilot7"})
    assert response.status_code == 200
    assert "no datasets are downloaded" in response.json()["note"]
    assert not service.active()
    assert not (tmp_path / "out").exists()
    bad = client.post("/api/benchmarks/prepare", json={"benchmark": "mbpp", "iterations": 99})
    assert bad.status_code == 422


@pytest.mark.parametrize("selection", [{"mbpp": [16]}, ["16"]])
def test_mbpp_single_selection_accepts_canonical_and_legacy_payloads(tmp_path, monkeypatch, selection):
    from desktop.backend.app import main
    from fastapi.testclient import TestClient
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    monkeypatch.setattr(main, "benchmark_service", service)
    response = TestClient(main.app).post("/api/benchmarks/prepare", json={"benchmark": "mbpp", "selection": selection})
    assert response.status_code == 200
    assert response.json()["config"]["selection"] == {"mbpp": ["16"]}


def test_selection_validation_rejects_nested_wrong_shape_in_french(tmp_path):
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    with pytest.raises(HTTPException) as error:
        service._validate_config({"benchmark": "mbpp", "selection": {"mbpp": {"mbpp": ["16"]}}})
    assert "Sélection invalide" in str(error.value.detail)


def test_historical_cli_run_is_found_under_repository_output_root(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    output = repo / "experiments" / "benchmark-pipeline"
    run_dir = output / "cli-run-001"
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps({"run_id": "cli-run-001", "status": "completed", "benchmark": "mbpp", "selected_ids": {"mbpp": ["16"]}, "strategies": ["reference", "direct", "multiagent"], "provider": "openai-compatible", "model": "model-x"}))
    monkeypatch.setenv("SMARTTEST_BENCHMARK_OUTPUT", str(tmp_path / "elsewhere"))
    service = BenchmarkService(repo, tmp_path / "data")
    assert any(row["id"] == "cli-run-001" for row in service.history())
    detail = service.get("cli-run-001")
    assert detail["config"]["model"] == "model-x"
    assert detail["config"]["selection"] == {"mbpp": ["16"]}


def test_multiagent_history_recomputes_pytest_duration_without_mutation_or_archive_writes(tmp_path):
    output = tmp_path / "benchmark-output"
    graph = output / "run-001" / "humaneval" / "HumanEval_127" / "multiagent" / "graph"
    evidence = {
        "baseline/logs/execution-result.json": 13.081,
        "iteration-0/logs/execution-result.json": 14.457,
        "iteration-0-repair-1/logs/execution-result.json": 14.684,
        "iteration-0/mutation/mutants/M001/candidate/logs/execution-result.json": 94.8,
    }
    for relative, duration in evidence.items():
        path = graph / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"duration_seconds": duration}), encoding="utf-8")
    record = {"docker_duration_seconds": 27.765, "generated_tests": "def test_candidate():\n    assert True\n",
              "execution": {"coverage": {"totals": {}}}}
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    hydrated = service._hydrate_strategy(output / "run-001", "humaneval", "HumanEval/127", "multiagent", record)
    assert hydrated["docker_duration_seconds"] == 42.222
    assert record["docker_duration_seconds"] == 27.765
    assert not (output / "run-001" / "humaneval" / "HumanEval_127" / "multiagent" / "task_results.json").exists()


def test_pilot_selection_is_exactly_seven_official_instances(tmp_path):
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    config = service._validate_config({"benchmark": "pilot7"})
    assert sum(map(len, config["selection"].values())) == 7
    assert config["selection"] == PILOT7


def test_explicit_selection_resolves_across_all_three_adapters(tmp_path):
    from argparse import Namespace
    from experiments.benchmark_pipeline import _selected_ids
    args = Namespace(selection={"humaneval": ["HumanEval/127"], "mbpp": [16], "swebench": ["django__django-13551"]}, task_id=[])
    assert _selected_ids(args, "humaneval") == ["HumanEval/127"]
    assert _selected_ids(args, "mbpp") == ["16"]
    assert _selected_ids(args, "swebench") == ["django__django-13551"]


def test_history_artifacts_and_exports_use_saved_results_and_hide_swe_oracle(tmp_path, monkeypatch):
    output = tmp_path / "out"
    data = tmp_path / "data"
    run_id = "20261210T000000Z_test1234"
    run_dir = output / run_id
    (run_dir / "humaneval/HumanEval_1/multiagent").mkdir(parents=True)
    (run_dir / "swe-oracle/fixed").mkdir(parents=True)
    (run_dir / "humaneval/HumanEval_1/multiagent/events.jsonl").write_text(json.dumps({"node": "critic", "status": "completed"}) + "\n")
    (run_dir / "humaneval/HumanEval_1/task_results.json").write_text(json.dumps({"benchmark": "humaneval", "task_id": "HumanEval/1", "strategies": {"multiagent": {"status": "accepted", "line_coverage": 80, "generated_tests": "def test_x(): pass"}}}))
    (run_dir / "swe-oracle/fixed/gold.patch").write_text("private")
    (run_dir / "manifest.json").write_text(json.dumps({"run_id": run_id, "status": "completed", "created_at": "2026-12-10", "selected_ids": {"humaneval": ["HumanEval/1"]}, "strategies": ["multiagent"]}))
    monkeypatch.setenv("SMARTTEST_BENCHMARK_OUTPUT", str(output))
    service = BenchmarkService(tmp_path / "repo", data)
    monkeypatch.setattr(service, "_history_roots", lambda: [output.resolve()])
    history = service.history()
    assert history[0]["id"] == run_id and history[0]["external_history"]
    detail = service.get(run_id)
    assert detail["progress"] == {"done": 1, "total": 1, "percent": 100.0}
    assert detail["events"][0]["node"] == "critic"
    assert not any("swe-oracle" in name for name in detail["artifacts"])
    _, csv_data, media = service.export(run_id, "csv")
    assert media.startswith("text/csv") and b"HumanEval/1" in csv_data
    _, zip_data, _ = service.export(run_id, "zip")
    assert b"gold.patch" not in zip_data
    with pytest.raises(HTTPException):
        service.artifact(run_id, "swe-oracle/fixed/gold.patch")


def test_historical_strategy_hydrates_generated_code_pytest_logs_and_iteration_evidence(tmp_path, monkeypatch):
    output = tmp_path / "out"
    run_id = "history-artifacts-001"
    base = output / run_id / "mbpp" / "117" / "multiagent" / "graph"
    (base / "generated_tests").mkdir(parents=True)
    (base / "iteration-1/logs").mkdir(parents=True)
    (base / "generated_tests/test_generated_final.py").write_text("def test_generated(): assert True\n")
    (base / "iteration-1/logs/pytest-docker.txt").write_text("2 passed")
    (base / "iteration-1/logs/execution-result.json").write_text(json.dumps({"exit_code": 0, "collected": 2, "coverage": {"totals": {"percent_statements_covered": 90, "percent_branches_covered": 70, "percent_covered": 80}}}))
    (base / "iteration_history.json").write_text(json.dumps([{"iteration": 2, "repair_targets": []}]))
    (base / "report.json").write_text(json.dumps({"critic": {"score": 95}}))
    (base / "common-evaluator").mkdir()
    (base / "common-evaluator/evaluation.json").write_text(json.dumps({"score": 100, "semantic_score": None, "assessment_status": "uncertain"}))
    task = output / run_id / "mbpp" / "117" / "task_results.json"
    task.parent.mkdir(parents=True, exist_ok=True)
    task.write_text(json.dumps({"benchmark": "mbpp", "task_id": "117", "reference_suite_split": {"initial_checks": 2, "holdout_checks": 1}, "strategies": {"multiagent": {"status": "ACCEPTED", "line_coverage": 80, "branch_coverage": 70}}}))
    (output / run_id / "manifest.json").write_text(json.dumps({"run_id": run_id, "status": "completed", "selected_ids": {"mbpp": ["117"]}, "strategies": ["multiagent"]}))
    monkeypatch.setenv("SMARTTEST_BENCHMARK_OUTPUT", str(output))
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    row = service.get(run_id)["instances"][0]["strategies"]["multiagent"]
    assert row["generated_tests"].startswith("def test_generated")
    assert row["tests_generated"] == 1
    assert row["execution_log"] == "2 passed"
    assert row["iteration_history"][0]["iteration"] == 2
    assert row["common_evaluation"]["critic"]["semantic_score"] is None
    assert row["line_coverage"] == 90 and row["combined_coverage"] == 80 and row["branch_coverage"] == 70
    assert row["legacy_reported_line_coverage"] == 80
    assert row["suite_counts"]["visible_reference_checks"] == 2 and row["suite_counts"]["holdout_checks"] == 1


def test_events_are_deduplicated_ordered_and_include_four_agent_call_evidence(tmp_path):
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    run = tmp_path / "run"
    graph = run / "mbpp" / "117" / "multiagent" / "graph"
    graph.mkdir(parents=True)
    event = {"timestamp": "2026-12-10T00:00:02Z", "node": "validation", "status": "completed"}
    (graph / "events.jsonl").write_text(json.dumps(event) + "\n" + json.dumps(event) + "\n")
    (graph / "llm_calls.json").write_text(json.dumps({"calls": [{"agent": "critic", "outcome": "completed", "timestamp": "2026-12-10T00:00:01Z", "prompt_tokens": 10, "output_tokens": 5, "duration_seconds": 2}]}))
    (graph / "common-evaluator").mkdir()
    (graph / "common-evaluator/llm_calls.json").write_text(json.dumps({"calls": [{"agent": "critic", "outcome": "completed", "timestamp": "2026-12-10T00:00:03Z", "prompt_tokens": 20, "output_tokens": 5, "duration_seconds": 1}]}))
    rows = service._events(run)
    assert len(rows) == 3
    assert rows[0]["node"] == "critic" and rows[0]["tokens"] == 15
    assert rows[1]["node"] == "executor" and rows[1]["event_class"] == "agent"
    assert rows[2]["node"] == "common_evaluator" and rows[2]["event_class"] == "technical"


def test_finalized_benchmark_does_not_show_stale_provider_wait_as_current_activity(tmp_path, monkeypatch):
    output = tmp_path / "out"
    run_id = "finished-with-old-wait"
    root = output / run_id
    root.mkdir(parents=True)
    (root / "manifest.json").write_text(json.dumps({"run_id": run_id, "status": "completed", "selected_ids": {}}))
    (tmp_path / "data/benchmark-configs" / run_id).mkdir(parents=True)
    (tmp_path / "data/benchmark-configs" / run_id / "launcher.log").write_text("waiting for provider quota\n")
    monkeypatch.setenv("SMARTTEST_BENCHMARK_OUTPUT", str(output))
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    monkeypatch.setattr(service, "_history_roots", lambda: [output.resolve()])
    assert "finalisée" in service.get(run_id)["current_activity"]
    assert "waiting" not in service.get(run_id)["current_activity"].lower()


def test_recovery_marks_old_job_interrupted_without_restarting_it(tmp_path, monkeypatch):
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    run_id = "orphaned-run"
    output = tmp_path / "out"
    run_dir = output / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps({"run_id": run_id, "status": "running"}))
    with service.connect() as db:
        db.execute("INSERT INTO benchmark_jobs VALUES(?,?,?,?,?,?,?,?,?)", (run_id, "running", service._now(), service._now(), "{}", str(output), str(run_dir), 99999999, None))
    monkeypatch.setattr(service, "_owned_process", lambda _pid, _id: False)
    restarted = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    row = restarted.history()[0]
    assert row["status"] == "interrupted"
    assert row["manifest"]["status"] == "interrupted"


def test_provider_suspended_run_is_explicitly_resumable_with_original_configuration(tmp_path, monkeypatch):
    import threading

    output = tmp_path / "out"
    data = tmp_path / "data"
    service = BenchmarkService(tmp_path / "repo", data)
    config = service._validate_config({"benchmark": "mbpp", "selection": {"mbpp": ["16"]}, "strategies": ["reference", "direct", "multiagent"]})
    run_id = "quota-suspended-001"
    run_dir = output / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps({"run_id": run_id, "status": "provider_suspended", "benchmarks": "mbpp", "selected_ids": {"mbpp": ["16"]}, "strategies": config["strategies"], "provider_suspension": {"kind": "TPD", "retry_after_seconds": 600, "reason": "Daily tokens exhausted"}}))
    with service.connect() as db:
        db.execute("INSERT INTO benchmark_jobs VALUES(?,?,?,?,?,?,?,?,?)", (run_id, "provider_suspended", service._now(), service._now(), json.dumps(config), str(output), str(run_dir), None, None))
    monkeypatch.setattr(service, "_output_root", lambda: output)
    monkeypatch.setattr(service, "_credential", lambda: "test-secret")
    started = []
    class FakeProcess:
        pid = 12345
        def wait(self):
            return 0
    monkeypatch.setattr("desktop.backend.app.benchmarks.subprocess.Popen", lambda *args, **kwargs: (started.append(args[0]) or FakeProcess()))
    class NoThread:
        def __init__(self, *args, **kwargs): pass
        def start(self): pass
    monkeypatch.setattr(threading, "Thread", NoThread)
    activity = service.get(run_id)["current_activity"]
    assert "TPD" in activity and "600 s" in activity
    resumed = service.launch(config, resume_id=run_id)
    assert resumed["id"] == run_id and resumed["status"] == "running"
    assert started and "--run-id" in started[0]


def test_archived_candidate_reevaluation_uses_saved_proofs_without_docker_or_overwriting_history(tmp_path, monkeypatch):
    output = tmp_path / "out"
    run_id = "archived-review-001"
    root = output / run_id
    graph = root / "humaneval" / "HumanEval_127" / "multiagent" / "graph"
    (graph / "project/tests").mkdir(parents=True)
    (graph / "generated_tests").mkdir()
    (graph / "project/solution.py").write_text("def intersection(a, b): return []\n")
    (graph / "project/tests/test_reference.py").write_text("def test_reference(): assert True\n")
    (graph / "generated_tests/test_generated_best.py").write_text("def test_generated(): assert True\n")
    execution = {"exit_code": 0, "passed": 2, "failed": 0, "coverage": {"totals": {"percent_statements_covered": 100, "percent_branches_covered": 100, "percent_covered": 100}}}
    (root / "humaneval/HumanEval_127/reference/pytest/logs").mkdir(parents=True)
    (root / "humaneval/HumanEval_127/reference/pytest/logs/execution-result.json").write_text(json.dumps(execution))
    task_path = root / "humaneval/HumanEval_127/task_results.json"
    task_path.parent.mkdir(parents=True, exist_ok=True)
    task_path.write_text(json.dumps({"benchmark": "humaneval", "task_id": "HumanEval/127", "strategies": {"multiagent": {"status": "ERROR", "execution": execution, "generated_tests": "def test_generated(): assert True"}}}))
    (root / "manifest.json").write_text(json.dumps({"run_id": run_id, "config": {"min_quality": 70, "agent_profiles": {}}}))
    monkeypatch.setenv("SMARTTEST_BENCHMARK_OUTPUT", str(output))
    service = BenchmarkService(tmp_path / "repo", tmp_path / "data")
    calls = []
    def common(*args, **kwargs):
        calls.append((args, kwargs))
        return {"status": "uncertain", "assessment_status": "uncertain", "accepted": False, "docker_executed": False}
    monkeypatch.setattr("experiments.benchmark_pipeline._common_critic", common)
    result = service.reevaluate_candidate(run_id, "humaneval", "HumanEval/127", "multiagent")
    assert result["assessment"]["status"] == "uncertain"
    assert result["execution_reused"] is True and result["docker_executed"] is False
    assert len(calls) == 1
    assert len(service.get(run_id)["candidate_reviews"]) == 1
    assert json.loads(task_path.read_text())["strategies"]["multiagent"]["status"] == "ERROR"

