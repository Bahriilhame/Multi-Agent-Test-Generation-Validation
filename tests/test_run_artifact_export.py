import json
import zipfile

from tools.export_run_artifacts import collect_artifacts


def test_collects_run_evidence_redacts_secrets_and_excludes_staged_source(tmp_path):
    run_dir = tmp_path / "sample-project" / "run-123"
    project_root = str(run_dir / "source" / "sample")
    (run_dir / "prompts").mkdir(parents=True)
    (run_dir / "baseline" / "runtime" / "results").mkdir(parents=True)
    (run_dir / "baseline" / "runtime" / "app").mkdir(parents=True)
    (run_dir / "iteration-0" / "runtime" / "results").mkdir(parents=True)
    (run_dir / "iteration-0" / "runtime" / "app").mkdir(parents=True)
    (run_dir / "iteration-0" / "logs").mkdir(parents=True)
    (run_dir / "report.json").write_text(json.dumps({"run_id": "run-123", "project": {"root": project_root}}), encoding="utf-8")
    (run_dir / "prompts" / "analyst_iteration-0.txt").write_text(
        f"root={project_root}\napi_key=private-value\nAuthorization: Bearer abcdefghijk\n", encoding="utf-8"
    )
    (run_dir / "baseline" / "runtime" / "results" / "coverage.json").write_text('{"totals": {}}', encoding="utf-8")
    (run_dir / "baseline" / "runtime" / "app" / "private_source.py").write_text("should not be exported", encoding="utf-8")
    (run_dir / "iteration-0" / "runtime" / "results" / "coverage.json").write_text('{"totals": {"percent_covered": 75}}', encoding="utf-8")
    (run_dir / "iteration-0" / "runtime" / "app" / "private_source.py").write_text("still private", encoding="utf-8")
    (run_dir / "iteration-0" / "logs" / "pytest.xml").write_text("<testsuites/>", encoding="utf-8")
    (run_dir / "iteration_history.json").write_text('[{"repair_attempt":1}]', encoding="utf-8")
    (run_dir / "problem_ledger.json").write_text('[{"status":"VERIFIED"}]', encoding="utf-8")

    archive_path = collect_artifacts(run_dir, tmp_path / "evidence.zip")

    with zipfile.ZipFile(archive_path) as archive:
        names = set(archive.namelist())
        prompt = archive.read("prompts/analyst_iteration-0.txt").decode("utf-8")
        manifest = json.loads(archive.read("COLLECTED_ARTIFACTS.json"))
    assert "prompts/analyst_iteration-0.txt" in names
    assert "baseline/runtime/results/coverage.json" in names
    assert "iteration-0/runtime/results/coverage.json" in names
    assert "iteration-0/logs/pytest.xml" in names
    assert "iteration-0/runtime/app/private_source.py" not in names
    assert "iteration_history.json" in names
    assert "problem_ledger.json" in names
    assert "baseline/runtime/app/private_source.py" not in names
    assert project_root not in prompt
    assert "private-value" not in prompt
    assert "abcdefghijk" not in prompt
    assert "<PROJECT_PATH>" in prompt
    assert manifest["run_id"] == "run-123"
    assert {item["path"] for item in manifest["files"]} >= {
        "prompts/analyst_iteration-0.txt", "baseline/runtime/results/coverage.json"
    }
