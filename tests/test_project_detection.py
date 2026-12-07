import json

from adapters import AdapterRegistry, available_adapters, detect_project
from adapters.python import PythonAdapter


def test_detects_python_project_and_tests(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "app.py").write_text("def run(): return 1\n", encoding="utf-8")
    (tmp_path / "tests" / "test_app.py").write_text("def test_run(): assert True\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")

    report = detect_project(tmp_path)

    assert report.supported is True
    assert report.adapter == "python"
    assert report.source_files == ["src/app.py"]
    assert report.test_files == ["tests/test_app.py"]
    assert "pyproject.toml" in report.config_files


def test_identifies_javascript_but_does_not_claim_support(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"devDependencies": {"vitest": "1"}}), encoding="utf-8")
    (tmp_path / "index.ts").write_text("export const answer = 42\n", encoding="utf-8")

    report = detect_project(tmp_path)

    assert "TypeScript" in report.languages
    assert "Vitest" in report.frameworks
    assert report.supported is False
    assert report.adapter is None
    assert report.unsupported_reason
    assert report.primary_language == "TypeScript"
    assert report.detected_test_tools == ["vitest"]


def test_registry_reports_only_adapters_with_a_generic_agent_workflow():
    adapters = available_adapters()
    assert adapters == [{"id": "python", "language": "Python", "runner": "pytest", "coverage": "coverage.py", "environment": "docker"}]
    registry = AdapterRegistry([PythonAdapter()])
    assert registry.get("python") is not None
    assert registry.select(type("Info", (), {"primary_language": "Python", "source_files": ["src/main.py"]})()) is not None
    assert registry.select(type("Info", (), {"primary_language": "Rust", "source_files": ["src/lib.rs"]})()) is None


def test_source_language_dominance_is_not_skewed_by_python_test_helpers(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"devDependencies": {"jest": "1"}}), encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "index.ts").write_text("export const answer = 42\n", encoding="utf-8")
    for index in range(4):
        (tmp_path / "tests" / f"test_helper_{index}.py").write_text("def test_helper(): assert True\n", encoding="utf-8")
    result = detect_project(tmp_path)
    assert result.primary_language == "TypeScript"
    assert result.supported is False
    assert "no tests were run" in result.unsupported_reason.lower()


def test_ignores_virtualenv_and_node_modules(tmp_path):
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "hidden.py").write_text("", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "lib.js").write_text("", encoding="utf-8")
    assert detect_project(tmp_path).languages == []


def test_prunes_common_generated_trees_during_inventory(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("def run(): return 1\n", encoding="utf-8")
    generated = tmp_path / "target" / "generated"
    generated.mkdir(parents=True)
    (generated / "ignored.rs").write_text("fn generated() {}\n", encoding="utf-8")
    result = detect_project(tmp_path)
    assert result.languages == ["Python"]
    assert all("target/" not in item for item in result.source_files)


def test_mixed_project_uses_primary_source_adapter_not_test_file_majority(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "index.ts").write_text("export function add(a: number, b: number) { return a+b }\n", encoding="utf-8")
    for i in range(5):
        (tmp_path / "tests" / f"test_helper_{i}.py").write_text("def test_helper(): assert True\n", encoding="utf-8")
    result = detect_project(tmp_path)
    assert result.primary_language == "TypeScript"
    assert not result.supported
    assert "No tests were run" in result.unsupported_reason


def test_detects_frameworks_from_source_and_java_build_metadata(tmp_path):
    (tmp_path / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("Flask>=3\n", encoding="utf-8")
    python_info = detect_project(tmp_path)
    assert "Flask" in python_info.frameworks

    java = tmp_path / "java-project"
    java.mkdir()
    (java / "src").mkdir()
    (java / "src" / "Application.java").write_text("class Application {}\n", encoding="utf-8")
    (java / "pom.xml").write_text("org.springframework.boot spring-boot-starter-test junit\n", encoding="utf-8")
    java_info = detect_project(java)
    assert "Spring Boot" in java_info.frameworks
    assert "JUnit" in java_info.frameworks
    assert "Maven" in java_info.package_managers
    assert java_info.supported is False


def test_detects_python_lockfiles_and_package_managers(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (tmp_path / "Pipfile.lock").write_text("{}\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("def run(): return 1\n", encoding="utf-8")

    report = detect_project(tmp_path)

    assert {"uv.lock", "Pipfile.lock", "pyproject.toml"}.issubset(report.config_files)
    assert "uv" in report.package_managers
    assert "Pipenv" in report.package_managers
