from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from desktop.backend.app.core import SmartTestService, parse_tests, safe_path as checked_path
from desktop.backend.app.main import app


def make_service(tmp_path: Path):
    repo = tmp_path / "repo"
    project = tmp_path / "project"
    (repo / "experiments" / "projects" / "project" / "run-1" / "generated_tests").mkdir(parents=True)
    (project / "tests").mkdir(parents=True)
    (project / "tests" / "test_current.py").write_text(
        "import pytest\n\ndef test_existing():\n    assert 2 + 2 == 4\n\ndef test_changed():\n    assert 3 * 3 == 9\n",
        encoding="utf-8",
    )
    service = SmartTestService(repo, tmp_path / "data")
    run_dir = repo / "experiments" / "projects" / "project" / "run-1"
    (run_dir / "generated_tests" / "test_generated_best.py").write_text(
        "import pytest\n\ndef test_existing():\n    assert 2 + 2 == 4\n\ndef test_changed():\n    assert 3 * 3 == 10\n\ndef test_added():\n    assert 5 - 2 == 3\n",
        encoding="utf-8",
    )
    (run_dir / "report.json").write_text(json.dumps({"configuration": {"docker_image": "smarttest-runner:latest"}}), encoding="utf-8")
    (run_dir / "events.jsonl").write_text('{"node":"critic","status":"completed"}\n', encoding="utf-8")
    with service.store.connect() as db:
        db.execute("INSERT INTO runs(id,project,status,created_at,run_dir) VALUES(?,?,?,?,?)", ("run-1", str(project), "completed", "now", str(run_dir)))
    service._load_proposals("run-1", project, run_dir)
    return service, project, run_dir


def test_ast_parser_detects_functions_classes_imports_fixtures_and_parametrize():
    source = "import pytest\n@pytest.fixture\ndef client(): return object()\n@pytest.mark.parametrize('x',[1,2])\ndef test_one(client,x): assert x\nclass TestGroup:\n    def test_two(self): assert True\n"
    records = parse_tests(source, "tests/test_x.py")
    assert [record["id"] for record in records] == ["test_one", "TestGroup::test_two"]
    assert records[0]["parametrized"] is True
    assert records[0]["fixtures"] == ["client"]
    assert records[0]["imports"] == ["import pytest"]


def test_invalid_python_syntax_is_rejected():
    with pytest.raises(HTTPException) as error:
        parse_tests("def test_broken(:\n pass")
    assert error.value.status_code == 422


def test_added_accepted_and_rejected_proposals_apply_independently(tmp_path):
    service, project, _ = make_service(tmp_path)
    service.decide("run-1", "test_added", "accepted")
    service.decide("run-1", "test_changed", "rejected")
    result = service.apply("run-1")
    target = project / "tests" / "test_smarttest_generated.py"
    assert "def test_added" in target.read_text(encoding="utf-8")
    assert "def test_changed" not in target.read_text(encoding="utf-8")
    assert result["tests"] == ["test_added"]
    assert result["snapshot"]


def test_modified_test_replaces_only_that_test_and_preserves_imports(tmp_path):
    service, project, _ = make_service(tmp_path)
    service.decide("run-1", "test_changed", "accepted")
    service.apply("run-1")
    content = (project / "tests" / "test_current.py").read_text(encoding="utf-8")
    assert content.startswith("import pytest")
    assert "def test_existing():\n    assert 2 + 2 == 4" in content
    assert "assert 3 * 3 == 10" in content


def test_manual_edit_is_the_content_applied(tmp_path):
    service, project, _ = make_service(tmp_path)
    manual = "def test_added():\n    assert 12 // 3 == 4\n"
    service.decide("run-1", "test_added", "accepted", manual)
    service.apply("run-1")
    assert "12 // 3 == 4" in (project / "tests" / "test_smarttest_generated.py").read_text(encoding="utf-8")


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


def test_apply_conflict_detects_workspace_change_since_review(tmp_path):
    service, project, _ = make_service(tmp_path)
    service.decide("run-1", "test_changed", "accepted")
    target = project / "tests" / "test_current.py"
    target.write_text(target.read_text(encoding="utf-8") + "\n# user's edit\n", encoding="utf-8")
    with pytest.raises(HTTPException) as error:
        service.apply("run-1")
    assert error.value.status_code == 409
    assert "user's edit" in target.read_text(encoding="utf-8")


def test_new_file_appearing_after_review_is_conflict(tmp_path):
    service, project, _ = make_service(tmp_path)
    service.decide("run-1", "test_added", "accepted")
    target = project / "tests" / "test_smarttest_generated.py"
    target.write_text("# created after review\n", encoding="utf-8")
    with pytest.raises(HTTPException) as error:
        service.apply("run-1")
    assert error.value.status_code == 409


def test_apply_snapshots_and_restore_reverts_written_files(tmp_path):
    service, project, _ = make_service(tmp_path)
    service.decide("run-1", "test_added", "accepted")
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

