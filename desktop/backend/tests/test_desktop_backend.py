from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from desktop.backend.app.core import SmartTestService, parse_tests, safe_path as checked_path
from desktop.backend.app.main import app
from sandbox.generic_runner import _pytest_test_cases


def wait_revalidation(service: SmartTestService, run_id: str, job_id: str, timeout: float = 4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = service.get_revalidation_job(run_id, job_id)
        if job["status"] not in {"queued", "running"}:
            return job
        time.sleep(.02)
    raise AssertionError("Revalidation did not finish before the test deadline")


def make_service(tmp_path: Path):
    repo = tmp_path / "repo"
    project = tmp_path / "project"
    (repo / "experiments" / "projects" / "project" / "run-1" / "generated_tests").mkdir(parents=True)
    (project / "tests").mkdir(parents=True)
    (project / "tests" / "test_current.py").write_text(
        "import pytest\n\ndef test_existing():\n    assert 2 + 2 == 4\n\ndef test_changed():\n    assert 2 * 2 == 4\n",
        encoding="utf-8",
    )
    service = SmartTestService(repo, tmp_path / "data")
    service.register_local_project(str(project))
    run_dir = repo / "experiments" / "projects" / "project" / "run-1"
    (run_dir / "generated_tests" / "test_generated_best.py").write_text(
        "import pytest\n\ndef test_existing():\n    assert 2 + 2 == 4\n\ndef test_changed():\n    assert 3 * 3 == 9\n\ndef test_added():\n    assert 5 - 2 == 3\n",
        encoding="utf-8",
    )
    (run_dir / "report.json").write_text(json.dumps({
        "configuration": {"docker_image": "smarttest-runner:latest"},
        "coverage_before": 50.0, "coverage_after": 75.0,
        "timings": {"workflow_wall_seconds": 12.5},
        "critic": {"accepted": True, "test_functions": 2, "generated_tests_passed": 2,
                   "generated_tests_failed": 0, "generated_passed_tests": ["test_changed", "test_added"],
                   "generated_failed_tests": []},
        "execution": {"exit_code": 0, "generated_passed_tests": ["test_changed", "test_added"], "generated_failed_tests": []},
    }), encoding="utf-8")
    (run_dir / "events.jsonl").write_text('{"node":"critic","status":"completed"}\n', encoding="utf-8")
    with service.store.connect() as db:
        db.execute("INSERT INTO runs(id,project,status,created_at,run_dir) VALUES(?,?,?,?,?)", ("run-1", str(project), "completed", "now", str(run_dir)))
    service._load_proposals("run-1", project, run_dir)
    return service, project, run_dir


def validate_candidate_with_fake_docker(service, monkeypatch):
    accepted = [item for item in service.proposals("run-1") if item["decision"] == "accepted" and item["status"] != "unchanged"]
    monkeypatch.setattr("sandbox.generic_runner.run_in_docker", lambda *args, **kwargs: {
        "exit_code": 0, "execution_status": "passed", "passed": len(accepted), "failed": 0,
        "test_cases": [{"name": item["name"], "status": "passed", "generated": True} for item in accepted],
    })
    return service.validate_candidate("run-1")


def test_mixed_preview_revalidates_and_applies_passing_ai_test_with_real_docker(tmp_path, monkeypatch):
    """An individually green AI v0 test stays reviewable when another proposal fails."""
    service, project, _ = make_service(tmp_path)
    # Force a mixed result and a failed historical run; one test still passes alone.
    proposals = service.proposals("run-1")
    changed = next(item for item in proposals if item["id"] == "test_changed")
    source = "\n".join("    assert False" if line.lstrip().startswith("assert ") else line for line in changed["proposed_code"].splitlines())
    service.save_proposal_edit("run-1", "test_changed", source)
    with service.store.connect() as db:
        db.execute("UPDATE runs SET status='failed' WHERE id='run-1'")

    # Exercise the real Docker runner for each preview, grouped validation,
    # and post-Apply verification.
    preview = service.preview("run-1", ["test_added", "test_changed"], timeout=90)
    generated_cases = [case for case in preview["test_cases"] if case.get("generated")]
    cases = {case["name"]: case["status"] for case in generated_cases}
    assert preview["exit_code"] != 0
    assert cases["test_added"] == "passed"
    assert cases["test_changed"] != "passed"

    # No Ollama dependency in this focused proof: preserve semantic validation's
    # real schema and deterministic gating while the project test run is real.
    monkeypatch.setattr("tools.ollama_json.ask_llm_json", lambda *args, **kwargs: json.dumps({
        "score": 80, "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20},
        "issues": [], "summary": "Relevant individual test.", "feedback_for_generator": [],
        "feedback_for_analyst": [], "next_iteration_strategy": "none",
    }))
    started = service.revalidate_proposal("run-1", "test_added")
    if started.get("job_id"):
        job = wait_revalidation(service, "run-1", started["job_id"])
        assert job["status"] == "completed"
        assert job["validation"]["accepted"] is True
    proposal = service.decide("run-1", "test_added", "accepted")
    assert proposal["decision"] == "accepted"

    grouped = service.validate_candidate("run-1", timeout=90)
    assert grouped["status"] == "passed"
    applied = service.apply("run-1")
    assert applied["status"] == "applied"
    assert applied["applied_tests"][0]["id"] == "test_added"
    assert applied["verification"]["exit_code"] == 0
    destination = project / applied["applied_tests"][0]["destination"]
    assert destination.exists()
    assert "def test_added" in destination.read_text(encoding="utf-8")
    with pytest.raises(HTTPException) as edit_after_apply:
        service.save_proposal_edit("run-1", "test_added", "def test_added():\n    assert 99 == 99\n")
    assert edit_after_apply.value.status_code == 409
    with pytest.raises(HTTPException) as decision_after_apply:
        service.decide("run-1", "test_added", "rejected")
    assert decision_after_apply.value.status_code == 409
    repeated = service.apply("run-1")
    assert repeated["status"] == "already_applied"
    assert repeated["applied_tests"] == applied["applied_tests"]
    assert service.proposals("run-1").count(next(item for item in service.proposals("run-1") if item["id"] == "test_added")) == 1

def test_history_includes_only_persisted_report_metrics(tmp_path):
    service, _, _ = make_service(tmp_path)
    service.store.audit("run-1", "candidate_validation_finished", {"status": "passed", "candidate_score": 92})
    history = service.history()
    assert len(history) == 1
    assert history[0]["summary"] == {
        "coverage_before": 50.0,
        "coverage_after": 75.0,
        "generated_tests": 2,
        "generated_passed": 2,
        "generated_failed": 0,
        "duration_seconds": 12.5,
    }
    assert history[0]["human_review"]["candidate_validations"] == 1
    assert history[0]["human_review"]["executions"] == 1


def test_ast_parser_detects_functions_classes_imports_fixtures_and_parametrize():
    source = "import pytest\n@pytest.fixture\ndef client(): return object()\n@pytest.mark.parametrize('x',[1,2])\n@pytest.mark.smarttest_unit\ndef test_one(client,x): assert x\nclass TestGroup:\n    @pytest.mark.smarttest_integration\n    def test_two(self): assert True\n"
    records = parse_tests(source, "tests/test_x.py")
    assert [record["id"] for record in records] == ["test_one", "TestGroup::test_two"]
    assert records[0]["parametrized"] is True
    assert records[0]["fixtures"] == ["client"]
    assert records[0]["imports"] == ["import pytest"]
    assert records[0]["test_type"] == "unit"
    assert records[1]["test_type"] == "integration"


def test_invalid_python_syntax_is_rejected():
    with pytest.raises(HTTPException) as error:
        parse_tests("def test_broken(:\n pass")
    assert error.value.status_code == 422


def test_added_accepted_and_rejected_proposals_apply_independently(tmp_path, monkeypatch):
    service, project, _ = make_service(tmp_path)
    service.decide("run-1", "test_added", "accepted")
    service.decide("run-1", "test_changed", "rejected")
    validate_candidate_with_fake_docker(service, monkeypatch)
    result = service.apply("run-1")
    target = project / "tests" / "test_smarttest_generated.py"
    assert "def test_added" in target.read_text(encoding="utf-8")
    assert "def test_changed" not in target.read_text(encoding="utf-8")
    assert result["tests"] == ["test_added"]
    assert result["snapshot"]


def test_apply_appends_new_test_when_default_target_file_already_exists(tmp_path, monkeypatch):
    service, project, run_dir = make_service(tmp_path)
    target = project / "tests" / "test_smarttest_generated.py"
    target.write_text("import pytest\n\ndef test_kept_existing():\n    assert 3 * 3 == 9\n", encoding="utf-8")
    with service.store.connect() as db:
        db.execute("DELETE FROM proposals WHERE run_id='run-1'")
    service._load_proposals("run-1", project, run_dir)
    service.decide("run-1", "test_added", "accepted")
    validate_candidate_with_fake_docker(service, monkeypatch)
    result = service.apply("run-1")
    written = target.read_text(encoding="utf-8")
    assert "def test_kept_existing" in written
    assert "def test_added" in written
    assert result["files"] == ["tests/test_smarttest_generated.py"]


def test_apply_requires_passed_group_validation_for_the_exact_candidate(tmp_path, monkeypatch):
    service, _, _ = make_service(tmp_path)
    service.decide("run-1", "test_added", "accepted")
    with pytest.raises(HTTPException) as error:
        service.apply("run-1")
    assert error.value.status_code == 409
    validate_candidate_with_fake_docker(service, monkeypatch)
    service.decide("run-1", "test_changed", "accepted")
    with pytest.raises(HTTPException) as stale:
        service.apply("run-1")
    assert stale.value.status_code == 409

def test_modified_test_replaces_only_that_test_and_preserves_imports(tmp_path, monkeypatch):
    service, project, _ = make_service(tmp_path)
    service.decide("run-1", "test_changed", "accepted")
    validate_candidate_with_fake_docker(service, monkeypatch)
    service.apply("run-1")
    content = (project / "tests" / "test_current.py").read_text(encoding="utf-8")
    assert content.startswith("import pytest")
    assert "def test_existing():\n    assert 2 + 2 == 4" in content
    assert "assert 3 * 3 == 9" in content


def test_manual_edit_requires_and_uses_a_successful_preview(tmp_path, monkeypatch):
    service, project, _ = make_service(tmp_path)
    manual = "def test_added():\n    assert 12 // 3 == 4\n"
    with pytest.raises(HTTPException) as error:
        service.decide("run-1", "test_added", "accepted", manual)
    assert error.value.status_code == 409
    monkeypatch.setattr("sandbox.generic_runner.run_in_docker", lambda *args, **kwargs: {
        "exit_code": 0, "execution_status": "passed", "generated_passed_tests": ["test_added"],
        "test_cases": [{"name": "test_added", "status": "passed", "generated": True}],
    })
    with pytest.raises(HTTPException) as error:
        service.preview("run-1", ["test_added"], code=manual)
    assert error.value.status_code == 409
    service.save_proposal_edit("run-1", "test_added", manual)
    preview = service.preview("run-1", ["test_added"])
    assert preview["preview_code_revisions"]["test_added"] == 1
    monkeypatch.setattr("tools.ollama_json.ask_llm_json", lambda *args, **kwargs: json.dumps({
        "score": 80, "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20},
        "issues": [], "summary": "Relevant assertion and isolated test.", "feedback_for_generator": [],
        "feedback_for_analyst": [], "next_iteration_strategy": "None",
    }))
    job = service.revalidate_proposal("run-1", "test_added")
    result = wait_revalidation(service, "run-1", job["job_id"])
    assert result["status"] == "completed"
    assert result["validation"]["accepted"] is True
    assert result["prompt_chars"] < 12_000
    assert result["duration_seconds"] >= 0
    with service.store.connect() as db:
        db.execute("UPDATE runs SET status='failed' WHERE id='run-1'")
    service.decide("run-1", "test_added", "accepted", manual)
    validate_candidate_with_fake_docker(service, monkeypatch)
    service.apply("run-1")
    assert "12 // 3 == 4" in (project / "tests" / "test_smarttest_generated.py").read_text(encoding="utf-8")


def test_revalidation_timeout_keeps_deterministic_evidence_and_allows_audited_human_review(tmp_path, monkeypatch):
    service, _, _ = make_service(tmp_path)
    service.save_proposal_edit("run-1", "test_added", "def test_added():\n    assert 12 // 3 == 4\n")
    monkeypatch.setattr("sandbox.generic_runner.run_in_docker", lambda *args, **kwargs: {"exit_code": 0, "duration_seconds": .1, "test_cases": [{"name": "test_added", "status": "passed", "generated": True}]})
    service.preview("run-1", ["test_added"])
    import httpx
    monkeypatch.setattr("tools.ollama_json.ask_llm_json", lambda *args, **kwargs: (_ for _ in ()).throw(httpx.ReadTimeout("slow local model")))
    started = service.revalidate_proposal("run-1", "test_added")
    result = wait_revalidation(service, "run-1", started["job_id"])
    assert result["status"] == "human_review_required"
    assert result["validation"]["accepted"] is False
    assert result["deterministic"]["eligible"] is True
    confirmed = service.human_validate_proposal("run-1", started["job_id"], "Reviewed against implementation contract")
    assert confirmed["validation"]["method"] == "human_review"
    assert confirmed["validation"]["human_note"] == "Reviewed against implementation contract"
    service.decide("run-1", "test_added", "accepted")
    assert next(p for p in service.proposals("run-1") if p["id"] == "test_added")["decision"] == "accepted"


def test_revalidation_http_endpoint_returns_job_instead_of_propagating_ollama_timeout(tmp_path, monkeypatch):
    service, _, _ = make_service(tmp_path)
    service.save_proposal_edit("run-1", "test_added", "def test_added():\n    assert 12 // 3 == 4\n")
    monkeypatch.setattr("sandbox.generic_runner.run_in_docker", lambda *args, **kwargs: {"exit_code": 0, "test_cases": [{"name": "test_added", "status": "passed", "generated": True}]})
    service.preview("run-1", ["test_added"])
    import httpx
    monkeypatch.setattr("tools.ollama_json.ask_llm_json", lambda *args, **kwargs: (_ for _ in ()).throw(httpx.ReadTimeout("read timeout")))
    monkeypatch.setattr("desktop.backend.app.main.service", service)
    client = TestClient(app)
    response = client.post("/api/runs/run-1/proposals/test_added/revalidate")
    assert response.status_code == 200
    result = wait_revalidation(service, "run-1", response.json()["job_id"])
    assert result["status"] == "human_review_required"
    assert result["validation"]["deterministic"]["pytest_passed"] is True


def test_invalid_semantic_json_falls_back_to_human_review_without_acceptance(tmp_path, monkeypatch):
    service, _, _ = make_service(tmp_path)
    service.save_proposal_edit("run-1", "test_added", "def test_added():\n    assert 12 // 3 == 4\n")
    monkeypatch.setattr("sandbox.generic_runner.run_in_docker", lambda *args, **kwargs: {"exit_code": 0, "test_cases": [{"name": "test_added", "status": "passed", "generated": True}]})
    service.preview("run-1", ["test_added"])
    monkeypatch.setattr("tools.ollama_json.ask_llm_json", lambda *args, **kwargs: "not valid JSON")
    job = service.revalidate_proposal("run-1", "test_added")
    result = wait_revalidation(service, "run-1", job["job_id"])
    assert result["status"] == "human_review_required"
    assert "JSON" in result["llm_error"] or "json" in result["llm_error"].lower()
    with pytest.raises(HTTPException) as error:
        service.decide("run-1", "test_added", "accepted")
    assert error.value.status_code == 409


def test_revalidation_can_be_cancelled_while_ollama_is_running(tmp_path, monkeypatch):
    service, _, _ = make_service(tmp_path)
    service.save_proposal_edit("run-1", "test_added", "def test_added():\n    assert 12 // 3 == 4\n")
    monkeypatch.setattr("sandbox.generic_runner.run_in_docker", lambda *args, **kwargs: {"exit_code": 0, "test_cases": [{"name": "test_added", "status": "passed", "generated": True}]})
    service.preview("run-1", ["test_added"])
    entered = threading.Event()
    def slow_llm(*args, cancel_event=None, **kwargs):
        entered.set()
        assert cancel_event.wait(3)
        raise InterruptedError("cancelled")
    monkeypatch.setattr("tools.ollama_json.ask_llm_json", slow_llm)
    job = service.revalidate_proposal("run-1", "test_added")
    assert entered.wait(2)
    cancelled = service.cancel_revalidation("run-1", job["job_id"])
    assert cancelled["status"] == "cancelled"
    time.sleep(.05)
    assert service.get_revalidation_job("run-1", job["job_id"])["status"] == "cancelled"


def test_edit_during_revalidation_discards_old_critic_response(tmp_path, monkeypatch):
    service, _, _ = make_service(tmp_path)
    service.save_proposal_edit("run-1", "test_added", "def test_added():\n    assert 12 // 3 == 4\n")
    monkeypatch.setattr("sandbox.generic_runner.run_in_docker", lambda *args, **kwargs: {"exit_code": 0, "test_cases": [{"name": "test_added", "status": "passed", "generated": True}]})
    service.preview("run-1", ["test_added"])
    entered, release = threading.Event(), threading.Event()
    raw = json.dumps({"score": 80, "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20}, "issues": [], "summary": "Relevant", "feedback_for_generator": [], "feedback_for_analyst": [], "next_iteration_strategy": "None"})
    def gated_llm(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return raw
    monkeypatch.setattr("tools.ollama_json.ask_llm_json", gated_llm)
    job = service.revalidate_proposal("run-1", "test_added")
    assert entered.wait(2)
    service.save_proposal_edit("run-1", "test_added", "def test_added():\n    assert 15 // 3 == 5\n")
    release.set()
    result = wait_revalidation(service, "run-1", job["job_id"])
    assert result["status"] == "stale"
    assert next(p for p in service.proposals("run-1") if p["id"] == "test_added")["critic_validation"] is None


def test_interrupted_revalidation_recovers_to_human_review_after_service_restart(tmp_path):
    service, _, _ = make_service(tmp_path)
    payload = {"revision": 1, "fingerprint": "fp", "progress": 65, "deterministic": {"eligible": True}, "logs": ["Critic running"]}
    with service.store.connect() as db:
        db.execute("INSERT INTO revalidation_jobs(id,run_id,test_id,status,created_at,updated_at,payload) VALUES(?,?,?,?,?,?,?)", ("job-restart", "run-1", "test_added", "running", "now", "now", json.dumps(payload)))
    restarted = SmartTestService(service.repo_root, service.data_dir)
    job = restarted.get_revalidation_job("run-1", "job-restart")
    assert job["status"] == "human_review_required"
    assert "redémarré" in job["llm_error"]


def test_edit_versions_invalidate_critic_and_keep_audit_history(tmp_path):
    service, _, _ = make_service(tmp_path)
    first = service.save_proposal_edit("run-1", "test_added", "def test_added():\n    assert 8 // 2 == 4\n")
    first["critic_validation"] = {"accepted": True, "revision": 1, "fingerprint": "old"}
    with service.store.connect() as db:
        db.execute("UPDATE proposals SET payload=? WHERE run_id=? AND test_id=?", (json.dumps(first), "run-1", "test_added"))
    second = service.save_proposal_edit("run-1", "test_added", "def test_added():\n    assert 9 // 3 == 3\n")
    assert second["ai_generated_code"] == "def test_added():\n    assert 5 - 2 == 3"
    assert second["code_revision"] == 2
    assert second["critic_validation"] is None
    assert [entry["revision"] for entry in second["edit_history"]] == [0, 1]
    assert second["decision"] == "pending"
    with pytest.raises(HTTPException) as error:
        service.decide("run-1", "test_added", "accepted")
    assert error.value.status_code == 409
    assert service.get_run("run-1")["audit"][-1]["action"] == "proposal_edit_saved"


def test_applied_proposal_is_read_only_in_its_completed_review(tmp_path):
    service, _, _ = make_service(tmp_path)
    with service.store.connect() as db:
        row = db.execute("SELECT payload FROM proposals WHERE run_id=? AND test_id=?", ("run-1", "test_added")).fetchone()
        payload = json.loads(row[0])
        payload["status"] = "applied"
        db.execute("UPDATE proposals SET payload=? WHERE run_id=? AND test_id=?", (json.dumps(payload), "run-1", "test_added"))
    with pytest.raises(HTTPException) as edit:
        service.save_proposal_edit("run-1", "test_added", "def test_added():\n    assert True\n")
    assert edit.value.status_code == 409
    with pytest.raises(HTTPException) as decide:
        service.decide("run-1", "test_added", "rejected")
    assert decide.value.status_code == 409
    with pytest.raises(HTTPException) as revalidate:
        service.revalidate_proposal("run-1", "test_added")
    assert revalidate.value.status_code == 409


def test_edit_and_reset_are_available_through_desktop_api(tmp_path, monkeypatch):
    service, _, _ = make_service(tmp_path)
    monkeypatch.setattr("desktop.backend.app.main.service", service)
    client = TestClient(app)
    saved = client.put("/api/runs/run-1/proposals/test_added", json={"code": "def test_added():\n    assert 6 // 2 == 3\n"})
    assert saved.status_code == 200
    assert saved.json()["manual_edit"] is True
    assert saved.json()["code_revision"] == 1
    reset = client.post("/api/runs/run-1/proposals/test_added/reset")
    assert reset.status_code == 200
    assert reset.json()["manual_edit"] is False
    assert reset.json()["code_revision"] == 2
    assert [event["action"] for event in service.get_run("run-1")["audit"]][-2:] == ["proposal_edit_saved", "proposal_reset"]


def test_failed_or_unapproved_generated_test_cannot_be_accepted(tmp_path):
    service, _, run_dir = make_service(tmp_path)
    report_path = run_dir / "report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["critic"]["accepted"] = False
    report["critic"]["generated_passed_tests"] = []
    report["critic"]["generated_failed_tests"] = ["test_added"]
    report["execution"]["exit_code"] = 1
    report["execution"]["generated_passed_tests"] = []
    report["execution"]["generated_failed_tests"] = ["test_added"]
    report_path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(HTTPException) as error:
        service.decide("run-1", "test_added", "accepted")
    assert error.value.status_code == 409
    assert "passing Docker execution" in error.value.detail


def test_manual_edit_cannot_rename_proposal(tmp_path):
    service, _, _ = make_service(tmp_path)
    with pytest.raises(HTTPException) as error:
        service.decide("run-1", "test_added", "accepted", "def test_other():\n    assert True\n")
    assert error.value.status_code == 422


def test_invalid_manual_syntax_blocks_decision(tmp_path):
    service, _, _ = make_service(tmp_path)
    with pytest.raises(HTTPException) as error:
        service.decide("run-1", "test_added", "accepted", "def test_added(:\n pass")
    assert error.value.status_code == 422


def test_apply_conflict_detects_workspace_change_since_review(tmp_path, monkeypatch):
    service, project, _ = make_service(tmp_path)
    service.decide("run-1", "test_changed", "accepted")
    validate_candidate_with_fake_docker(service, monkeypatch)
    target = project / "tests" / "test_current.py"
    target.write_text(target.read_text(encoding="utf-8") + "\n# user's edit\n", encoding="utf-8")
    with pytest.raises(HTTPException) as error:
        service.apply("run-1")
    assert error.value.status_code == 409
    assert "user's edit" in target.read_text(encoding="utf-8")


def test_new_file_appearing_after_review_is_conflict(tmp_path, monkeypatch):
    service, project, _ = make_service(tmp_path)
    service.decide("run-1", "test_added", "accepted")
    validate_candidate_with_fake_docker(service, monkeypatch)
    target = project / "tests" / "test_smarttest_generated.py"
    target.write_text("# created after review\n", encoding="utf-8")
    with pytest.raises(HTTPException) as error:
        service.apply("run-1")
    assert error.value.status_code == 409


def test_apply_snapshots_and_restore_reverts_written_files(tmp_path, monkeypatch):
    service, project, _ = make_service(tmp_path)
    service.decide("run-1", "test_added", "accepted")
    validate_candidate_with_fake_docker(service, monkeypatch)
    result = service.apply("run-1")
    assert (project / "tests" / "test_smarttest_generated.py").exists()
    restored = service.restore(result["snapshot"])
    assert restored["status"] == "restored"
    assert not (project / "tests" / "test_smarttest_generated.py").exists()


def test_apply_rolls_back_partial_write_failure(tmp_path, monkeypatch):
    service, project, _ = make_service(tmp_path)
    service.decide("run-1", "test_added", "accepted")
    target = project / "tests" / "test_smarttest_generated.py"
    original_write = Path.write_bytes
    failed_once = {"value": False}

    def fail_after_touch(path: Path, content: bytes):
        if path == target and not failed_once["value"]:
            failed_once["value"] = True
            raise OSError("simulated disk failure")
        return original_write(path, content)

    monkeypatch.setattr(Path, "write_bytes", fail_after_touch)
    validate_candidate_with_fake_docker(service, monkeypatch)
    with pytest.raises(HTTPException) as error:
        service.apply("run-1")
    assert error.value.status_code == 500
    assert not target.exists()


def test_omitted_existing_tests_are_not_misclassified_as_deletions(tmp_path):
    service, project, run_dir = make_service(tmp_path)
    candidate = run_dir / "generated_tests" / "test_generated_best.py"
    candidate.write_text("def test_new_only():\n    assert True\n", encoding="utf-8")
    with service.store.connect() as db:
        db.execute("DELETE FROM proposals WHERE run_id='run-1'")
    service._load_proposals("run-1", project, run_dir)
    assert not any(item["status"] == "deleted" for item in service.proposals("run-1"))


def test_explicit_deleted_tests_require_user_confirmation(tmp_path):
    service, project, run_dir = make_service(tmp_path)
    report_path = run_dir / "report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["deleted_tests"] = ["test_changed"]
    report_path.write_text(json.dumps(report), encoding="utf-8")
    with service.store.connect() as db:
        db.execute("DELETE FROM proposals WHERE run_id='run-1'")
    service._load_proposals("run-1", project, run_dir)
    deleted = next(item for item in service.proposals("run-1") if item["status"] == "deleted")
    with pytest.raises(HTTPException) as error:
        service.decide("run-1", deleted["id"], "accepted")
    assert error.value.status_code == 409
    service.decide("run-1", deleted["id"], "accepted", confirm_delete=True)


def test_path_traversal_is_rejected(tmp_path):
    service, project, _ = make_service(tmp_path)
    with pytest.raises(HTTPException) as error:
        checked_path(project, "../outside")
    assert error.value.status_code == 400
    assert project.exists()


def test_desktop_token_middleware_protects_local_api(monkeypatch):
    monkeypatch.setenv("SMARTTEST_DESKTOP_TOKEN", "test-secret")
    client = TestClient(app)
    assert client.get("/api/health").status_code == 401
    assert client.get("/api/health", headers={"Authorization": "Bearer test-secret"}).status_code == 200
    monkeypatch.delenv("SMARTTEST_DESKTOP_TOKEN")


def test_preview_uses_real_docker_runner_adapter(tmp_path, monkeypatch):
    service, _, _ = make_service(tmp_path)
    seen = {}
    def fake_runner(project_root, run_dir, generated_tests, **kwargs):
        seen.update({"project": project_root, "tests": generated_tests, **kwargs})
        return {"exit_code": 0, "passed": 1, "generated_passed": 1, "timed_out": False}
    monkeypatch.setattr("sandbox.generic_runner.run_in_docker", fake_runner)
    result = service.preview("run-1", ["test_added"], 30)
    assert result["exit_code"] == 0
    assert "def test_added" in seen["tests"]
    assert seen["timeout_seconds"] == 30


def test_preview_result_is_persisted_with_proposal_links(tmp_path, monkeypatch):
    service, _, _ = make_service(tmp_path)
    monkeypatch.setattr("sandbox.generic_runner.run_in_docker", lambda *args, **kwargs: {
        "exit_code": 1, "passed": 1, "failed": 1, "skipped": 0, "duration_seconds": 0.42,
        "coverage": {"totals": {"percent_covered": 62.5}}, "test_cases": [
            {"name": "test_pass", "status": "passed", "duration_seconds": 0.1, "message": ""},
            {"name": "test_added", "status": "failed", "duration_seconds": 0.2, "message": "AssertionError"},
        ], "output": "pytest output", "failure_details": "AssertionError",
    })
    first = service.preview("run-1", ["test_added"], 30)
    assert first["proposal_ids"] == ["test_added"]
    # A newly constructed service reads the same SQLite records after restart.
    restarted = SmartTestService(service.repo_root, service.data_dir)
    saved = restarted.execution_results("run-1")
    preview = next(item for item in saved if item["source"] == "preview")
    assert preview["result"]["test_cases"][1]["message"] == "AssertionError"
    assert preview["proposal_ids"] == ["test_added"]


def test_junit_results_keep_case_outcomes_durations_and_tracebacks(tmp_path):
    report = tmp_path / "pytest.xml"
    report.write_text('''<testsuite><testcase name="test_ok" classname="tests.test_math" time="0.125"/><testcase name="test_bad" classname="tests.smarttest_generated.test_new" time="0.25"><failure message="assertion failed">Traceback details</failure></testcase><testcase name="test_skip" classname="tests.test_math" time="0"><skipped message="not supported"/></testcase></testsuite>''', encoding="utf-8")
    cases = _pytest_test_cases(report, generated_file_name="test_new.py")
    assert [(item["status"], item["duration_seconds"]) for item in cases] == [("passed", .125), ("failed", .25), ("skipped", 0)]
    assert cases[1]["generated"] is True
    assert "Traceback details" in cases[1]["message"]


def test_execution_results_include_real_pipeline_execution_and_coverage(tmp_path):
    service, _, run_dir = make_service(tmp_path)
    report_path = run_dir / "report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report.update({"coverage_after": 83.3, "execution": {"passed": 2, "failed": 1, "skipped": 1, "duration_seconds": 2.1,
                   "test_cases": [{"name": "test_added", "status": "failed", "duration_seconds": .2, "message": "bad"}],
                   "generated_failed_tests": ["test_added"]}})
    report_path.write_text(json.dumps(report), encoding="utf-8")
    result = service.execution_results("run-1")[0]
    assert result["source"] == "workflow"
    assert result["result"]["coverage"] == 83.3
    assert result["proposal_ids"] == ["test_added"]


def test_workflow_execution_artifacts_are_listed_in_history(tmp_path):
    service, _, run_dir = make_service(tmp_path)
    for stage, passed in (("baseline", 2), ("iteration-1", 3)):
        logs = run_dir / stage / "logs"
        logs.mkdir(parents=True)
        (logs / "execution-result.json").write_text(json.dumps({"exit_code": 0, "passed": passed, "failed": 0, "skipped": 0,
            "duration_seconds": 1.2, "test_cases": [{"name": "test_added", "status": "passed", "duration_seconds": .2, "generated": True}]}), encoding="utf-8")
    history = service.execution_results("run-1")
    assert len(history) == 2
    assert all(item["proposal_ids"] == ["test_added"] for item in history)
    assert {item["result"]["passed"] for item in history} == {2, 3}


def test_github_clone_accepts_public_https_url_and_reuses_matching_clone(tmp_path, monkeypatch):
    service = SmartTestService(tmp_path / "repo", tmp_path / "data")
    target = service.data_dir / "projects" / "public-org" / "python-project"
    target.mkdir(parents=True)
    (target / ".git").mkdir()
    (target / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    class Remote:
        returncode = 0
        stdout = "https://github.com/public-org/python-project.git\n"
    monkeypatch.setattr("desktop.backend.app.core.subprocess.run", lambda *args, **kwargs: Remote())
    result = service.clone_github("https://github.com/public-org/python-project.git")
    assert Path(result["path"]) == target.resolve()


@pytest.mark.parametrize("url", ["https://evil.example/a/b", "https://github.com/a", "https://github.com/a/b?token=x", "git@github.com:a/b.git"])
def test_github_clone_rejects_non_public_or_invalid_urls(tmp_path, url):
    service = SmartTestService(tmp_path / "repo", tmp_path / "data")
    with pytest.raises(HTTPException) as error:
        service.clone_github(url)
    assert error.value.status_code == 422


def test_local_project_incompatibility_has_actionable_error(tmp_path):
    service = SmartTestService(tmp_path / "repo", tmp_path / "data")
    incompatible = service.repo_root / "non-python"
    incompatible.mkdir(parents=True)
    with pytest.raises(HTTPException, match="Projet incompatible"):
        service.authorize_project(str(incompatible))


def test_api_health_and_sqlite_history(tmp_path, monkeypatch):
    from desktop.backend.app import main
    service, _, _ = make_service(tmp_path)
    monkeypatch.setattr(main, "service", service)
    client = TestClient(app)
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/api/runs").json()[0]["id"] == "run-1"


def test_websocket_stream_delivers_persisted_events_and_completion(tmp_path, monkeypatch):
    from desktop.backend.app import main
    service, _, _ = make_service(tmp_path)
    monkeypatch.setattr(main, "service", service)
    client = TestClient(app)
    with client.websocket_connect("/api/runs/run-1/stream") as ws:
        messages = [ws.receive_json() for _ in range(3)]
    assert messages[0]["type"] == "event"
    assert messages[0]["data"]["node"] == "critic"
    assert messages[-1]["type"] == "complete"

