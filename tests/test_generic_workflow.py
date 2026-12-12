import ast
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from adapters.base import ProjectInfo
from adapters.input_sources import materialize_source
from agents.generic_pipeline import (
    _coverage_is_saturated,
    _line_coverage,
    _all_pytest_failure_context,
    _candidate_fingerprint,
    _build_existing_test_context,
    _extract_code,
    _failure_repair_context,
    _focused_source_context,
    _project_configuration_context,
    _merge_retry_tests,
    _undefined_test_names,
    _unimplemented_functions,
    _calls_unimplemented,
    _fallback_analysis_plan,
    _ground_analysis_plan,
    _record_llm_call,
    _record_llm_completion,
    _repair_unambiguous_test_markers,
    _decode_json_object,
    analyze_node,
    critic_node,
    execute_node,
    finalize_node,
    generate_node,
    plan_node,
)
from experiments.review_project_run import review as review_project_run
from graph import generic_workflow
from graph.state import TestingState
from sandbox import dependency_image
from sandbox.dependency_image import build_project_image
from sandbox.generic_runner import (
    _failure_details,
    _pytest_test_failures,
    _summary_count,
    _pytest_test_cases,
    run_in_docker,
    summarize_failure_details,
)
from tools import ollama_json
from tools.critic_schema import deterministic_independence_score, validate_critic_response
from tools.prompt_templates import _compact_static_inventory, build_generic_generation_prompt
from tools.prompt_templates import build_analyst_prompt
from tools.agent_contracts import extract_test_types, validate_generated_test_types
from tools.problem_ledger import build_problem_ledger
from ui.live_status import read_events, summarize_events


def test_langgraph_state_schema_preserves_cli_quality_and_execution_options():
    assert {
        "mutation_testing", "max_mutants", "require_test_type_markers", "min_quality_score",
        "max_repair_attempts", "workflow_timeout_seconds", "max_llm_calls", "workflow_elapsed_seconds",
    }.issubset(TestingState.__annotations__)
    assert "runner_environment" not in TestingState.__annotations__
    assert {"unvalidated_candidate", "scenario_dispositions"}.issubset(TestingState.__annotations__)


def test_generic_langgraph_workflow_resumes_after_sqlite_checkpoint(tmp_path, monkeypatch):
    from langgraph.checkpoint.sqlite import SqliteSaver

    calls = []
    monkeypatch.setattr(generic_workflow, "analyze_node", lambda _state: calls.append("analyze") or {"stage": "analyzed"})
    monkeypatch.setattr(generic_workflow, "plan_node", lambda _state: calls.append("analyst") or {"stage": "planned"})
    monkeypatch.setattr(generic_workflow, "generate_node", lambda _state: calls.append("generator") or {"generated_tests": "def test_x(): assert True", "stage": "generated"})
    monkeypatch.setattr(generic_workflow, "execute_node", lambda _state: calls.append("validation") or {"execution_result": {"exit_code": 0}, "stage": "executed"})
    monkeypatch.setattr(generic_workflow, "critic_node", lambda _state: calls.append("critic") or {"accepted": True, "stage": "criticized"})
    monkeypatch.setattr(generic_workflow, "finalize_node", lambda _state: calls.append("finalize") or {"final_report": {"status": "ACCEPTED"}, "stage": "completed"})
    database = tmp_path / "workflow.sqlite"
    config = {"configurable": {"thread_id": "resume-regression"}}
    initial = {"run_dir": str(tmp_path), "iteration": 0, "max_iterations": 1, "max_repair_attempts": 0,
               "llm_calls": 0, "max_llm_calls": 4, "accepted": False}
    with SqliteSaver.from_conn_string(str(database)) as saver:
        saver.setup()
        interrupted = generic_workflow.build_generic_workflow(checkpointer=saver, interrupt_before=["analyst"])
        interrupted.invoke(initial, config)
        assert calls == ["analyze"]
    with SqliteSaver.from_conn_string(str(database)) as saver:
        saver.setup()
        resumed = generic_workflow.build_generic_workflow(checkpointer=saver)
        assert resumed.get_state(config).next == ("analyst",)
        result = resumed.invoke(None, config)
        assert result["final_report"]["status"] == "ACCEPTED"
    assert calls == ["analyze", "analyst", "generator", "validation", "critic", "finalize"]


def test_generated_test_code_requires_assertive_pytest_function():
    assert "test_value" in _extract_code("```python\ndef test_value():\n    assert 2 == 2\n```")
    with pytest.raises(ValueError, match="no pytest"):
        _extract_code("def helper():\n    return 1")
    with pytest.raises(ValueError, match="collide with existing project tests: test_existing"):
        _extract_code(
            "def test_existing():\n    assert True\n\ndef test_new():\n    assert 1 + 1 == 2\n",
            ["test_existing"],
        )
    auto_imported = _extract_code("def test_raises():\n    with pytest.raises(ValueError):\n        int('x')\n")
    assert auto_imported.startswith("import pytest\n")


def test_pytest_same_method_name_in_distinct_test_classes_is_valid():
    code = (
        "class TestFirst:\n    def test_result(self): assert 1 == 1\n\n"
        "class TestSecond:\n    def test_result(self): assert 2 == 2\n"
    )
    assert "class TestSecond" in _extract_code(code)


def test_generated_name_validation_handles_context_manager_locals_and_test_methods(tmp_path):
    code = (
        "import io\n"
        "class TestStream:\n"
        "    def test_context_binding(self):\n"
        "        with io.StringIO('ok') as user:\n"
        "            assert user.read() == 'ok'\n"
    )
    normalized = _extract_code(code, project_root=tmp_path)
    assert "as user" in normalized


def test_generated_name_validation_still_rejects_unresolved_globals(tmp_path):
    with pytest.raises(ValueError, match="undefined name.*unknown_helper"):
        _extract_code("def test_value(): assert unknown_helper() == 1", project_root=tmp_path)


def test_generated_import_validation_rejects_missing_symbols_from_project_modules(tmp_path):
    (tmp_path / "calculator.py").write_text("def average(values): return sum(values) / len(values)\n", encoding="utf-8")
    with pytest.raises(ValueError, match="imports reference missing project symbols.*add"):
        _extract_code("from calculator import add\ndef test_add(): assert add(1, 2) == 3", project_root=tmp_path)


def test_generated_import_validation_repairs_candidate_only_alias_conflict_from_source_proof(tmp_path):
    (tmp_path / "service.py").write_text("from jose import jwt\n\ndef encode(payload): return jwt.encode(payload, 'secret')\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\ndependencies = ['python-jose>=3']\n", encoding="utf-8")
    corrected = _extract_code("import jwt\ndef test_encode(): assert jwt.encode({}, 'secret')", project_root=tmp_path)
    assert "from jose import jwt" in corrected
    assert "\nimport jwt\n" not in f"\n{corrected}\n"


def test_nested_candidate_import_conflict_is_detected_and_repaired_but_optional_import_is_preserved(tmp_path):
    from agents.generic_pipeline import _generated_import_conflicts, _repair_candidate_import_conflicts

    (tmp_path / "service.py").write_text("from jose import jwt\ndef encode(value): return jwt.encode(value, 'secret')\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\ndependencies = ['python-jose>=3']\n", encoding="utf-8")
    candidate = (
        "def test_token():\n"
        "    def helper():\n"
        "        import jwt\n"
        "        return jwt.encode({'sub': 'a'}, 'secret')\n"
        "    assert helper()\n"
        "\ndef test_optional():\n"
        "    try:\n"
        "        def optional_loader():\n"
        "            import jwt\n"
        "            return jwt\n"
        "    except ImportError:\n"
        "        optional_loader = None\n"
    )
    conflicts = _generated_import_conflicts(ast.parse(candidate), tmp_path)
    assert len(conflicts) == 1 and "import jwt" in conflicts[0]
    corrected = _repair_candidate_import_conflicts(candidate, tmp_path)
    assert corrected and "from jose import jwt" in corrected
    assert "            import jwt" in corrected  # Optional fallback is not rewritten.


def test_pytest_failure_phase_uses_junit_outcome_when_import_occurs_in_test_call():
    from sandbox.generic_runner import _missing_import_modules, _pytest_failure_phase

    assert _pytest_failure_phase("No module named 'jwt'\n    import jwt\n> helper()", "failure", "test_token") == "call"
    assert _pytest_failure_phase("ImportError while importing test module\nNo module named 'jwt'", "error", "test_candidate") == "collection"
    assert _missing_import_modules("pytest output omitted the traceback", [{"detail": "ModuleNotFoundError: No module named 'jwt'"}], []) == ["jwt"]


def test_collection_import_repair_is_deterministic_and_preserves_candidate_assertions(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "service.py").write_text("from jose import jwt\ndef encode(value): return jwt.encode(value, 'secret')\n", encoding="utf-8")
    (project / "pyproject.toml").write_text("[project]\ndependencies = ['python-jose>=3']\n", encoding="utf-8")
    candidate = "import jwt\ndef test_encode_token():\n    token = jwt.encode({'sub': 'a'}, 'secret')\n    assert token\n"
    monkeypatch.setattr("agents.generic_pipeline.ask_llm", lambda *_a, **_k: pytest.fail("No LLM is needed for an unambiguous import correction"))
    result = generate_node({
        "project_path": str(project), "run_dir": str(tmp_path / "run"), "iteration": 1,
        "max_iterations": 2, "llm_calls": 3, "max_llm_calls": 8, "llm_timeout_seconds": 20,
        "generated_tests": candidate, "execution_result": {"execution_status": "collection_error", "generated_import_defects": ["jwt"]},
        "analysis_plan": {"test_plan": []}, "existing_test_names": [], "existing_fixture_names": [],
    })
    assert result["llm_calls"] == 3
    assert "from jose import jwt" in result["generated_tests"]
    assert "assert token" in result["generated_tests"]
    assert result["generator_changes"]["mode"] == "FAILURE_REPAIR"
    trace = result["agent_trace"]
    assert "AST source-proven import repair" in trace["tools_used"]
    assert "configured LLM test generation" not in trace["tools_used"]
    assert result["llm_calls"] == 3


def test_grounded_plan_uses_source_contract_and_real_database_fixture(tmp_path):
    (tmp_path / "repository.py").write_text(
        "from sqlalchemy import select\nfrom sqlalchemy.ext.asyncio import AsyncSession\n"
        "class SqlRepository:\n"
        "    def __init__(self, session: AsyncSession): self.session = session\n"
        "    async def find_by_id(self, key: int):\n"
        "        model = await self.session.get(Record, key)\n"
        "        if model is None:\n            return None\n"
        "        return model.to_entity()\n"
        "    async def find_all(self, customer_id: int | None = None) -> list[Record]:\n"
        "        query = select(Record)\n"
        "        if customer_id is not None:\n            query = query.where(Record.customer_id == customer_id)\n"
        "        return list((await self.session.scalars(query)).all())\n",
        encoding="utf-8",
    )
    intelligence = {
        "branches": [
            {"target": "repository.py::SqlRepository.find_by_id", "condition": "model is None", "evidence": "model is None",
             "then_outcome": {"kind": "return", "expression": "None", "evidence": "return None"}},
            {"target": "repository.py::SqlRepository.find_all", "condition": "customer_id is not None", "evidence": "customer_id is not None",
             "then_outcome": {"kind": "unknown", "expression": "", "evidence": "unknown"},
             "source_excerpt": "if customer_id is not None:\n    query = query.where(Record.customer_id == customer_id)",
             "function_signature": "find_all(self, customer_id: int | None = None) -> list[Record]"},
        ],
        "architecture": {"modules": [{"file": "repository.py", "imports": [{"module": "sqlalchemy"}], "declarations": [
            {"qualified_name": "SqlRepository.__init__", "signature": "__init__(self, session: AsyncSession)"},
        ]}]},
        "fixtures": {"accessible_to_generated_suite": [{"name": "test_session", "resource_kinds": ["database"]}]},
    }
    plan = {"test_plan": [
        {"target": "repository.py::SqlRepository.find_by_id", "evidence": "model is None", "test_type": "unit",
         "expected_behavior": "uncertain", "oracle_confidence": "uncertain", "dependencies": []},
        {"target": "repository.py::SqlRepository.find_all", "evidence": "customer_id is not None", "test_type": "unit",
         "expected_behavior": "uncertain", "oracle_confidence": "uncertain", "dependencies": []},
    ]}
    grounded = _ground_analysis_plan(plan, tmp_path, intelligence)["test_plan"]
    assert [item["oracle_confidence"] for item in grounded] == ["source_evaluated", "source_evaluated"]
    assert all(item["test_type"] == "integration" for item in grounded)
    assert all("test_session" in item["dependencies"] for item in grounded)
    assert "returns None" in grounded[0]["expected_behavior"]
    assert "predicate" in grounded[1]["expected_behavior"]


def test_analyst_context_includes_safe_test_and_dependency_manifests(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\ntestpaths=['tests']\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=do-not-read\n", encoding="utf-8")
    context = _project_configuration_context(tmp_path, ["pyproject.toml", "requirements.txt", ".env"])
    assert "testpaths" in context
    assert "pytest" in context
    assert "SECRET" not in context


def test_retry_replaces_failed_method_inside_existing_test_class():
    previous = "class TestAccount:\n    def test_create(self): assert create() == 1\n    def test_read(self): assert read() is not None\n"
    replacement = "class TestAccount:\n    def test_create(self): assert create() == 2\n"
    merged = _merge_retry_tests(previous, replacement, ["test_create"])
    assert "assert create() == 2" in merged
    assert "def test_read" in merged
    assert "assert create() == 1" not in merged


def test_coverage_extension_keeps_every_passing_generated_test_and_adds_only_new_names():
    previous = (
        "import pytest\n"
        "@pytest.mark.smarttest_unit\ndef test_prime_length_two(): assert check(2) == 'YES'\n"
        "@pytest.mark.smarttest_unit\ndef test_composite_length_four(): assert check(4) == 'NO'\n"
        "@pytest.mark.smarttest_unit\ndef test_overlap(): assert check(1, 5, 2, 4) == 'NO'\n"
        "@pytest.mark.smarttest_unit\ndef test_disjoint(): assert check(1, 2, 3, 4) == 'NO'\n"
    )
    proposed = (
        "import pytest\n"
        "@pytest.mark.smarttest_unit\ndef test_missing_branch(): assert check(2, 5, 3, 4) == 'YES'\n"
    )
    merged = _merge_retry_tests(previous, proposed, [])
    tree = ast.parse(merged)
    names = [node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")]
    assert set(names) == {
        "test_prime_length_two", "test_composite_length_four", "test_overlap",
        "test_disjoint", "test_missing_branch",
    }
    assert "def test_composite_length_four" in merged


def test_generated_test_code_adds_import_for_project_symbol_used_in_fixture(tmp_path):
    (tmp_path / "config.py").write_text("class TestConfig:\n    TESTING = True\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("def create_app(config):\n    return config\n", encoding="utf-8")
    code = _extract_code(
        "import pytest\n"
        "@pytest.fixture\n"
        "def client():\n    return create_app(TestConfig)\n"
        "def test_client(client):\n    assert client is not None\n",
        project_root=tmp_path,
    )
    assert "from config import TestConfig" in code


def test_generated_suite_reuses_project_fixtures_instead_of_shadowing_them():
    normalized = _extract_code(
        "import pytest\n@pytest.fixture\ndef app(): return object()\ndef test_page(app): assert app is not None",
        existing_fixture_names=["app"],
    )
    assert "def app" not in normalized
    assert "def test_page(app)" in normalized


def test_generator_preserves_complete_plan_and_visible_fixture_evidence_at_prompt_tail(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / "tests").mkdir(parents=True)
    (project / "service.py").write_text("def token_value(): return 7\nasync def repository_value(session): return None\n", encoding="utf-8")
    fixture_source = (
        "import pytest\n"
        "@pytest.fixture\n"
        "async def test_session():\n    return 'isolated-session'\n\n"
        "@pytest.fixture\n"
        "async def async_client(test_session):\n    return test_session\n"
    )
    (project / "tests" / "conftest.py").write_text(fixture_source, encoding="utf-8")
    plan = {"test_plan": [
        {"scenario_id": "token-contract", "target": "service.py::token_value", "category": "branch",
         "test_type": "unit", "priority": "high", "expected_behavior": "Return 7.",
         "evidence": "service.py:1", "oracle_confidence": "source_evaluated", "inputs": "no special input"},
        {"scenario_id": "repository-oracle-unclear", "target": "service.py::repository_value", "category": "branch",
         "test_type": "unit", "priority": "medium", "expected_behavior": "The functional oracle is not statically established.",
         "evidence": "service.py:2", "oracle_confidence": "uncertain", "inputs": "no safe input inferred"},
        {"scenario_id": "repository-integration", "target": "service.py::repository_value", "category": "normal",
         "test_type": "integration", "priority": "high", "expected_behavior": "Exercise the repository boundary with its visible async test fixtures.",
         "evidence": "service.py:2", "oracle_confidence": "source_evaluated", "dependencies": ["test_session"]},
    ]}
    intelligence = {"architecture": {"modules": [{"file": "service.py", "declarations": [
        {"name": "token_value", "qualified_name": "token_value"},
        {"name": "repository_value", "qualified_name": "repository_value"},
    ]}]}, "fixtures": {"accessible_to_generated_suite": [
        {"name": "test_session", "path": "tests/conftest.py", "line": 3, "async": True, "scope": "function", "dependencies": []},
        {"name": "async_client", "path": "tests/conftest.py", "line": 7, "async": True, "scope": "function", "dependencies": ["test_session"]},
    ], "module_local_not_reusable": []}}
    prompts = []
    monkeypatch.setattr("agents.generic_pipeline.ask_llm", lambda prompt, **_kwargs: prompts.append(prompt) or
                        "import pytest\nfrom service import token_value, repository_value\n"
                        "@pytest.mark.smarttest_unit\ndef test_token_value():\n    assert token_value() == 7\n\n"
                        "@pytest.mark.smarttest_integration\n@pytest.mark.asyncio\n"
                        "async def test_repository_value(async_client, test_session):\n"
                        "    assert await repository_value(test_session) is None\n")
    generated = generate_node({
        "project_path": str(project), "run_dir": str(tmp_path / "run"), "iteration": 0,
        "max_iterations": 1, "llm_calls": 0, "max_llm_calls": 8, "llm_timeout_seconds": 20,
        "source_context": "source evidence " * 1600, "project_intelligence_context": "broad inventory " * 1400,
        "project_intelligence": intelligence, "analysis_plan": plan, "existing_fixture_names": ["test_session", "async_client"],
        "existing_tests_context": "", "existing_test_names": [], "uncovered_details": [], "require_test_type_markers": True,
        "agent_profiles": {"generator": {"max_prompt_chars": 12_000}},
    })
    assert len(prompts) == 1
    prompt = prompts[0]
    assert len(prompt) <= 12_000
    assert "token-contract" in prompt and "service.py::token_value" in prompt
    assert "repository-oracle-unclear" in prompt and "service.py::repository_value" in prompt
    assert "repository-integration" in prompt and '"test_type":"integration"' in prompt
    assert "async_client" in prompt and "test_session" in prompt
    assert "async def async_client(test_session)" in prompt
    assert "Return 7." in prompt
    assert generated["scenario_dispositions"][0]["status"] == "target_in_candidate_behavior_unverified"
    assert generated["scenario_dispositions"][1]["status"] == "target_in_candidate_behavior_unverified"
    assert generated["scenario_dispositions"][1]["oracle_confidence"] == "uncertain"
    assert generated["scenario_dispositions"][2]["status"] == "target_in_candidate_behavior_unverified"
    assert generated["generated_test_count"] == 2
    assert set(generated["generator_changes"]["project_fixtures_reused"]) == {"async_client", "test_session"}
    assert generated["generation_error"] is None


def test_source_context_prioritizes_uncovered_module_over_alphabetical_prefix(tmp_path):
    (tmp_path / "a.py").write_text("# unrelated first file\n" + "value = 1\n" * 3000, encoding="utf-8")
    target = "def verify_token(value):\n    if value == 'valid':\n        return True\n    return False\n"
    (tmp_path / "z.py").write_text(target, encoding="utf-8")
    context = _focused_source_context(
        tmp_path, {"source_files": ["a.py", "z.py"]},
        [{"file": "z.py", "missing_lines": [3], "missing_branches": [[2, 3]]}],
        limit=1800,
    )
    assert "# Source: z.py" in context
    assert "verify_token" in context
    assert "# Source: a.py" not in context


def test_existing_test_context_includes_relevant_fixtures_and_auth_patterns(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    conftest = tests / "conftest.py"
    auth = tests / "test_auth.py"
    conftest.write_text("import pytest\n@pytest.fixture\ndef client(): return app.test_client()\n", encoding="utf-8")
    auth.write_text("def test_login(client):\n    assert client.post('/login').status_code == 400\n", encoding="utf-8")
    context = _build_existing_test_context(
        tmp_path, [conftest, auth], [{"file": "src/routes/auth.py"}], [], limit=3000,
    )
    assert "def client" in context
    assert "client.post('/login')" in context
    assert context.index("conftest.py") < context.index("test_auth.py")


def test_initial_generation_uses_plan_and_does_not_repair_baseline_failures(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(
        "agents.generic_pipeline.ask_llm",
        lambda *_args, **_kwargs: "def test_generated_case(authenticated):\n    assert authenticated is not None",
    )
    result = generate_node({
        "project_path": str(project), "project_name": "demo", "run_dir": str(tmp_path / "run"),
        "source_context": "def value(): return 1", "baseline_results": {"test_failures": [{
            "classname": "tests.test_auth", "name": "test_login", "detail": "TypeError: dependency call failed",
        }]},
        "existing_test_names": ["test_login"], "existing_fixture_names": ["authenticated", "app"],
        "existing_tests_context": "conftest.py: reusable pytest fixtures: authenticated, app",
        "analysis_plan": {"test_plan": [{"description": "Check configured app behavior"}]},
        "llm_calls": 0, "max_llm_calls": 8, "llm_timeout_seconds": 20,
        "iteration": 0, "max_iterations": 2,
    })
    prompt = (tmp_path / "run" / "prompts" / "generator_iteration-0.txt").read_text(encoding="utf-8")
    assert result["generation_mode"] == "INITIAL_GENERATION"
    assert "mode=INITIAL_GENERATION" in prompt
    assert "authenticated, app" in prompt
    assert "diagnostic only" in prompt
    assert "complete corrected replacement" not in prompt


def test_generator_repairs_unambiguous_missing_pytest_marker_without_llm_repair(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    calls = []
    monkeypatch.setattr("agents.generic_pipeline.ask_llm", lambda *_args, **_kwargs: calls.append("llm") or "def test_value():\n    assert 2 + 2 == 4\n")
    result = generate_node({
        "project_path": str(project), "run_dir": str(tmp_path / "run"),
        "source_context": "def add(a, b): return a + b", "project_intelligence": {},
        "analysis_plan": {"test_plan": [{"test_type": "unit", "category": "normal"}]},
        "require_test_type_markers": True, "existing_test_names": [], "existing_fixture_names": [],
        "llm_calls": 0, "max_llm_calls": 8, "llm_timeout_seconds": 20,
        "iteration": 0, "max_iterations": 1,
    })
    assert calls == ["llm"]
    assert result["stage"] == "generated"
    assert "@pytest.mark.smarttest_unit" in result["generated_tests"]
    assert result["llm_calls"] == 1
    events = [json.loads(line) for line in (tmp_path / "run" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(event["status"] == "deterministic_repair" for event in events)


def test_generator_repairs_marker_on_llm_repair_response_without_a_third_call(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    responses = iter(["No complete test was produced.", "def test_value():\n    assert 2 + 2 == 4\n"])
    calls = []
    def fake_llm(*_args, **_kwargs):
        calls.append("llm")
        return next(responses)
    monkeypatch.setattr("agents.generic_pipeline.ask_llm", fake_llm)
    result = generate_node({
        "project_path": str(project), "run_dir": str(tmp_path / "run"),
        "source_context": "def add(a, b): return a + b", "project_intelligence": {},
        "analysis_plan": {"test_plan": [{"target": "math.py::add", "test_type": "unit"}]},
        "require_test_type_markers": True, "existing_test_names": [], "existing_fixture_names": [],
        "llm_calls": 0, "max_llm_calls": 8, "llm_timeout_seconds": 20,
        "iteration": 0, "max_iterations": 1,
    })
    assert calls == ["llm", "llm"]
    assert result["stage"] == "generated"
    assert "@pytest.mark.smarttest_unit\ndef test_value" in result["generated_tests"]
    assert result["llm_calls"] == 2
    events = [json.loads(line) for line in (tmp_path / "run" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sum(event["status"] == "deterministic_repair" for event in events) == 1


def test_baseline_critic_feedback_is_not_sent_as_generated_test_repair(tmp_path, monkeypatch):
    response = json.dumps({
        "score": 20,
        "dimensions": {"contract": 5, "assertions": 5, "edge_cases": 5, "independence": 5},
        "issues": [{
            "test_name": "test_existing_login", "severity": "major", "category": "source_defect",
            "evidence": "TypeError: dependency call failed", "reason": "Baseline source path failed.",
            "suggestion": "Do not route this to the generated-test writer.",
        }],
        "feedback_for_generator": ["Rewrite the existing login test."],
        "feedback_for_analyst": [], "next_iteration_strategy": "Target an independent uncovered function.",
    })
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: response)
    result = critic_node({
        "run_dir": str(tmp_path), "generated_tests": "def test_new_case():\n    assert 2 + 2 == 4\n",
        "execution_result": {"exit_code": 1, "failed": 1, "errors": 0, "generated_failed": 0,
                             "failure_details": "TypeError: dependency call failed"},
        "existing_test_names": ["test_existing_login"], "coverage_available": False,
        "min_quality_score": 70, "max_llm_calls": 8,
    })
    assert "Rewrite the existing login test." not in result["critic_feedback"]


def test_generation_prompt_stays_within_small_model_context_budget():
    prompt = build_generic_generation_prompt(
        source="def calculate(value):\n    return value + 1\n" * 500,
        uncovered=[
            {
                "file": f"module_{index}.py",
                "missing_lines": list(range(1, 200)),
                "missing_branches": list(range(1, 100)),
                "functions": [{"name": "calculate", "missing_lines": list(range(1, 100)), "missing_branches": list(range(1, 30))}],
            }
            for index in range(100)
        ],
        existing_tests="def test_existing():\n    assert True\n" * 1000,
        existing_test_names=["test_existing"],
        feedback="NameError: TestConfig is not defined\n" + "feedback " * 1000,
        task_context="context " * 1000,
    )
    assert len(prompt) < 12_000
    assert "module_0.py" in prompt
    assert "test_existing" in prompt
    assert "NameError: TestConfig is not defined" in prompt
    assert "FlaskClient" not in prompt
    assert "CSRF/session helpers" not in prompt


def test_deterministic_analyst_inventory_handles_missing_docstrings():
    inventory = _compact_static_inventory("# Source: calc.py\n```python\ndef add(left, right):\n    return left + right\n```")
    assert inventory == [{"module": "calc.py", "imports": [], "declarations": ["add(left, right)"]}]


def test_critic_still_reviews_and_routes_pytest_failures(monkeypatch):
    calls = []
    def unavailable_llm(*args, **_kwargs):
        calls.append(args[0])
        raise RuntimeError("simulated Ollama outage")

    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", unavailable_llm)
    result = critic_node({
        "generated_tests": "def test_bad():\n    assert 1 == 2\ndef test_good():\n    assert 2 == 2\n",
        "execution_result": {"exit_code": 1, "failed": 1, "errors": 0, "generated_failed": 1,
                             "generated_passed": 1, "generated_failed_tests": ["test_bad"],
                             "generated_passed_tests": ["test_good"], "failure_details": "assertion failed"},
        "coverage_before": 10,
        "coverage_after": 10,
    })
    assert calls  # Passing and failing cases both receive semantic review; objective failures still block acceptance.
    assert result["accepted"] is False
    assert result["critic_result"]["heuristic_score"] <= 49
    assert result["critic_result"]["raw_heuristic_score"] > 49
    assert "objective diagnostics retained" in result["critic_result"]["method"]
    assert "assertion failed" in result["critic_feedback"]


def test_critic_skips_semantic_call_when_every_generated_test_failed(tmp_path, monkeypatch):
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: pytest.fail("No semantic LLM call is needed when there are no passing generated tests to assess"))
    result = critic_node({
        "run_dir": str(tmp_path), "generated_tests": "def test_bad():\n    assert 1 == 2\n",
        "execution_result": {"execution_status": "completed_with_failures", "exit_code": 1,
                             "failed": 1, "errors": 0, "generated_failed": 1, "generated_passed": 0,
                             "generated_failed_tests": ["test_bad"], "generated_passed_tests": [],
                             "failure_details": "assertion failed"},
        "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8,
    })
    assert result["llm_calls"] == 0
    assert "every generated test failed" in result["critic_result"]["method"]
    assert result["critic_result"]["accepted"] is False
    assert result["critic_result"]["generated_failed_tests"] == ["test_bad"]


def test_critic_reports_environment_block_as_unevaluable_and_preserves_candidate(tmp_path, monkeypatch):
    from agents.generic_pipeline import _candidate_fingerprint

    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: pytest.fail("Critic LLM must not run without collection evidence"))
    code = "def test_token_roundtrip():\n    assert 1 == 1\n"
    failure = "pydantic_core.ValidationError: DATABASE_URL and SECRET_KEY are required"
    reviewed = critic_node({
        "run_dir": str(tmp_path), "iteration": 0, "generated_tests": code,
        "coverage_before": 84.2, "branch_coverage_before": 50,
        "coverage_after": 0, "branch_coverage_after": 0, "coverage_available": True,
        "execution_result": {
            "execution_status": "environment_error", "exit_code": 4, "collected": 0,
            "collected_tests": 0, "passed": 0, "failed": 0, "errors": 0,
            "generated_passed": 0, "generated_failed": 0, "runner_diagnostic": failure,
            "environment_errors": [failure], "test_failures": [],
        },
        "llm_calls": 1, "max_llm_calls": 8,
    })
    result = reviewed["critic_result"]
    assert result["assessment_status"] == "not_evaluated_no_valid_suite"
    assert result["score"] is None and result["heuristic_score"] is None
    assert result["semantic_score"] is None
    assert result["coverage_status"] == "unavailable"
    assert result["coverage_improved"] is None
    assert result["coverage_comparison_interpretable"] is False
    assert result["line_coverage"] is None and result["branch_coverage"] is None
    assert result["generated_execution_pass_rate"] is None
    assert reviewed["accepted"] is False and reviewed["critic_repair_targets"] == []
    assert reviewed["actionable_generator_targets"] == []
    assert reviewed["best_candidate"] is None
    assert reviewed["unvalidated_candidate"]["generated_tests"] == code
    blocker = next(item for item in reviewed["problem_ledger"] if item["category"] == "ENVIRONMENT_CONFIGURATION")
    assert blocker["status"] == "BLOCKED" and blocker["owner"] == "executor"
    assert _candidate_fingerprint(reviewed["unvalidated_candidate"]["generated_tests"]) == reviewed["unvalidated_candidate"]["candidate_fingerprint"]
    assert generic_workflow._retry_or_finish({**reviewed, "execution_result": {
        "execution_status": "environment_error", "exit_code": 4, "collected": 0,
        "runner_diagnostic": failure,
    }, "iteration": 0, "max_iterations": 3}) == "finalize"
    finalized = finalize_node({
        **reviewed, "run_id": "environment-blocked", "run_dir": str(tmp_path / "final"),
        "execution_result": {
            "execution_status": "environment_error", "exit_code": 4, "collected": 0, "collected_tests": 0,
            "runner_diagnostic": failure, "environment_errors": [failure],
        },
        "baseline_results": {"exit_code": 0, "execution_status": "completed", "collected": 24},
        "coverage_before": 84.2, "branch_coverage_before": 50, "coverage_available": True,
        "iteration_history": reviewed["iteration_history"], "errors": [], "llm_calls": 1,
    })["final_report"]
    assert Path(finalized["unvalidated_generated_tests_file"]).read_text(encoding="utf-8") == code
    assert finalized["coverage_after"] is None
    assert finalized["error_attribution"]["category"] == "environment_configuration"


def test_critic_daily_quota_suspends_workflow_instead_of_routing_repair(tmp_path, monkeypatch):
    from tools.llm_provider import LLMProviderRequestError

    def daily_quota(*_args, **_kwargs):
        raise LLMProviderRequestError(429, {"message": "Token per day limit reached"})

    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", daily_quota)
    result = critic_node({
        "run_dir": str(tmp_path), "generated_tests": "def test_value():\n    assert 2 + 2 == 4\n",
        "execution_result": {"execution_status": "passed", "exit_code": 0, "passed": 1, "failed": 0,
                             "generated_passed": 1, "generated_failed": 0,
                             "generated_passed_tests": ["test_value"], "generated_failed_tests": []},
        "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8,
    })

    assert result["provider_suspension"]["kind"] == "TPD"
    assert result["critic_result"]["assessment_status"] == "uncertain"
    assert generic_workflow._retry_or_finish({**result, "repair_attempt": 0, "iteration": 0}) == "finalize"


def test_critic_uses_deterministic_evidence_without_costly_json_repair_by_default(tmp_path, monkeypatch):
    valid = json.dumps({
        "score": 80,
        "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20},
        "issues": [], "summary": "Sound test.", "feedback_for_generator": [],
        "feedback_for_analyst": [], "next_iteration_strategy": "Continue with uncovered branches.",
    })
    answers = iter(["{invalid JSON"])
    prompts = []
    call_options = []

    def fake_review(prompt, **kwargs):
        prompts.append(prompt)
        call_options.append(kwargs)
        return next(answers)

    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", fake_review)
    result = critic_node({
        "run_dir": str(tmp_path), "generated_tests": "def test_value():\n    assert 2 + 2 == 4\n",
        "execution_result": {"execution_status": "passed", "exit_code": 0, "passed": 1, "failed": 0,
                             "generated_passed": 1, "generated_failed": 0},
        "coverage_available": False, "min_quality_score": 70,
        "llm_calls": 0, "max_llm_calls": 8, "iteration": 0,
    })
    assert len(prompts) == 1
    assert result["critic_result"]["semantic_score"] is None
    assert result["critic_result"]["assessment_status"] == "uncertain"
    assert "schema" in result["critic_result"]["critic_schema_error"].lower() or "json" in result["critic_result"]["critic_schema_error"].lower()
    assert result["llm_calls"] == 1


def test_problem_ledger_routes_baseline_reproductions_away_from_generator():
    baseline = {"test_failures": [{"name": "test_existing", "detail": "TypeError: library call failed"}]}
    execution = {
        "generated_failed_tests": ["test_source_reproducer", "test_bad_assertion"],
        "generated_passed_tests": [],
        "test_failures": [
            {"classname": "smarttest_generated.test_generated", "name": "test_source_reproducer", "detail": "TypeError: library call failed"},
            {"classname": "smarttest_generated.test_generated", "name": "test_bad_assertion", "detail": "AssertionError: assert 1 == 2"},
        ],
    }
    tasks, baseline_names = build_problem_ledger(execution=execution, baseline=baseline, iteration=0)
    source_task = next(task for task in tasks if task["test"] == "test_source_reproducer")
    assertion_task = next(task for task in tasks if task["test"] == "test_bad_assertion")
    assert baseline_names == ["test_source_reproducer"]
    assert source_task["category"] == "BASELINE_SIGNATURE_MATCH"
    assert source_task["owner"] == "generator"
    assert source_task["status"] == "ASSIGNED"
    assert "compare traceback source frames" in source_task["expected_action"]
    assert assertion_task["owner"] == "generator"
    assert assertion_task["status"] == "ASSIGNED"


def test_ast_source_placeholder_detection_and_ledger_blocking(tmp_path):
    (tmp_path / "calculator.py").write_text('def implemented(x):\n    return x + 1\n\ndef empty(x):\n    pass\n\ndef todo():\n    raise NotImplementedError()\n', encoding="utf-8")
    placeholders = _unimplemented_functions(tmp_path, ["calculator.py"])
    assert {item["name"] for item in placeholders} == {"empty", "todo"}
    tree = ast.parse("def test_empty():\n    assert empty(2) == 2\n")
    test_node = next(node for node in tree.body if isinstance(node, ast.FunctionDef))
    assert _calls_unimplemented(test_node, placeholders) == ["empty"]
    tasks, _ = build_problem_ledger(
        execution={"generated_failed_tests": ["test_empty"], "unrepairable_generated_tests": ["test_empty"],
                   "test_failures": [{"name": "test_empty", "generated": True, "detail": "AssertionError: assert None == 2"}]},
    )
    task = next(item for item in tasks if item["test"] == "test_empty")
    assert task["category"] == "SOURCE_DEFECT" and task["status"] == "BLOCKED" and task["owner"] == "critic"


def test_fallback_plan_skips_unimplemented_source_functions(tmp_path):
    (tmp_path / "calculator.py").write_text("def add(a, b): return a + b\ndef divide(a, b): pass\n", encoding="utf-8")
    plan = _fallback_analysis_plan({"project_path": str(tmp_path), "project_info": {"name": "calc", "source_files": ["calculator.py"]}})
    targets = [item["target"] for item in plan["test_plan"]]
    assert targets == ["calculator.py::add"]


def test_analyst_skips_llm_when_best_candidate_has_no_measurable_gap(tmp_path, monkeypatch):
    from agents.generic_pipeline import plan_node
    source = tmp_path / "app.py"
    source.write_text("def value():\n    return 7\n", encoding="utf-8")
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: pytest.fail("No objective; Analyst LLM must not be called"))
    result = plan_node({
        "project_path": str(tmp_path), "project_name": "small", "run_dir": str(tmp_path / "run"),
        "project_info": {"name": "small", "source_files": ["app.py"]}, "source_context": source.read_text(),
        "project_intelligence": {"architecture": {"modules": []}, "branches": []},
        "best_candidate": {"execution": {"coverage": {"totals": {"percent_statements_covered": 100, "percent_branches_covered": 100}}}},
        "coverage_saturated": True, "iteration": 1, "llm_calls": 2,
        "problem_ledger": [], "analyst_feedback": ["Unstructured recommendation with no grounded repair target."],
    })
    assert result["test_plan"] == []
    assert result["analyst_no_actionable_work"] is True
    assert any("skip redundant Analyst planning" in action for action in result["agent_trace"]["actions"])


def test_llm_call_artifact_records_per_call_duration_and_outcome(tmp_path):
    index = _record_llm_call(tmp_path, "critic", 1, prompt_chars=127, max_output_tokens=650)
    _record_llm_completion(tmp_path, index, 2.75, "completed")
    call = json.loads((tmp_path / "llm_calls.json").read_text(encoding="utf-8"))["calls"][0]
    assert call["agent"] == "critic" and call["iteration"] == 1
    assert call["duration_seconds"] == 2.75 and call["outcome"] == "completed"
    assert call["prompt_chars"] == 127 and call["max_output_tokens"] == 650
    assert call["response_chars"] is None and call["output_tokens"] is None


def test_generated_test_type_markers_are_explicit_and_class_aware():
    source = (
        "import pytest\n"
        "@pytest.mark.smarttest_unit\ndef test_parse(): assert True\n"
        "class TestApi:\n"
        "    @pytest.mark.smarttest_integration\n"
        "    def test_route(self, client): assert client is not None\n"
    )
    assert extract_test_types(source) == {"test_parse": "unit", "TestApi::test_route": "integration"}
    assert validate_generated_test_types(source) == extract_test_types(source)
    with pytest.raises(ValueError, match="exactly one"):
        validate_generated_test_types("import pytest\n@pytest.mark.unit\ndef test_untyped(): assert True\n")


def test_missing_pytest_markers_are_repaired_only_from_unambiguous_analyst_plan():
    state = {"require_test_type_markers": True, "analysis_plan": {"test_plan": [
        {"test_type": "unit", "target": "billing::calculate"},
    ]}}
    source = '"""generated tests"""\nfrom __future__ import annotations\n\ndef test_calculate():\n    assert True\n'
    repaired = _repair_unambiguous_test_markers(source, state)
    assert repaired is not None
    assert repaired.index("from __future__ import annotations") < repaired.index("import pytest")
    assert "@pytest.mark.smarttest_unit\ndef test_calculate" in repaired
    assert validate_generated_test_types(repaired) == {"test_calculate": "unit"}
    class_source = (
        "import pytest\nclass TestValue:\n"
        "    @pytest.mark.smarttest_unit\n    def test_existing(self): assert True\n"
        "    def test_missing(self): assert True\n"
    )
    class_repaired = _repair_unambiguous_test_markers(class_source, state)
    assert class_repaired is not None
    assert class_repaired.count("@pytest.mark.smarttest_unit") == 2
    assert validate_generated_test_types(class_repaired) == {"TestValue::test_existing": "unit", "TestValue::test_missing": "unit"}
    state["analysis_plan"]["test_plan"].append({"test_type": "integration", "target": "api::route"})
    assert _repair_unambiguous_test_markers(source, state) is None


def test_missing_marker_uses_called_scenario_when_analyst_plan_has_mixed_test_types():
    source = """from service import TaskService

def test_create_title():
    service = TaskService()
    service.create("valid")
"""
    state = {
        "require_test_type_markers": True,
        "analysis_plan": {"test_plan": [
            {"target": "service.py::TaskService.create", "test_type": "unit"},
            {"target": "app.py::create_task", "test_type": "integration"},
        ]},
    }
    repaired = _repair_unambiguous_test_markers(source, state)
    assert repaired is not None
    assert "@pytest.mark.smarttest_unit\ndef test_create_title" in repaired
    assert "smarttest_integration" not in repaired
    assert 'service.create("valid")' in repaired


def test_unambiguous_plan_corrects_a_wrong_existing_test_type_marker():
    source = """import pytest
from repository import SqlRepository

@pytest.mark.smarttest_unit
async def test_missing_row(test_session):
    repo = SqlRepository(test_session)
    assert await repo.find_by_id(404) is None
"""
    state = {"require_test_type_markers": True, "analysis_plan": {"test_plan": [
        {"target": "repository.py::SqlRepository.find_by_id", "test_type": "integration"},
    ]}}
    repaired = _repair_unambiguous_test_markers(source, state)
    assert repaired is not None
    assert "@pytest.mark.smarttest_integration" in repaired
    assert "@pytest.mark.smarttest_unit" not in repaired


def test_junit_generated_results_keep_unit_or_integration_type(tmp_path):
    report = tmp_path / "pytest.xml"
    report.write_text(
        '<testsuite><testcase classname="smarttest_generated.test_suite" name="test_unit" file="test_suite.py" />'
        '<testcase classname="smarttest_generated.test_suite" name="test_integration" file="test_suite.py" /></testsuite>',
        encoding="utf-8",
    )
    cases = _pytest_test_cases(report, generated_file_name="test_suite.py", generated_test_types={"test_unit": "unit", "test_integration": "integration"})
    assert [item["test_type"] for item in cases] == ["unit", "integration"]


def test_analyst_json_extraction_uses_first_complete_object():
    assert _decode_json_object('```json\n{"project_summary":"ok","nested":{"x":1}}\n``` trailing') == {"project_summary": "ok", "nested": {"x": 1}}
    with pytest.raises(ValueError, match="incomplete or invalid"):
        _decode_json_object('{"modules_analysis":[{"name":"module"}],"test_plan":[{"description":"cut off"')


def test_analyst_contract_repairs_scenario_schema_deterministically():
    from tools.agent_contracts import validate_project_analysis
    plan = validate_project_analysis({
        "test_plan": [
            {"description": "Valid legacy scenario", "expected_behavior": "Returns 1", "target": "a.py::f"},
            {"description": "Missing expected result", "target": "a.py::g"},
            {"description": "Bad classification", "expected_behavior": "?", "test_type": "e2e"},
        ],
    })
    assert len(plan["test_plan"]) == 1
    assert plan["test_plan"][0]["test_type"] == "unit"
    assert len(plan["validation_warnings"]) == 3


def test_critic_sends_only_actionable_generated_failures_to_generator(tmp_path, monkeypatch):
    review = {
        "score": 60, "dimensions": {"contract": 15, "assertions": 15, "edge_cases": 15, "independence": 15},
        "issues": [
            {"test_name": "test_source_reproducer", "severity": "major", "category": "test_defect",
             "evidence": "TypeError: library call failed", "reason": "The observed source call fails.",
             "suggestion": "Classify the source issue."},
            {"test_name": "test_bad_assertion", "severity": "major", "category": "test_defect",
             "evidence": "assert 1 == 2", "reason": "The expected value contradicts the assertion.",
             "suggestion": "Correct the expected value from the source contract."},
        ],
        "summary": "One test defect and one baseline source issue.", "feedback_for_generator": ["unscoped text"],
        "feedback_for_analyst": [], "next_iteration_strategy": "repair",
    }
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: json.dumps(review))
    generated = "def test_source_reproducer():\n    call_source()\n\ndef test_bad_assertion():\n    assert 1 == 2\n"
    execution = {
        "execution_status": "completed_with_failures", "exit_code": 1,
        "passed": 0, "failed": 2, "errors": 0, "generated_passed": 0, "generated_failed": 2,
        "generated_failed_tests": ["test_source_reproducer", "test_bad_assertion"],
        "test_failures": [
            {"classname": "smarttest_generated.test_generated", "name": "test_source_reproducer", "detail": "TypeError: library call failed"},
            {"classname": "smarttest_generated.test_generated", "name": "test_bad_assertion", "detail": "AssertionError: assert 1 == 2"},
        ],
    }
    result = critic_node({
        "run_dir": str(tmp_path), "iteration": 0, "generated_tests": generated,
        "execution_result": execution,
        "baseline_results": {"test_failures": [{"name": "test_existing", "detail": "TypeError: library call failed"}]},
        "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8,
    })
    assert set(result["actionable_generator_targets"]) == {"test_source_reproducer", "test_bad_assertion"}
    assert result["generator_feedback"]
    assert any("test_source_reproducer" in message for message in result["generator_feedback"])
    source_task = next(task for task in result["problem_ledger"] if task["test"] == "test_source_reproducer")
    assert source_task["status"] == "ASSIGNED"
    assert source_task["category"] == "BASELINE_SIGNATURE_MATCH"
    assert (tmp_path / "problem_ledger.json").is_file()


def test_problem_ledger_verifies_a_repaired_test_only_after_pytest_passes():
    previous, _ = build_problem_ledger(
        execution={"generated_failed_tests": ["test_repaired"], "test_failures": [
            {"classname": "smarttest_generated", "name": "test_repaired", "detail": "AssertionError: assert 1 == 2"}
        ]},
        iteration=0,
    )
    resolved, _ = build_problem_ledger(
        execution={"generated_passed_tests": ["test_repaired"], "generated_failed_tests": [], "test_failures": []},
        previous=previous, iteration=1,
    )
    task = next(task for task in resolved if task["test"] == "test_repaired")
    assert task["status"] == "VERIFIED"
    assert "passed" in task["verification"]


def test_problem_ledger_keeps_critic_issue_open_while_it_repeats():
    previous = []
    issue = {"test_name": "test_value", "category": "TEST_DEFECT", "reason": "bad expectation",
             "suggestion": "check expected value", "evidence": "assert result == 4"}
    # Derive the stable ID from the same finding, then rerun with it in history.
    first, _ = build_problem_ledger(
        execution={"generated_passed_tests": ["test_value"]}, critic_issues=[issue], iteration=0,
    )
    previous.append(first[0])
    current, _ = build_problem_ledger(
        execution={"generated_passed_tests": ["test_value"]}, critic_issues=[issue], previous=previous, iteration=1,
    )
    task = next(task for task in current if task["test"] == "test_value")
    assert task["status"] == "IN_PROGRESS"
    assert task["verification"] == "not yet verified"


def test_problem_ledger_verifies_critic_issue_only_after_later_clearance():
    issue = {"test_name": "test_value", "category": "TEST_DEFECT", "reason": "bad expectation",
             "suggestion": "check expected value", "evidence": "assert result == 4"}
    previous, _ = build_problem_ledger(
        execution={"generated_passed_tests": ["test_value"]}, critic_issues=[issue], iteration=0,
    )
    current, _ = build_problem_ledger(
        execution={"generated_passed_tests": ["test_value"]}, previous=previous, iteration=1,
    )
    task = next(task for task in current if task["id"] == previous[0]["id"])
    assert task["status"] == "VERIFIED"
    assert "critic no longer reports" in task["verification"]


def test_critic_node_records_semantic_issues_as_critic_owned(tmp_path, monkeypatch):
    response = {
        "score": 80, "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20},
        "issues": [{"test_name": "test_value", "severity": "major", "category": "test_defect",
                    "evidence": "assert value() == 3", "reason": "expected value conflicts with source behavior",
                    "suggestion": "check the source contract"}],
        "summary": "Review finding", "feedback_for_generator": [], "feedback_for_analyst": [],
        "next_iteration_strategy": "repair",
    }
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: json.dumps(response))
    result = critic_node({
        "run_dir": str(tmp_path), "iteration": 0,
        "generated_tests": "def test_value():\n    assert value() == 3\n",
        "source_context": "def value(): return 4",
        "execution_result": {"exit_code": 0, "execution_status": "completed", "generated_passed": 1,
                             "generated_failed": 0, "generated_passed_tests": ["test_value"]},
        "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8,
    })
    task = next(item for item in result["problem_ledger"] if item["test"] == "test_value")
    assert task["source"] == "critic"
    assert task["status"] == "IN_PROGRESS"
    assert task["verification"] == "not yet verified"


def test_problem_ledger_closes_critic_finding_only_after_critic_clears_it():
    previous = [{
        "id": "old-critic-finding", "category": "TEST_DEFECT", "priority": "MAJOR",
        "owner": "generator", "file": "", "test": "test_value", "diagnosis": "old concern",
        "context": "", "tools": [], "expected_action": "review", "action_result": "",
        "status": "IN_PROGRESS", "attempts": 1, "first_iteration": 0, "last_iteration": 0,
        "verification": "not yet verified", "source": "critic",
    }]
    current, _ = build_problem_ledger(
        execution={"generated_passed_tests": ["test_value"], "generated_failed_tests": [], "test_failures": []},
        previous=previous, iteration=1,
    )
    task = next(task for task in current if task["id"] == "old-critic-finding")
    assert task["status"] == "VERIFIED"
    assert "critic no longer reports" in task["verification"]


def test_repeated_candidate_stops_after_no_objective_improvement(monkeypatch):
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("critic unavailable")))
    source = "def test_bad():\n    assert 1 == 2\n"
    state = {
        "generated_tests": source,
        "execution_result": {
            "exit_code": 1, "failed": 1, "generated_failed": 1,
            "generated_failed_tests": ["test_bad"], "failure_details": "assertion failed",
        },
        "coverage_before": 10, "coverage_after": 10,
    }
    first = critic_node(state)
    second = critic_node({**state, **first})

    assert _candidate_fingerprint("def test_x(): assert 1 == 2") == _candidate_fingerprint("def test_x():\n    assert 1 == 2\n")
    assert first["stagnated"] is False
    assert second["stagnated"] is True
    assert generic_workflow._retry_or_finish({"stagnated": True, "iteration": 1, "max_iterations": 5}) == "finalize"
    assert generic_workflow._retry_or_finish({"llm_calls": 8, "max_llm_calls": 8, "iteration": 1, "max_iterations": 5}) == "finalize"


def test_uncertain_critic_does_not_block_a_grounded_test_repair():
    assert generic_workflow._retry_or_finish({
        "critic_uncertain": True, "critic_repair_targets": ["test_boundary"],
        "actionable_generator_targets": ["test_boundary"], "repair_attempt": 0,
        "max_repair_attempts": 2, "llm_calls": 1, "max_llm_calls": 8,
        "iteration": 0, "max_iterations": 3,
        "execution_result": {"execution_status": "passed", "generated_failed_tests": []},
    }) == "repair"


def test_uncertainty_without_a_grounded_objective_stops_without_regeneration():
    assert generic_workflow._retry_or_finish({
        "critic_uncertain": True, "best_candidate": {"fingerprint": "candidate"},
        "llm_calls": 1, "max_llm_calls": 8, "iteration": 0, "max_iterations": 3,
        "execution_result": {"execution_status": "passed"},
    }) == "finalize"


def test_retry_does_not_replan_without_targets_even_when_no_best_candidate_exists(tmp_path):
    state = {
        "critic_repair_targets": [], "actionable_generator_targets": [], "mutation_repair_targets": [],
        "execution_result": {"execution_status": "no_tests_collected", "generated_failed_tests": []},
        "run_dir": str(tmp_path), "llm_calls": 2, "max_llm_calls": 8, "iteration": 0, "max_iterations": 3,
    }
    assert generic_workflow._retry_or_finish(state) == "finalize"

    # The same no-target case must not silently start another Analyst pass
    # simply because a best_candidate checkpoint has not yet been established.
    no_candidate = {**state, "execution_result": {"execution_status": "passed"}}
    assert generic_workflow._retry_or_finish(no_candidate) == "finalize"
    assert json.loads((tmp_path / "stop_reason.json").read_text(encoding="utf-8"))["reason"] == "no_actionable_objective"


def test_failed_generated_test_remains_repairable_when_semantic_critic_is_uncertain():
    assert generic_workflow._retry_or_finish({
        "critic_uncertain": True, "actionable_generator_targets": ["test_generated"],
        "repair_attempt": 0, "max_repair_attempts": 2, "llm_calls": 1,
        "max_llm_calls": 8, "iteration": 0, "max_iterations": 3,
        "execution_result": {"execution_status": "completed_with_failures",
                             "generated_failed_tests": ["test_generated"]},
    }) == "repair"


def test_environment_labeled_generated_failure_routes_only_when_critic_has_exact_candidate_target(tmp_path):
    from graph.generic_workflow import _retry_or_finish

    state = {
        "critic_repair_targets": ["test_bad"], "actionable_generator_targets": [],
        "repair_attempt": 0, "max_repair_attempts": 2, "llm_calls": 1, "max_llm_calls": 8,
        "iteration": 0, "max_iterations": 3, "run_dir": str(tmp_path),
        "execution_result": {"execution_status": "environment_error", "environment_errors": [],
                             "generated_failed_tests": ["test_bad"], "repairable_generated_failures": ["test_bad"]},
    }
    assert _retry_or_finish(state) == "repair"
    assert _retry_or_finish({**state, "critic_repair_targets": []}) == "repair"
    infra = {**state, "execution_result": {"execution_status": "environment_error", "environment_errors": ["Docker daemon unavailable"]}}
    assert _retry_or_finish(infra) == "finalize"


def test_generator_duplicate_guard_reuses_prior_result_before_docker(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    state = {"run_dir": str(run_dir), "iteration": 1, "candidate_repeated": True}
    assert generic_workflow._after_generation(state) == "finalize"
    reason = json.loads((run_dir / "stop_reason.json").read_text(encoding="utf-8"))
    assert reason["reason"] == "duplicate_candidate_no_improvement"
    event = json.loads((run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert event["node"] == "candidate_guard"


def test_global_workflow_timeout_stops_next_agent_and_records_error(tmp_path):
    called = []
    wrapped = generic_workflow._safe(lambda _state: called.append(True) or {})
    result = wrapped({
        "run_dir": str(tmp_path), "workflow_started_at": "2000-01-01T00:00:00+00:00",
        "workflow_timeout_seconds": 60, "iteration": 0, "errors": [],
    })
    assert not called
    assert "Global workflow timeout" in result["run_error"]
    events = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events[-1]["status"] == "failed"


def test_docker_preparation_failure_is_attributed_as_infrastructure_blocker(tmp_path):
    class NetworkBuildFailure(RuntimeError):
        category = "network"
        phase = "dependency_image"
        retryable = True

    def fail(_state):
        raise NetworkBuildFailure("TLS handshake timeout after bounded retries")

    result = generic_workflow._safe(fail)({"run_dir": str(tmp_path), "iteration": 0, "errors": []})
    assert result["run_blocker"] == {
        "category": "network", "phase": "dependency_image", "retryable": True,
        "message": "TLS handshake timeout after bounded retries",
    }
    event = json.loads((tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert event["error_category"] == "network"
    assert event["failure_phase"] == "dependency_image"
    report = finalize_node({
        "run_dir": str(tmp_path / "report"), "run_id": "blocked-build", "run_error": result["run_error"],
        "run_blocker": result["run_blocker"], "llm_calls": 0, "max_llm_calls": 8,
        "iteration_history": [], "coverage_available": False, "errors": [],
    })["final_report"]
    assert report["outcome"] == "technical_block"
    assert report["error_attribution"]["category"] == "network"


def test_invalid_generated_output_reaches_critic_instead_of_ending_workflow(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr("agents.generic_pipeline.ask_llm", lambda *_args, **_kwargs: "def test_existing(): assert True")
    generated = generate_node({
        "project_path": str(project), "run_dir": str(tmp_path / "run"), "source_context": "def value(): return 1",
        "existing_test_names": ["test_existing"], "llm_calls": 0, "max_llm_calls": 8,
        "llm_timeout_seconds": 20, "iteration": 0, "max_iterations": 2,
    })
    assert generated["stage"] == "generation_invalid"
    assert generated["execution_result"]["execution_status"] == "generation_error"

    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))
    reviewed = critic_node({
        **generated, "run_dir": str(tmp_path / "run"), "source_context": "def value(): return 1",
        "llm_calls": generated["llm_calls"], "max_llm_calls": 8, "max_iterations": 2,
    })
    assert "collide with existing project tests" in reviewed["critic_feedback"]
    assert reviewed["critic_result"]["accepted"] is False
    assert reviewed["critic_result"]["assessment_status"] == "not_evaluated_no_valid_suite"
    assert reviewed["best_candidate"] is None


def test_unexecuted_generation_error_does_not_stagnate_or_replace_best_candidate(tmp_path, monkeypatch):
    from agents.generic_pipeline import _candidate_fingerprint

    code = "def test_value():\n    assert 1 == 1\n"
    fingerprint = _candidate_fingerprint(code)
    best = {"generated_tests": code, "critic": {"score": 80}, "execution": {"exit_code": 0}}
    execution = {
        "execution_status": "generation_error", "exit_code": 1,
        "generation_errors": ["ValueError: Generated tests reference undefined name(s): pytest."],
        "generated_failed": 0, "generated_passed": 0,
    }
    reviewed = critic_node({
        "run_dir": str(tmp_path), "iteration": 0, "repair_attempt": 2,
        "generated_tests": code, "execution_result": execution,
        "best_candidate": best, "candidate_fingerprints": [fingerprint],
        "max_iterations": 2, "max_repair_attempts": 2,
        "coverage_available": False, "llm_calls": 0, "max_llm_calls": 24,
    })
    assert reviewed["critic_result"]["assessment_status"] == "not_evaluated_no_valid_suite"
    assert reviewed["critic_result"]["stagnated"] is False
    assert reviewed["stagnated"] is False
    assert reviewed["best_candidate"] is best
    assert reviewed["candidate_fingerprints"] == [fingerprint]
    route = generic_workflow._retry_or_finish({
        **reviewed, "execution_result": execution, "iteration": 0,
        "max_iterations": 2, "repair_attempt": 2, "max_repair_attempts": 2,
        "max_llm_calls": 24, "llm_calls": reviewed["llm_calls"],
    })
    assert route == "retry"


def test_analyst_replans_from_current_execution_and_uncovered_branches(tmp_path, monkeypatch):
    response = json.dumps({
        "project_summary": "A small service with a branch not yet covered.",
        "test_plan": [{"scenario_id": "prior-scenario", "description": "Exercise invalid input.", "target": "app.py::parse", "inputs": "invalid string", "expected_behavior": "Raises ValueError", "priority": "high", "evidence": "explicit raise ValueError", "category": "exception"}],
    })
    prompts = []
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda prompt, **_kwargs: prompts.append(prompt) or response)
    result = plan_node({
        "project_path": str(tmp_path), "project_name": "service", "run_dir": str(tmp_path / "run"),
        "project_info": {"source_files": ["app.py"]}, "source_context": "def parse(value):\n    if not value: raise ValueError()",
        "existing_tests_context": "test files: tests/test_app.py", "baseline_results": {"collected": 1},
        "execution_result": {"execution_status": "collection_error", "collection_errors": [{"detail": "ImportError"}]},
        "uncovered_details": [{"file": "app.py", "missing_lines": [4], "missing_branches": [2]}],
        "analysis_plan": {"test_plan": [{"scenario_id": "old-scenario"}]}, "iteration": 1,
        "llm_timeout_seconds": 20, "llm_calls": 1, "max_llm_calls": 8,
    })
    assert result["analysis_plan"]["test_plan"][0]["scenario_id"] == "prior-scenario"
    assert "old-scenario" in prompts[0]
    assert "collection_error" in prompts[0]
    assert '"missing_branches":[2]' in prompts[0]


def test_analyst_uses_deterministic_plan_without_json_repair_by_default(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("def parse(value):\n    if value < 0: raise ValueError()\n    return value\n", encoding="utf-8")
    answers = iter(["{broken"])
    prompts = []
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda prompt, **_kwargs: prompts.append(prompt) or next(answers))
    result = plan_node({
        "project_path": str(tmp_path), "project_name": "service", "run_dir": str(tmp_path / "run"),
        "project_info": {"source_files": ["app.py"]}, "source_context": "def parse(value):\n    if value < 0: raise ValueError()",
        "existing_tests_context": "fixtures: client", "baseline_results": {}, "uncovered_details": [],
        "iteration": 0, "llm_timeout_seconds": 20, "llm_calls": 0, "max_llm_calls": 6,
    })
    assert len(prompts) == 1
    assert result["analysis_plan"]["test_plan"]
    assert result["llm_calls"] == 1
    assert not (tmp_path / "run" / "prompts" / "analyst_response_iteration-0_repair.json").exists()


def test_analyst_skips_llm_when_regex_branch_oracle_is_source_evaluated(tmp_path, monkeypatch):
    from tools.project_intelligence import build_project_intelligence

    source = tmp_path / "solution.py"
    source.write_text("import re\ndef valid(text):\n    pattern = '^[a-z]+_[a-z]+$'\n    if re.search(pattern, text):\n        return True\n    return False\n", encoding="utf-8")
    project_info = {"name": "regex_project", "source_files": ["solution.py"], "config_files": []}
    intelligence = build_project_intelligence(tmp_path, project_info, [], [{"file": "solution.py", "missing_lines": [6]}])
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: pytest.fail("Analyst LLM should be skipped for a source-evaluated branch plan"))
    result = plan_node({
        "project_path": str(tmp_path), "project_name": "regex_project", "run_dir": str(tmp_path / "run"),
        "project_info": project_info, "project_intelligence": intelligence,
        "project_intelligence_context": "AST regex branch sample", "source_context": source.read_text(encoding="utf-8"),
        "uncovered_details": [{"file": "solution.py", "missing_lines": [6], "missing_branches": [[5, 6]]}],
        "baseline_results": {"collected": 1}, "iteration": 0, "llm_calls": 0,
    })
    assert result["llm_calls"] == 0
    assert result["analysis_plan"]["test_plan"][0]["inputs"] == '{"text": "a"}'
    assert any("AST branch evidence" in action for action in result["agent_trace"]["actions"])


def test_tool_first_can_be_disabled_for_a_controlled_analyst_ablation(tmp_path, monkeypatch):
    from tools.project_intelligence import build_project_intelligence

    source = tmp_path / "solution.py"
    source.write_text("import re\ndef valid(text):\n    pattern = '^[a-z]+_[a-z]+$'\n    if re.search(pattern, text):\n        return True\n    return False\n", encoding="utf-8")
    info = {"name": "regex_project", "source_files": ["solution.py"], "config_files": []}
    intelligence = build_project_intelligence(tmp_path, info, [], [{"file": "solution.py", "missing_lines": [6]}])
    calls = []
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda prompt, **_kwargs: calls.append(prompt) or json.dumps({"project_summary": "Reviewed", "test_plan": []}))
    result = plan_node({
        "project_path": str(tmp_path), "project_name": "regex_project", "run_dir": str(tmp_path / "run"),
        "project_info": info, "project_intelligence": intelligence, "project_intelligence_context": "AST regex branch sample",
        "source_context": source.read_text(encoding="utf-8"), "uncovered_details": [{"file": "solution.py", "missing_lines": [6], "missing_branches": [[5, 6]]}],
        "baseline_results": {"collected": 1}, "iteration": 0, "llm_calls": 0, "tool_first_enabled": False,
    })
    assert len(calls) == 1
    assert not any("retain the deterministic plan" in action for action in result["agent_trace"]["actions"])


def test_analyst_repair_uses_configured_deadline_then_keeps_deterministic_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("SMARTTEST_ANALYST_JSON_REPAIR", "1")
    (tmp_path / "app.py").write_text("def parse(value):\n    if value < 0: raise ValueError()\n    return value\n", encoding="utf-8")
    calls = []
    def fake_llm(prompt, **kwargs):
        calls.append((prompt, kwargs))
        if len(calls) == 1:
            return "{invalid"
        raise TimeoutError("repair deadline")
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", fake_llm)
    result = plan_node({
        "project_path": str(tmp_path), "project_name": "service", "run_dir": str(tmp_path / "run"),
        "project_info": {"name": "service", "source_files": ["app.py"]},
        "source_context": "# Source: app.py\n```python\ndef parse(value):\n    if value < 0: raise ValueError()\n    return value\n```",
        "existing_tests_context": "", "baseline_results": {}, "uncovered_details": [],
        "iteration": 0, "llm_timeout_seconds": 600, "llm_calls": 0, "max_llm_calls": 8,
    })
    assert len(calls) == 2
    assert calls[1][1]["timeout_seconds"] == 600
    assert calls[1][1]["wall_timeout_seconds"] == 600
    assert calls[1][1]["max_output_tokens"] == 250
    assert result["analysis_plan"]["test_plan"][0]["test_type"] == "unit"
    usage = json.loads((tmp_path / "run" / "llm_calls.json").read_text(encoding="utf-8"))
    assert usage["calls"][0]["prompt_chars"] == len(calls[0][0])
    assert usage["calls"][1]["outcome"] == "failed"


def test_critic_feedback_repairs_weak_test_and_preserves_source(tmp_path, monkeypatch):
    source = tmp_path / "app.py"
    source.write_text("def value(): return 4\n", encoding="utf-8")
    previous = "def test_weak():\n    result = 4\n    assert result is not None\n"
    critic_response = json.dumps({
        "score": 88,
        "dimensions": {"contract": 23, "assertions": 22, "edge_cases": 22, "independence": 21},
        "issues": [{"test_name": "test_weak", "severity": "major", "category": "test_defect", "evidence": "assert result is not None", "reason": "The assertion accepts incorrect values.", "suggestion": "Assert the exact contract value 4."}],
        "summary": "Improve the oracle.",
        "feedback_for_generator": ["Replace test_weak with an assertion against the exact result 4."],
        "feedback_for_analyst": [],
        "next_iteration_strategy": "Repair weak assertion and rerun all tests.",
    })
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: critic_response)
    critique = critic_node({
        "run_dir": str(tmp_path), "iteration": 0, "generated_tests": previous,
        "execution_result": {"execution_status": "passed", "exit_code": 0, "passed": 1, "failed": 0, "errors": 0,
                             "generated_passed": 1, "generated_failed": 0, "generated_passed_tests": ["test_weak"], "generated_failed_tests": []},
        "coverage_available": False, "min_quality_score": 70,
    })
    assert critique["critic_repair_targets"] == ["test_weak"]
    assert "contract value 4" in critique["critic_feedback"]
    generation_prompts = []
    monkeypatch.setattr("agents.generic_pipeline.ask_llm", lambda prompt, **_kwargs: generation_prompts.append(prompt) or "def test_weak():\n    assert 4 == 4\n")
    generated = generate_node({
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 1, "max_iterations": 2,
        "llm_calls": critique["llm_calls"], "max_llm_calls": 8, "llm_timeout_seconds": 20,
        "generated_tests": previous, "generated_test_iteration_file": str(tmp_path / "old.py"),
        "execution_result": {"exit_code": 0, "generated_passed_tests": ["test_weak"], "generated_failed_tests": []},
        "critic_feedback": critique["critic_feedback"], "critic_repair_targets": critique["critic_repair_targets"],
        "mutation_repair_targets": ["app.py mutation `x + 1 -> x - 1` survived both reference and candidate tests"],
        "critic_feedback_structured": critique["critic_feedback_structured"], "existing_test_names": [],
        "analysis_plan": {"test_plan": []}, "uncovered_details": [],
    })
    assert "test_weak" in generation_prompts[0]
    assert "contract value 4" in generation_prompts[0]
    assert "mutation `x + 1 -> x - 1`" in generation_prompts[0]
    assert generated["execution_result"] == {}
    assert generated["generation_error"] is None
    assert "Other passing generated tests are retained automatically:" in generation_prompts[0]
    assert "assert 4 == 4" in generated["generated_tests"]
    assert source.read_text(encoding="utf-8") == "def value(): return 4\n"


def test_critic_receives_collection_error_and_generator_replaces_entire_broken_module(tmp_path, monkeypatch):
    broken = "from models import timezone\ndef test_current_date():\n    assert timezone.now()\n"
    traceback = "NameError: name 'models' is not defined"
    execution = {
        "execution_status": "collection_error", "exit_code": 2, "passed": 0, "failed": 0, "errors": 1,
        "collected": 0, "collected_tests": 0, "generated_passed": 0, "generated_failed": 0,
        "full_suite_repair": True,
        "test_failures": [{"name": "tests.smarttest_generated.test_generated", "classname": "", "outcome": "error", "detail": traceback}],
        "collection_errors": [{"detail": traceback}], "environment_errors": [], "detailed_failure_reports": [],
    }
    review = json.dumps({
        "score": 60, "dimensions": {"contract": 15, "assertions": 15, "edge_cases": 15, "independence": 15},
        "issues": [{"test_name": "pytest collection", "severity": "critical", "category": "source_defect", "evidence": traceback, "reason": "Collection imports a broken project module.", "suggestion": "Do not import this module; report the source setup defect and generate independent tests only when valid."}],
        "summary": "The suite cannot collect.", "feedback_for_generator": ["The traceback originates in the project models module; avoid this import and do not edit project files."],
        "feedback_for_analyst": ["The project model setup is incomplete."], "next_iteration_strategy": "Produce independent tests if imports are safe; otherwise stop with the blocker documented.",
    })
    critic_prompts = []
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda prompt, **_kwargs: critic_prompts.append(prompt) or review)
    critique = critic_node({"run_dir": str(tmp_path), "iteration": 0, "generated_tests": broken, "execution_result": execution,
                            "coverage_available": False, "min_quality_score": 70, "llm_calls": 0, "max_llm_calls": 8})
    assert critic_prompts == []  # Collection errors are routed from pytest/JUnit evidence.
    assert critique["critic_result"]["semantic_score"] is None
    assert critique["critic_result"]["assessment_status"] == "not_evaluated_no_valid_suite"
    assert critique["accepted"] is False
    prompts = []
    monkeypatch.setattr("agents.generic_pipeline.ask_llm", lambda prompt, **_kwargs: prompts.append(prompt) or "def test_independent_math():\n    assert 2 + 2 == 4\n")
    generated = generate_node({
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "next"), "iteration": 1,
        "max_iterations": 3, "llm_calls": critique["llm_calls"], "max_llm_calls": 8, "llm_timeout_seconds": 20,
        "generated_tests": broken, "execution_result": execution, "critic_feedback": critique["critic_feedback"],
        "critic_repair_targets": [], "existing_test_names": [], "analysis_plan": {"test_plan": []},
    })
    assert "complete corrected replacement pytest module" in prompts[0]
    assert "from models import timezone" not in generated["generated_tests"]
    assert generated["generated_tests"] == "def test_independent_math():\n    assert 2 + 2 == 4"


def test_validation_classifies_environment_error_without_repairing_test_suite(tmp_path, monkeypatch):
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *_args, **_kwargs: {
        "exit_code": 1, "timed_out": False, "collected": 0, "passed": 0, "failed": 0, "errors": 0,
        "generated_passed": 0, "generated_failed": 0, "missing_dependencies": ["missing_package"],
        "test_failures": [], "output": "ModuleNotFoundError: No module named 'missing_package'", "coverage": None,
    })
    result = execute_node({
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 0,
        "generated_tests": "def test_example(): assert True\n", "timeout_seconds": 20,
    })
    assert result["execution_result"]["execution_status"] == "environment_error"
    assert result["execution_result"]["environment_errors"]
    assert result["execution_result"]["full_suite_repair"] is False


def test_generated_import_collection_error_routes_to_targeted_generator_repair(tmp_path, monkeypatch):
    detail = (
        "collection failure\nImportError while importing test module '/app/tests/smarttest_generated/test_candidate.py'.\n"
        "tests/smarttest_generated/test_candidate.py:2: in <module>\n    import jwt\nE ModuleNotFoundError: No module named 'jwt'"
    )
    failure = {"name": "tests.smarttest_generated.test_candidate", "classname": "", "file": "", "outcome": "error",
               "phase": "collection", "category": "generated_test_import", "generated": True, "detail": detail}
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *_args, **_kwargs: {
        "exit_code": 2, "timed_out": False, "execution_status": "collection_error", "collected": 0,
        "passed": 0, "failed": 0, "errors": 1, "generated_passed": 0, "generated_failed": 0,
        "generated_import_defects": ["jwt"], "infrastructure_missing_dependencies": [],
        "project_test_files_detected": 24, "generated_test_file_name": "test_candidate.py",
        "test_failures": [failure], "test_cases": [{"name": "tests.smarttest_generated.test_candidate", "status": "collection_error", "generated": True}],
        "output": detail, "coverage": None,
    })
    execution = execute_node({
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 0,
        "generated_tests": "import jwt\ndef test_token(): assert jwt.encode({}, 'secret')\n", "timeout_seconds": 20,
    })["execution_result"]
    assert execution["execution_status"] == "collection_error"
    assert execution["generated_failed"] == 0
    assert execution["environment_errors"] == []
    assert execution["repairable_generated_collection"] is True
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: pytest.fail("Critic must use collection evidence, not an LLM"))
    reviewed = critic_node({"run_dir": str(tmp_path / "run"), "iteration": 0,
                            "generated_tests": "import jwt\ndef test_token(): assert jwt.encode({}, 'secret')\n",
                            "execution_result": execution, "coverage_available": False, "min_quality_score": 70,
                            "llm_calls": 0, "max_llm_calls": 8})
    task = next(item for item in reviewed["problem_ledger"] if item["category"] == "GENERATED_IMPORT_ERROR")
    assert task["owner"] == "generator"
    assert task["status"] != "BLOCKED"
    assert "__generated_suite__" in reviewed["actionable_generator_targets"]


def test_nested_generated_import_call_failure_is_not_misclassified_as_environment(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "service.py").write_text("from jose import jwt\ndef encode(value): return jwt.encode(value, 'secret')\n", encoding="utf-8")
    (project / "pyproject.toml").write_text("[project]\ndependencies = ['python-jose>=3']\n", encoding="utf-8")
    detail = "ModuleNotFoundError: No module named 'jwt'\n    async def helper():\n        import jwt\n>       return jwt.encode({}, 'secret')"
    failure = {"name": "test_token", "classname": "tests.smarttest_generated.test_candidate", "outcome": "failure",
               "phase": "collection", "category": "dependency", "generated": True, "detail": detail}
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *_args, **_kwargs: {
        "exit_code": 1, "execution_status": "completed_with_failures", "collected": 28, "passed": 26,
        "failed": 2, "errors": 0, "generated_passed": 1, "generated_failed": 1,
        "generated_passed_tests": ["test_good"], "generated_failed_tests": ["test_token"],
        "generated_import_defects": [], "infrastructure_missing_dependencies": [],
        "missing_dependencies": ["jwt"], "generated_test_file_name": "test_candidate.py",
        "test_failures": [failure], "output": detail, "coverage": {"totals": {"percent_covered": 80.0}},
    })
    executed = execute_node({
        "project_path": str(project), "run_dir": str(tmp_path / "run"), "iteration": 0,
        "generated_tests": "def test_token():\n    async def helper():\n        import jwt\n        return jwt.encode({}, 'secret')\n    assert True\n",
        "timeout_seconds": 20,
    })
    result = executed["execution_result"]
    assert result["execution_status"] == "completed_with_failures"
    assert result["environment_errors"] == []
    assert result["generated_import_defects"] == ["jwt"]
    assert result["generated_import_defect_tests"] == ["test_token"]
    assert result["generated_failed_tests"] == ["test_token"]
    assert result["repairable_generated_failures"] == ["test_token"]
    assert executed["coverage_after_available"] is True


def test_repair_keeps_passing_tests_and_source_backed_import_fix_while_targeting_other_failure(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "service.py").write_text("from jose import jwt\ndef encode(value): return jwt.encode(value, 'secret')\n", encoding="utf-8")
    (project / "pyproject.toml").write_text("[project]\ndependencies = ['python-jose>=3']\n", encoding="utf-8")
    previous = (
        "import jwt\n"
        "def test_jwt_decode_token_raises_when_no_user_id():\n    assert jwt.encode({}, 'secret')\n"
        "def test_good_one():\n    assert 1 + 1 == 2\n"
        "def test_good_two():\n    assert 2 + 2 == 4\n"
        "def test_order_repository_find_all_filters_by_customer_id():\n    assert False\n"
    )
    prompts = []
    def llm(prompt, **_kwargs):
        prompts.append(prompt)
        return "def test_order_repository_find_all_filters_by_customer_id():\n    assert 5 - 2 == 3\n"
    monkeypatch.setattr("agents.generic_pipeline.ask_llm", llm)
    result = generate_node({
        "project_path": str(project), "run_dir": str(tmp_path / "run"), "iteration": 1,
        "max_iterations": 2, "llm_calls": 3, "max_llm_calls": 8, "llm_timeout_seconds": 20,
        "generated_tests": previous,
        "execution_result": {"execution_status": "completed_with_failures", "generated_import_defects": ["jwt"],
                             "generated_import_defect_tests": ["test_jwt_decode_token_raises_when_no_user_id"],
                             "generated_failed_tests": ["test_jwt_decode_token_raises_when_no_user_id", "test_order_repository_find_all_filters_by_customer_id"],
                             "generated_passed_tests": ["test_good_one", "test_good_two"], "failure_details": "IntegrityError: NOT NULL created_at"},
        "critic_repair_targets": ["test_jwt_decode_token_raises_when_no_user_id", "test_order_repository_find_all_filters_by_customer_id"],
        "analysis_plan": {"test_plan": []}, "existing_test_names": [], "existing_fixture_names": [],
    })
    code = result["generated_tests"]
    assert "from jose import jwt" in code
    assert "def test_good_one" in code and "def test_good_two" in code
    assert "assert 5 - 2 == 3" in code
    assert "\nimport jwt\n" not in f"\n{code}\n"
    assert len(prompts) == 1 and "test_order_repository_find_all_filters_by_customer_id" in prompts[0]


def test_candidate_execution_reconstructs_environment_in_runner_not_langgraph_state(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *args, **kwargs: calls.append((args, kwargs)) or {
        "exit_code": 4, "timed_out": False, "collected": 0, "passed": 0, "failed": 0, "errors": 0,
        "generated_passed": 0, "generated_failed": 0, "environment_errors": ["DATABASE_URL missing"],
        "test_failures": [], "output": "DATABASE_URL missing", "coverage": None,
    })
    state = {
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 0,
        "generated_tests": "def test_value(): assert True\n", "timeout_seconds": 20,
    }
    assert "runner_environment" not in state
    execute_node(state)
    assert len(calls) == 1
    assert "environment" not in calls[0][1]


def test_validation_preserves_runner_pydantic_environment_classification(tmp_path, monkeypatch):
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *_args, **_kwargs: {
        "exit_code": 4, "timed_out": False, "collected": 0, "passed": 0, "failed": 0, "errors": 1,
        "generated_passed": 0, "generated_failed": 0, "test_failures": [],
        "output": "pydantic_core.ValidationError: DATABASE_URL Field required",
        "runner_diagnostic": "pydantic_core.ValidationError: DATABASE_URL Field required",
        "runner_failure_category": "environment_configuration",
        "runner_failure_phase": "project_settings_initialization", "coverage": None,
    })
    result = execute_node({
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 0,
        "generated_tests": "def test_example(): assert True\n", "timeout_seconds": 20,
    })["execution_result"]
    assert result["execution_status"] == "environment_error"
    assert result["runner_failure_category"] == "environment_configuration"
    assert result["runner_failure_phase"] == "project_settings_initialization"


def test_validation_trace_separates_pytest_and_mutation_durations(tmp_path, monkeypatch):
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *_args, **_kwargs: {
        "exit_code": 0, "timed_out": False, "collected": 1, "passed": 1, "failed": 0, "errors": 0,
        "generated_passed": 1, "generated_failed": 0, "generated_passed_tests": ["test_example"],
        "generated_failed_tests": [], "execution_status": "passed", "duration_seconds": 12.3,
        "test_failures": [], "output": "1 passed", "coverage": {"totals": {
            "percent_statements_covered": 100, "percent_branches_covered": 100, "percent_covered": 100,
            "num_statements": 1, "num_branches": 0, "missing_lines": 0, "missing_branches": 0,
        }, "files": {}},
    })
    monkeypatch.setattr("experiments.generic_mutation.run_mutation_testing", lambda *_args, **_kwargs: {
        "status": "completed", "mutants_generated": 1, "mutants_executed": 1, "killed": 1,
        "survived": 0, "mutation_score": 100, "duration_seconds": 94.8, "mutants": [],
    })
    result = execute_node({"project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 0,
                           "generated_tests": "def test_example():\n    assert True\n", "timeout_seconds": 20,
                           "mutation_testing": True, "baseline_results": {"exit_code": 0}})
    summary = result["agent_trace"]["output_summary"]
    assert summary["execution_duration_seconds"] == 12.3
    assert summary["mutation_duration_seconds"] == 94.8


def test_validation_does_not_repair_or_mutate_after_pytest_runner_failure(tmp_path, monkeypatch):
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *_args, **_kwargs: {
        "exit_code": 1, "timed_out": False, "collected": 0, "passed": 0, "failed": 0, "errors": 0,
        "generated_passed": 0, "generated_failed": 0, "project_test_files_detected": 1,
        "execution_status": "runner_error", "runner_failure_phase": "pytest_configuration_mount",
        "runner_diagnostic": "OSError: [Errno 5] Input/output error: '/app/pytest.ini'",
        "test_failures": [], "output": "OSError: [Errno 5] Input/output error", "coverage": None,
    })
    result = execute_node({
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 0,
        "generated_tests": "def test_example():\n    assert True\n", "timeout_seconds": 20,
        "mutation_testing": True,
    })
    assert result["execution_result"]["execution_status"] == "runner_error"
    assert result["execution_result"]["full_suite_repair"] is False
    assert result["execution_result"]["repairable_generated_collection"] is False
    assert result["mutation_results"]["status"] == "unavailable"


def test_critic_skips_llm_when_no_tests_were_collected(tmp_path, monkeypatch):
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: pytest.fail("Critic must not use an LLM without pytest evidence"))
    result = critic_node({
        "run_dir": str(tmp_path), "generated_tests": "def test_candidate():\n    assert 1 == 1\n",
        "execution_result": {"execution_status": "collection_error", "exit_code": 1, "collected": 0,
                             "project_test_files_detected": 1, "passed": 0, "failed": 0, "errors": 0,
                             "generated_passed": 0, "generated_failed": 0,
                             "runner_diagnostic": "OSError: [Errno 5] Input/output error: '/app/pytest.ini'"},
        "llm_calls": 0, "max_llm_calls": 8,
    })
    assert result["llm_calls"] == 0
    assert result["critic_result"]["semantic_score"] is None
    assert result["critic_result"]["assessment_status"] == "not_evaluated_no_valid_suite"
    assert result["critic_repair_targets"] == []
    assert result["accepted"] is False


def test_workflow_stops_after_baseline_collection_failure_before_agents(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(generic_workflow, "analyze_node", lambda _state: {
        "baseline_results": {"execution_status": "runner_error", "collected": 0, "project_test_files_detected": 1},
        "stage": "analyzed",
    })
    for name in ("plan_node", "generate_node", "execute_node", "critic_node"):
        monkeypatch.setattr(generic_workflow, name, lambda _state, n=name: calls.append(n) or pytest.fail(f"unexpected {n} call"))
    monkeypatch.setattr(generic_workflow, "finalize_node", lambda _state: calls.append("finalize") or {"final_report": {"status": "ERROR"}})
    result = generic_workflow.build_generic_workflow().invoke({
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 0, "max_iterations": 2,
    })
    assert calls == ["finalize"]
    assert result["final_report"]["status"] == "ERROR"
    stop = json.loads((tmp_path / "run" / "stop_reason.json").read_text(encoding="utf-8"))
    assert stop["reason"] == "runner_error"


def test_final_report_calls_baseline_runner_failure_technical_not_quality_rejection(tmp_path):
    report = finalize_node({
        "run_dir": str(tmp_path), "baseline_results": {
            "execution_status": "runner_error", "exit_code": 1, "collected": 0,
            "project_test_files_detected": 1,
            "runner_diagnostic": "OSError: [Errno 5] Input/output error: '/app/pytest.ini'",
        },
        "llm_calls": 6, "max_llm_calls": 6, "iteration": 0,
    })["final_report"]
    assert report["status"] == "ERROR"
    assert report["outcome"] == "technical_block"
    assert report["candidate_evaluated"] is False
    assert report["error_attribution"]["phase"] == "baseline"
    assert "Input/output error" in report["error"]


def test_retry_stops_on_collection_failure_even_if_old_repair_targets_exist(tmp_path):
    state = {"run_dir": str(tmp_path), "execution_result": {"execution_status": "collection_error"},
             "actionable_generator_targets": ["test_any"], "iteration": 0, "max_iterations": 3,
             "max_repair_attempts": 3, "llm_calls": 0, "max_llm_calls": 8}
    assert generic_workflow._retry_or_finish(state) == "finalize"
    assert json.loads((tmp_path / "stop_reason.json").read_text(encoding="utf-8"))["reason"] == "collection_error"


def test_mutation_testing_stops_after_first_infrastructure_failure(tmp_path, monkeypatch):
    from experiments.generic_mutation import run_mutation_testing

    project = tmp_path / "project"
    project.mkdir()
    (project / "math.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    calls = []
    def failed_runner(*_args, **_kwargs):
        calls.append(1)
        return {"execution_status": "runner_error", "exit_code": 1, "collected": 0,
                "runner_diagnostic": "pytest configuration EIO", "timed_out": False}
    monkeypatch.setattr("experiments.generic_mutation.run_in_docker", failed_runner)
    report = run_mutation_testing(project, "def test_add(): assert True", tmp_path / "mutation", image="test",
                                  max_mutants=5, compare_baseline=True)
    assert len(calls) == 1
    assert report["status"] == "unavailable"
    assert report["mutants_executed"] == 0
    assert report["mutation_score"] is None


def test_holdout_infrastructure_failure_is_unavailable_not_a_failed_test():
    from experiments.benchmark_pipeline import _execution_outcome, _execution_passed, _execution_unavailable_reason

    execution = {"execution_status": "runner_error", "exit_code": 1, "collected": 0,
                 "runner_diagnostic": "pytest configuration EIO"}
    assert _execution_outcome(execution) == "unavailable"
    assert _execution_passed(execution) is None
    assert _execution_unavailable_reason(execution) == "pytest configuration EIO"


def test_critic_requires_real_coverage_gain_when_uncovered_code_remains(monkeypatch):
    response = json.dumps({
        "score": 100,
        "dimensions": {"contract": 25, "assertions": 25, "edge_cases": 25, "independence": 25},
        "issues": [],
        "summary": "Sound focused test.",
    })
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: response)
    state = {
        "generated_tests": "def test_value():\n    assert 2 + 2 == 4\n",
        "execution_result": {"exit_code": 0, "passed": 1, "failed": 0, "errors": 0, "generated_passed": 1, "generated_failed": 0},
        "coverage_before": 50,
        "coverage_after": 50,
        "branch_coverage_before": 40,
        "branch_coverage_after": 40,
        "coverage_available": True,
        "coverage_saturated": False,
        "min_quality_score": 70,
    }
    result = critic_node(state)
    assert result["accepted"] is False
    assert result["critic_result"]["coverage_status"] == "no_improvement"
    assert any("Coverage did not increase" in item for item in result["critic_result"]["feedback"])


def test_critic_accepts_passing_tests_that_raise_line_or_branch_coverage(monkeypatch):
    response = json.dumps({
        "score": 100,
        "dimensions": {"contract": 25, "assertions": 25, "edge_cases": 25, "independence": 25},
        "issues": [],
        "summary": "Sound focused test.",
    })
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: response)
    result = critic_node({
        "generated_tests": "def test_value():\n    assert 2 + 2 == 4\n",
        "execution_result": {"exit_code": 0, "passed": 1, "failed": 0, "errors": 0, "generated_passed": 1, "generated_failed": 0},
        "coverage_before": 50,
        "coverage_after": 60,
        "branch_coverage_before": 40,
        "branch_coverage_after": 40,
        "coverage_available": True,
        "coverage_saturated": False,
        "min_quality_score": 70,
    })
    assert result["accepted"] is True
    assert result["critic_result"]["coverage_status"] == "improved"
    assert result["best_candidate"]["coverage_after"] == 60


def test_critic_findings_block_acceptance_and_target_the_next_iteration(monkeypatch):
    response = json.dumps({
        "score": 90,
        "dimensions": {"contract": 25, "assertions": 25, "edge_cases": 20, "independence": 20},
        "issues": [{
            "test_name": "test_value",
            "severity": "major",
            "evidence": "assert value() == 3",
            "reason": "Expected value contradicts the source contract.",
            "suggestion": "Assert the documented value instead.",
        }],
        "summary": "Correct the expected value.",
    })
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: response)
    result = critic_node({
        "generated_tests": "def test_value():\n    assert value() == 3\n",
        "execution_result": {"exit_code": 0, "passed": 1, "failed": 0, "errors": 0, "generated_passed": 1, "generated_failed": 0},
        "coverage_available": False,
        "min_quality_score": 70,
    })
    assert result["accepted"] is False
    assert result["critic_repair_targets"] == ["test_value"]
    assert "Expected value contradicts" in result["critic_feedback"]


def test_refuted_critic_claims_are_not_routed_to_the_analyst(tmp_path, monkeypatch):
    code = """def test_average_negative():
    assert average([-2, -4, -6]) == -4

def test_clamp_inside_range():
    assert clamp(5, 3, 7) == 5
"""
    response = json.dumps({
        "score": 43,
        "dimensions": {"contract": 10, "assertions": 6, "edge_cases": 2, "independence": 25},
        "issues": [
            {"test_name": "test_average_negative", "severity": "minor", "category": "test_defect",
             "evidence": "assert average([-2, -4, -6]) == -4", "reason": "Expected value is incorrect.",
             "suggestion": "assert average([-2, -4, -6]) == -4"},
            {"test_name": "test_clamp_inside_range", "severity": "minor", "category": "test_defect",
             "evidence": "assert clamp(5, 3, 7) == 5", "reason": "Expected value is incorrect.",
             "suggestion": "assert clamp(5, 3, 7) == 5"},
        ],
        "feedback_for_analyst": ["Review the source and change expected values."],
        "summary": "Review the candidate.",
    })
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: response)
    result = critic_node({
        "run_dir": str(tmp_path),
        "generated_tests": code,
        "source_context": "def average(values): return sum(values) / len(values)\ndef clamp(value, lower, upper): return max(lower, min(value, upper))",
        "execution_result": {"execution_status": "passed", "exit_code": 0, "passed": 2, "failed": 0,
                             "errors": 0, "generated_passed": 2, "generated_failed": 0,
                             "generated_passed_tests": ["test_average_negative", "test_clamp_inside_range"],
                             "generated_failed_tests": []},
        "coverage_available": False,
        "min_quality_score": 70,
    })
    critique = result["critic_result"]
    assert critique["semantic_refuted_issues"]
    assert critique["semantic_score"] == 43
    assert critique["accepted"] is False
    assert any("below the minimum 70.0" in item for item in critique["feedback"])
    assert critique["feedback_for_analyst"] == []
    assert not any("Analyst follow-up:" in item for item in critique["feedback"])
    assert critique["next_iteration_strategy"].startswith("No repair routed")
    analyst_message = next(message for message in result["agent_trace"]["messages"] if message["to"] == "analyst")
    assert analyst_message["instructions"] == []


def test_full_coverage_does_not_imply_tests_are_accepted(tmp_path):
    result = finalize_node({
        "run_dir": str(tmp_path),
        "coverage_before": 100,
        "branch_coverage_before": 100,
        "coverage_saturated": True,
        "coverage_available": True,
        "iteration": 0,
    })
    assert result["final_report"]["status"] == "PARTIAL"
    assert result["final_report"]["coverage_goal"]["status"] == "already_complete"
    assert result["final_report"]["iterations"] == 0


def test_final_report_prefers_recorded_baseline_stop_reason_when_no_iteration_ran(tmp_path):
    (tmp_path / "stop_reason.json").write_text(json.dumps({"reason": "collection_error", "iteration": 0}), encoding="utf-8")
    result = finalize_node({
        "run_dir": str(tmp_path), "baseline_results": {"execution_status": "collection_error", "collected": 0,
                                                         "project_test_files_detected": 9, "exit_code": 4},
        "iteration": 0, "iteration_history": [], "llm_calls": 0,
    })["final_report"]
    assert result["iterations"] == 0
    assert result["stop_reason"] == "collection_error"
    assert result["error_attribution"]["phase"] == "baseline"


def test_final_report_uses_explicit_timeout_and_error_statuses(tmp_path):
    timed_out = finalize_node({
        "run_dir": str(tmp_path / "timeout"),
        "iteration": 0,
        "generated_tests": "def test_example(): assert True",
        "execution_result": {"timed_out": True, "exit_code": 124},
    })
    assert timed_out["final_report"]["status"] == "TIMEOUT"

    rejected = finalize_node({
        "run_dir": str(tmp_path / "rejected"),
        "iteration": 0,
        "generated_tests": "def test_example(): assert True",
        "execution_result": {"exit_code": 1, "failed": 1, "generated_failed": 1},
    })
    assert rejected["final_report"]["status"] == "REJECTED"

    errored = finalize_node({
        "run_dir": str(tmp_path / "error"),
        "run_error": "Docker unavailable",
        "errors": ["Docker unavailable"],
    })
    assert errored["final_report"]["status"] == "ERROR"
    assert errored["final_report"]["error"] == "Docker unavailable"

    generation = finalize_node({
        "run_dir": str(tmp_path / "generation-error"),
        "execution_result": {"execution_status": "generation_error", "exit_code": 1,
                             "failure_details": "Missing pytest type marker", "generation_errors": ["marker missing"]},
    })["final_report"]
    assert generation["outcome"] == "generation_block"
    assert generation["error_attribution"]["category"] == "generation_validation"
    assert generation["error_attribution"]["phase"] == "generator_output_validation"


def test_coverage_saturation_requires_line_and_branch_completion():
    coverage = {"totals": {"num_statements": 10, "percent_covered": 100, "num_branches": 4, "percent_branches_covered": 100}}
    assert _coverage_is_saturated(coverage, 0)
    coverage["totals"]["percent_branches_covered"] = 75
    assert not _coverage_is_saturated(coverage, 0)
    assert not _coverage_is_saturated(coverage, 1)


def test_coverage_reports_statement_lines_separately_from_combined_ratio():
    totals = {"percent_statements_covered": 80.0, "percent_branches_covered": 100.0,
              "percent_covered": 90.0, "num_statements": 10, "covered_lines": 8}
    assert _line_coverage(totals) == 80.0
    assert _line_coverage({"num_statements": 10, "covered_lines": 8, "percent_covered": 90.0}) == 80.0
    assert not _coverage_is_saturated({"totals": totals}, 0)
    totals["percent_statements_covered"] = 100.0
    assert _coverage_is_saturated({"totals": totals}, 0)


def test_analysis_stops_early_when_runner_image_lacks_project_dependencies(tmp_path, monkeypatch):
    info = ProjectInfo(
        root=str(tmp_path), name="sample", languages=["Python"],
        supported=True, adapter="python",
    )
    monkeypatch.setattr("agents.generic_pipeline.detect_project", lambda _root: info)
    monkeypatch.setattr("agents.generic_pipeline.ensure_runner_image", lambda: None)
    built = {}
    monkeypatch.setattr(
        "agents.generic_pipeline.build_project_image",
        lambda *_args, **_kwargs: (built.setdefault("image", "smarttest-project:test") or "smarttest-project:test", ["flask_sqlalchemy"]),
    )
    monkeypatch.setattr(
        "agents.generic_pipeline.run_in_docker",
        lambda *_args, **_kwargs: {"missing_dependencies": ["flask_sqlalchemy"]},
    )
    with pytest.raises(RuntimeError, match="Dependencies still missing"):
        analyze_node({"project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "docker_image": "auto"})
    assert built["image"] == "smarttest-project:test"


def test_safe_analysis_failure_preserves_baseline_and_inspection_evidence(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "app.py").write_text("def run(): return 1\n", encoding="utf-8")
    (tmp_path / "tests" / "conftest.py").write_text("import httpx\n", encoding="utf-8")
    info = ProjectInfo(root=str(tmp_path), name="blocked", languages=["Python"], primary_language="Python",
                       source_files=["src/app.py"], supported=True, adapter="python")
    monkeypatch.setattr("agents.generic_pipeline.detect_project", lambda _root: info)
    monkeypatch.setattr("agents.generic_pipeline.ensure_runner_image", lambda: None)
    monkeypatch.setattr("agents.generic_pipeline.build_project_image", lambda *_args, **_kwargs: ("smarttest-project:test", ["httpx"]))
    baseline = {"exit_code": 4, "collected": 0, "passed": 0, "failed": 0, "errors": 0,
                "project_test_files_detected": 1, "missing_dependencies": ["httpx"],
                "execution_status": "environment_error", "runner_diagnostic": "No module named 'httpx'",
                "output": "ImportError: httpx", "coverage": None, "test_failures": []}
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *_args, **_kwargs: baseline)
    safe_analyze = generic_workflow._safe(analyze_node)
    result = safe_analyze({"project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "docker_image": "auto"})
    assert result["run_blocker"]["category"] == "missing_project_dependency"
    assert result["baseline_results"]["execution_status"] == "environment_error"
    assert result["baseline_results"]["project_test_files_detected"] == 1
    assert result["project_intelligence"]["baseline_evidence"]["execution_status"] == "environment_error"
    assert [item.replace("\\", "/") for item in result["project_structure"]["test_files"]] == ["tests/conftest.py"]


def test_project_image_auto_installs_declared_and_detected_dependencies(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "requirements.txt").write_text("Flask>=3\n", encoding="utf-8")
    (project / "app.py").write_text("from flask_sqlalchemy import SQLAlchemy\n", encoding="utf-8")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(command, 1, "", "not found")
        if command[:2] == ["docker", "build"]:
            return subprocess.CompletedProcess(command, 0, "built", "")
        raise AssertionError(command)

    monkeypatch.setattr("sandbox.dependency_image.subprocess.run", fake_run)
    image, inferred = build_project_image(project, tmp_path / "run")
    assert image.startswith("smarttest-project:")
    assert "flask_sqlalchemy" in inferred
    context = tmp_path / "run" / "runtime" / "image-build"
    assert "Flask>=3" in (context / "requirements.txt").read_text(encoding="utf-8")
    assert "Flask-SQLAlchemy" in (context / "requirements-auto.txt").read_text(encoding="utf-8")
    dockerfile = (context / "Dockerfile").read_text(encoding="utf-8")
    assert "USER tester" in dockerfile
    assert "--target=/opt/project-dependencies" in dockerfile
    assert "PYTHONPATH=/opt/project-dependencies:/app" in dockerfile
    assert "COPY --chown=tester:tester" in dockerfile
    assert len(calls) == 2


def test_project_image_includes_test_only_imports_and_declared_test_groups(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / "src" / "shop").mkdir(parents=True)
    (project / "tests").mkdir()
    (project / "src" / "shop" / "service.py").write_text("def value(): return 1\n", encoding="utf-8")
    (project / "tests" / "conftest.py").write_text(
        "from httpx import AsyncClient\nimport pytest_asyncio\n", encoding="utf-8")
    (project / "tests" / "test_service.py").write_text(
        "from shop.service import value\nimport httpx\ndef test_value(): assert value() == 1\n", encoding="utf-8")
    (project / "pyproject.toml").write_text(
        '[project]\nname="shop"\n[project.optional-dependencies]\ntest=["httpx>=0.27"]\ncloud=["boto3>=1.30"]\n'
        '[dependency-groups]\ntest=[{include-group="async-support"}]\n'
        'async-support=["pytest-asyncio>=0.23"]\n', encoding="utf-8")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(command, 1, "", "not found")
        if command[:2] == ["docker", "build"]:
            return subprocess.CompletedProcess(command, 0, "built", "")
        raise AssertionError(command)

    monkeypatch.setattr("sandbox.dependency_image.subprocess.run", fake_run)
    image, inferred = build_project_image(project, tmp_path / "run")
    requirements = (tmp_path / "run" / "runtime" / "image-build" / "requirements-auto.txt").read_text(encoding="utf-8")
    assert image.startswith("smarttest-project:")
    assert "httpx>=0.27" in requirements and "pytest-asyncio>=0.23" in requirements
    assert "boto3" not in requirements
    assert "httpx" in inferred and "pytest_asyncio" in inferred
    assert "shop" not in requirements and "tests" not in requirements
    assert len(calls) == 2


@pytest.mark.parametrize(("log", "category", "retryable"), [
    ("TLS handshake timeout while fetching auth.docker.io", "network", True),
    ("failed to register layer: no space left on device", "storage", False),
    ("Could not build wheels for mysqlclient; pkg-config missing", "dependency", False),
    ("Package requires a different Python: 3.13", "python_or_dependency_compatibility", False),
])
def test_docker_build_errors_are_classified_by_actual_failure_layer(log, category, retryable):
    assert dependency_image._classify_build_failure(log) == (category, retryable)


def test_docker_build_retries_only_temporary_network_failure(tmp_path, monkeypatch):
    calls, delays, progress = [], [], []
    def fake_run(command, **_kwargs):
        calls.append(command)
        if len(calls) == 1:
            return subprocess.CompletedProcess(command, 1, "", "TLS handshake timeout")
        return subprocess.CompletedProcess(command, 0, "built", "")
    monkeypatch.setattr(dependency_image.subprocess, "run", fake_run)
    monkeypatch.setattr(dependency_image.time, "sleep", delays.append)
    result = dependency_image._docker_build(["docker", "build"], timeout=1, label="dependency_image",
                                            progress=lambda *event: progress.append(event))
    assert result.returncode == 0 and len(calls) == 2
    assert delays == [1.0]
    assert progress[0][0] == "retry"


def test_project_python_pin_must_satisfy_declared_requires_python(tmp_path):
    (tmp_path / ".python-version").write_text("3.13\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nrequires-python = ">=3.10,<3.12"\n', encoding="utf-8")
    assert dependency_image._python_version(tmp_path) == "3.11"


def test_broad_python_requirement_prefers_current_runner_minor(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nrequires-python = ">=3.11"\n', encoding="utf-8")
    assert dependency_image._python_version(tmp_path) == "3.12"


def test_dockerfile_python_base_is_used_as_version_evidence_without_building_it(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM python:3.11-slim\nRUN echo project setup is never executed\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nrequires-python = ">=3.10,<3.12"\n', encoding="utf-8")
    assert dependency_image._python_version(tmp_path) == "3.11"


def test_ci_python_matrix_is_used_as_compatible_runner_evidence(tmp_path):
    workflow = tmp_path / ".github" / "workflows"
    workflow.mkdir(parents=True)
    (workflow / "tests.yml").write_text(
        "strategy:\n  matrix:\n    python-version: ['3.10', '3.11']\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nrequires-python = ">=3.10,<3.12"\n', encoding="utf-8")
    assert dependency_image._python_version(tmp_path) == "3.11"


def test_project_image_reuses_local_runner_only_when_python_minor_matches(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / ".python-version").write_text("3.12\n", encoding="utf-8")
    calls = []
    def fake_run(command, **kwargs):
        calls.append(command)
        if command[:3] == ["docker", "image", "inspect"]:
            if "--format" in command:
                return subprocess.CompletedProcess(command, 0, '{"Env":[],"Labels":{"org.smarttest.python-version":"3.12"}}', "")
            return subprocess.CompletedProcess(command, 1, "", "not found")
        if command[:2] == ["docker", "build"]:
            return subprocess.CompletedProcess(command, 0, "built", "")
        raise AssertionError(command)
    monkeypatch.setattr(dependency_image.subprocess, "run", fake_run)
    image, _ = build_project_image(project, tmp_path / "run")
    assert image.startswith("smarttest-project:")
    assert "FROM smarttest-runner:latest" in (tmp_path / "run/runtime/image-build/Dockerfile").read_text(encoding="utf-8")
    assert not any("python:3.12-slim" in " ".join(command) for command in calls if command[:2] == ["docker", "build"])


def test_analysis_passes_existing_test_names_and_relevant_test_source(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text(
        "def test_existing_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    info = ProjectInfo(
        root=str(tmp_path), name="sample", languages=["Python"],
        source_files=["app.py"], test_files=["test_app.py"], supported=True, adapter="python",
    )
    monkeypatch.setattr("agents.generic_pipeline.detect_project", lambda _root: info)
    monkeypatch.setattr("agents.generic_pipeline.ensure_runner_image", lambda: None)
    monkeypatch.setattr("agents.generic_pipeline.build_project_image", lambda *_args, **_kwargs: ("smarttest-project:test", []))
    monkeypatch.setattr(
        "agents.generic_pipeline.run_in_docker",
        lambda *_args, **_kwargs: {"missing_dependencies": [], "coverage": {"totals": {}, "files": {}}},
    )
    result = analyze_node({"project_path": str(tmp_path), "run_dir": str(tmp_path / "run")})
    assert result["existing_test_names"] == ["test_existing_add"]
    assert "test_app.py: test_existing_add" in result["existing_tests_context"]
    assert "add(1, 2)" in result["existing_tests_context"]


def test_analysis_inspects_project_before_image_preparation_and_reuses_context(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "service.py").write_text("def value(flag):\n    if flag: return 1\n    return 0\n", encoding="utf-8")
    (tmp_path / "tests" / "test_service.py").write_text("def test_value(): pass\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Service\nThe service validates a request before storing it.\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nname="sample"\n', encoding="utf-8")
    info = ProjectInfo(
        root=str(tmp_path), name="sample", languages=["Python"], primary_language="Python",
        source_files=["src/service.py"], config_files=["pyproject.toml"],
        documentation_files=["README.md"], supported=True, adapter="python",
    )
    monkeypatch.setattr("agents.generic_pipeline.detect_project", lambda _root: info)
    monkeypatch.setattr("agents.generic_pipeline.ensure_runner_image", lambda: None)
    build_observations = []

    def build(_root, run_dir, **kwargs):
        preflight_path = Path(run_dir) / "project_intelligence.pre_environment.json"
        preflight = json.loads(preflight_path.read_text(encoding="utf-8"))
        build_observations.append((preflight, kwargs.get("project_intelligence")))
        return "smarttest-project:preflight", []

    monkeypatch.setattr("agents.generic_pipeline.build_project_image", build)
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *_args, **_kwargs: {
        "exit_code": 0, "collected": 1, "passed": 1, "failed": 0, "errors": 0,
        "missing_dependencies": [], "coverage": {"totals": {"num_statements": 2}, "files": {}},
        "execution_status": "completed", "test_failures": [],
    })
    result = analyze_node({"project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "docker_image": "auto"})
    assert len(build_observations) == 1
    preflight, passed_model = build_observations[0]
    assert "README.md" in [doc["path"] for doc in preflight["project_context"]["documentation"]]
    assert passed_model["project"] == "sample"
    assert result["project_intelligence"]["baseline_evidence"]["collected"] == 1
    assert result["project_intelligence"]["baseline_evidence"]["execution_status"] == "completed"
    events = [json.loads(line) for line in (tmp_path / "run" / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [event["status"] for event in events if event["node"] == "project_discovery"] == ["started", "completed"]
    assert next(event for event in events if event["node"] == "environment_preflight" and event["status"] == "completed")["duration_seconds"] >= 0


def test_analysis_resolves_required_settings_from_test_fixtures_before_baseline(tmp_path, monkeypatch):
    (tmp_path / "app").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "app" / "config.py").write_text(
        "from pydantic_settings import BaseSettings\nclass Settings(BaseSettings):\n    DATABASE_URL: str\n    SECRET_KEY: str\n",
        encoding="utf-8",
    )
    (tmp_path / "app" / "service.py").write_text("def value(): return 1\n", encoding="utf-8")
    (tmp_path / "tests" / "conftest.py").write_text(
        "TEST_DATABASE_URL = 'sqlite+aiosqlite:///:memory:'\nimport pytest\n@pytest.fixture\ndef db(): return create_async_engine(TEST_DATABASE_URL)\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "test_service.py").write_text("def test_value(): assert True\n", encoding="utf-8")
    monkeypatch.setattr("agents.generic_pipeline.ensure_runner_image", lambda: None)
    monkeypatch.setattr("agents.generic_pipeline.build_project_image", lambda *_args, **_kwargs: ("smarttest-project:test", []))
    observed = []
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *_args, **kwargs: observed.append(kwargs.get("environment")) or {
        "exit_code": 0, "collected": 1, "passed": 1, "failed": 0, "errors": 0, "missing_dependencies": [],
        "coverage": {"totals": {}, "files": {}}, "execution_status": "completed", "test_failures": [],
    })
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: pytest.fail("preflight must not call an LLM when static evidence suffices"))
    result = analyze_node({"project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "docker_image": "auto"})
    assert observed == [{"DATABASE_URL": "sqlite+aiosqlite:///:memory:", "SECRET_KEY": "smarttest-test-only-secret-key-not-for-production"}]
    assert result["environment_plan"]["status"] == "ready"
    assert "DATABASE_URL" in json.loads((tmp_path / "run" / "environment_preparation.json").read_text(encoding="utf-8"))["resolved_variable_names"]
    assert result["project_intelligence"]["baseline_evidence"]["execution_status"] == "completed"


def test_analysis_blocks_unknown_required_configuration_before_build_or_pytest(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "config.py").write_text(
        "from pydantic_settings import BaseSettings\nclass Settings(BaseSettings):\n    PAYMENT_API_KEY: str\n",
        encoding="utf-8",
    )
    (tmp_path / ".env.example").write_text("PAYMENT_API_KEY=do-not-use\n", encoding="utf-8")
    monkeypatch.setattr("agents.generic_pipeline.ensure_runner_image", lambda: pytest.fail("must block before image prep"))
    monkeypatch.setattr("agents.generic_pipeline.build_project_image", lambda *_args, **_kwargs: pytest.fail("must block before build"))
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *_args, **_kwargs: pytest.fail("must block before baseline"))
    with pytest.raises(RuntimeError, match="could not be resolved safely") as caught:
        analyze_node({"project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "docker_image": "auto"})
    assert caught.value.category == "environment_configuration"
    assert caught.value.state_update["baseline_results"]["execution_status"] == "environment_error"
    assert "do-not-use" not in (tmp_path / "run" / "environment_preparation.json").read_text(encoding="utf-8")


def test_existing_analyst_may_select_only_an_observed_test_fixture_for_ambiguous_settings(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "config.py").write_text(
        "from pydantic_settings import BaseSettings\nclass Settings(BaseSettings):\n    DATABASE_URL: str\n", encoding="utf-8")
    (tmp_path / "tests" / "conftest.py").write_text(
        "TEST_DATABASE_URL = 'sqlite+aiosqlite:///:first:'\nTEST_DB_URL = 'sqlite+aiosqlite:///:second:'\n"
        "import pytest\n@pytest.fixture\ndef db_one(): return create_async_engine(TEST_DATABASE_URL)\n"
        "@pytest.fixture\ndef db_two(): return create_async_engine(TEST_DB_URL)\n", encoding="utf-8")
    observed = []
    monkeypatch.setattr("agents.generic_pipeline.ensure_runner_image", lambda: None)
    monkeypatch.setattr("agents.generic_pipeline.build_project_image", lambda *_args, **_kwargs: ("smarttest-project:test", []))
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: '{"mappings":[{"environment_name":"DATABASE_URL","test_setting":"TEST_DB_URL"}]}')
    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", lambda *_args, **kwargs: observed.append(kwargs.get("environment")) or {
        "exit_code": 0, "collected": 1, "passed": 1, "failed": 0, "errors": 0, "missing_dependencies": [],
        "coverage": {"totals": {}, "files": {}}, "execution_status": "completed", "test_failures": [],
    })
    result = analyze_node({"project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "docker_image": "auto",
                           "agent_profiles": {"analyst": {"max_output_tokens": 200}}})
    assert observed == [{"DATABASE_URL": "sqlite+aiosqlite:///:second:"}]
    assert result["environment_plan"]["analyst_interpretation"]["approved_mappings"] == {"DATABASE_URL": "TEST_DB_URL"}
    assert result["llm_calls"] == 1
    prompt = (tmp_path / "run" / "prompts" / "analyst_environment_preflight.txt").read_text(encoding="utf-8")
    assert "sqlite+aiosqlite:///:second:" not in prompt


def test_analysis_rebuilds_image_for_missing_dynamic_import(tmp_path, monkeypatch):
    info = ProjectInfo(root=str(tmp_path), name="dynamic", languages=["Python"], source_files=[], supported=True, adapter="python")
    monkeypatch.setattr("agents.generic_pipeline.detect_project", lambda _root: info)
    monkeypatch.setattr("agents.generic_pipeline.ensure_runner_image", lambda: None)
    build_calls = []

    def build(_root, _run_dir, **kwargs):
        build_calls.append(kwargs.get("extra_modules"))
        return f"smarttest-project:run{len(build_calls)}", kwargs.get("extra_modules", [])

    monkeypatch.setattr("agents.generic_pipeline.build_project_image", build)
    run_calls = []

    def run(_root, _run_dir, _tests, **kwargs):
        run_calls.append(kwargs["image"])
        if len(run_calls) == 1:
            return {"missing_dependencies": ["flask_sqlalchemy"], "exit_code": 1}
        return {"missing_dependencies": [], "exit_code": 0, "passed": 2, "failed": 0, "errors": 0, "coverage": {"totals": {}, "files": {}}}

    monkeypatch.setattr("agents.generic_pipeline.run_in_docker", run)
    result = analyze_node({"project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "docker_image": "auto"})
    assert build_calls == [None, ["flask_sqlalchemy"]]
    assert run_calls == ["smarttest-project:run1", "smarttest-project:run2"]
    assert result["docker_image"] == "smarttest-project:run2"


def test_dependency_image_applies_only_unambiguous_direct_versions_from_uv_lock(tmp_path):
    (tmp_path / "uv.lock").write_text(
        'version = 1\n[[package]]\nname = "fastapi"\nversion = "0.115.0"\n'
        '[[package]]\nname = "pytest"\nversion = "8.3.3"\n'
        '[[package]]\nname = "ambiguous"\nversion = "1.0"\n'
        '[[package]]\nname = "ambiguous"\nversion = "2.0"\n', encoding="utf-8")
    resolved = dependency_image._pin_from_supported_lockfile(tmp_path, ["fastapi>=0.1", "pytest", "ambiguous>=1", "custom @ https://example.invalid/pkg.whl"])
    assert resolved == ["fastapi==0.115.0", "pytest==8.3.3", "ambiguous>=1", "custom @ https://example.invalid/pkg.whl"]


def test_async_sqlite_test_fixture_adds_its_driver_to_the_prepared_image(tmp_path):
    intelligence = {"architecture": {"modules": []}, "dependencies": {"runtime_import_roots": [], "test_import_roots": []},
                    "environment_preparation": {"configuration_candidates": [
                        {"test_setting": "TEST_DATABASE_URL", "source": "tests/conftest.py", "scheme": "sqlite+aiosqlite", "test_only": True}
                    ]}}
    requirements, inferred = dependency_image._project_dependencies(tmp_path, project_intelligence=intelligence)
    assert "aiosqlite" in requirements
    assert "aiosqlite" in inferred


def test_generated_test_code_rejects_process_and_network_imports():
    with pytest.raises(ValueError, match="Forbidden generated test import"):
        _extract_code("import subprocess\ndef test_x():\n    assert True")
    with pytest.raises(ValueError, match="Forbidden generated code call"):
        _extract_code("def test_x():\n    eval('1')\n    assert True")
    with pytest.raises(ValueError, match="Forbidden generated test import"):
        _extract_code("import os\ndef test_x():\n    assert True")
    assert "service.run()" in _extract_code("def test_service(service):\n    assert service.run() == 'ok'")


def test_runner_parses_pytest_counts_and_failure_details():
    output = "1 failed, 2 passed, 1 error in 0.1s\n========== FAILURES ==========\nfailed assertion\n========== tests coverage ==========\n"
    assert _summary_count(output, "passed") == 2
    assert _summary_count(output, "failed") == 1
    assert _summary_count(output, "error") == 1
    assert "failed assertion" in _failure_details(output)


def test_runner_extracts_generated_test_pass_and_failure_names():
    from sandbox.generic_runner import _generated_test_names

    output = (
        "smarttest_generated/test_generated.py::test_good PASSED\n"
        "smarttest_generated/test_generated.py::test_bad[param] FAILED\n"
    )
    assert _generated_test_names(output, "PASSED") == ["test_good"]
    assert _generated_test_names(output, "FAILED|ERROR") == ["test_bad"]
    modern_output = "tests/smarttest_generated/test_generated.py::test_new PASSED\n"
    assert _generated_test_names(modern_output, "PASSED") == ["test_new"]


def test_failure_summary_keeps_test_names_and_short_causes():
    output = """=========================== FAILURES ===========================
________________________ test_create_user_duplicate ________________________
> client.get('/create_user/testuser')
E       sqlalchemy.exc.IntegrityError: UNIQUE constraint failed: user.username
________________________ test_create_user_invalid_name _____________________
> assert response.data == b'Not Found'
E       AssertionError: assert b'<html>404</html>' == b'Not Found'
"""
    summary = summarize_failure_details(output)
    assert "test_create_user_duplicate" in summary
    assert "UNIQUE constraint failed" in summary
    assert "test_create_user_invalid_name" in summary
    assert "response.data == b'Not Found'" in summary
    assert len(summary) < 1200


def test_retry_feedback_includes_failed_test_body_without_project_specific_rules():
    code = "def test_duplicate(client):\n    client.get('/user/same')\n    response = client.get('/user/same')\n    assert response.status_code == 400\n"
    details = "________________ test_duplicate ________________\nE sqlalchemy.exc.IntegrityError: UNIQUE constraint failed"
    feedback = _failure_repair_context(code, details)
    assert "test_duplicate" in feedback
    assert "client.get('/user/same')" in feedback
    assert "replaced or corrected" in feedback.lower()
    feedback = _failure_repair_context(
        code,
        details + "\nE sqlalchemy.exc.IntegrityError: UNIQUE constraint failed: user.username",
    )
    assert "observed exception as evidence" in feedback
    assert "sqlalchemy" not in feedback.lower()
    assert "integrityerror" not in feedback.lower()
    assert "Failing test test_generated" not in feedback


def test_existing_suite_failures_are_sent_to_generator_as_immutable_diagnostics():
    context = _all_pytest_failure_context({
        "baseline_results": {"test_failures": [{
            "classname": "tests.test_auth", "name": "test_two_factor_requires_code",
            "outcome": "failure", "detail": "TypeError: provisioning_uri signature changed",
        }]},
        "execution_result": {"test_failures": [{
            "classname": "tests.test_structure", "name": "test_pages_and_linked_assets",
            "outcome": "failure", "detail": "TemplateNotFound: reports/index.html",
        }]},
    })
    assert "test_two_factor_requires_code" in context
    assert "test_pages_and_linked_assets" in context
    assert "Do not edit or delete existing project tests or application code" in context


def test_retry_merge_keeps_passing_tests_and_replaces_only_failed_tests():
    previous = (
        "import pytest\n"
        "@pytest.fixture\ndef client(): return object()\n"
        "def test_passed(client): assert client is not None\n"
        "def test_failed(client): assert client.bad()\n"
    )
    replacement = (
        "import pytest\n"
        "client = object()\n"
        "def test_failed():\n    with pytest.raises(ValueError):\n        client.bad()\n"
        "def test_another(client): assert client is not None\n"
    )
    merged = _merge_retry_tests(previous, replacement, ["test_failed"])
    assert "def test_passed" in merged
    assert "pytest.raises(ValueError)" in merged
    assert merged.count("def test_passed") == 1
    assert "def test_another" in merged
    assert "def test_failed(client):" in merged
    assert "client = object()" not in merged


def test_live_status_summarizes_running_and_completed_steps(tmp_path):
    event_path = tmp_path / "events.jsonl"
    event_path.write_text(
        '\n'.join([
            json.dumps({"node": "analyze", "status": "started", "iteration": 0, "timestamp": "t1"}),
            json.dumps({"node": "analyze", "status": "completed", "iteration": 0, "timestamp": "t2"}),
            json.dumps({"node": "generator", "status": "started", "iteration": 1, "timestamp": "t3"}),
            '{"node":"critic","status":',
        ]),
        encoding="utf-8",
    )
    steps = summarize_events(read_events(event_path))
    assert [(step["node"], step["status"]) for step in steps] == [
        ("analyze", "completed"),
        ("generator", "running"),
    ]
    assert steps[0]["finished_at"] == "t2"


def test_live_status_recognizes_legacy_generation_and_execution_event_names():
    steps = summarize_events([
        {"node": "generate", "status": "started", "iteration": 0, "timestamp": "t1"},
        {"node": "execute", "status": "started", "iteration": 0, "timestamp": "t2"},
    ])
    assert [(step["node"], step["status"]) for step in steps] == [
        ("generator", "running"), ("validation", "running"),
    ]


def test_critic_schema_preserves_but_marks_inconsistent_score_and_grounds_issues():
    test_source = "def test_value():\n    assert value() == 4\n"
    response = json.dumps({
        "score": 88,
        "dimensions": {"contract": 24, "assertions": 24, "edge_cases": 20, "independence": 20},
        "issues": [{"test_name": "test_value", "severity": "major", "evidence": "assert value() == 4", "reason": "Expected value is wrong", "suggestion": "Use the contract value"}],
        "summary": "One issue",
    })
    parsed = validate_critic_response(response, test_source)
    assert parsed["score"] == 88
    assert len(parsed["issues"]) == 1
    unsupported = json.loads(response)
    unsupported["issues"][0]["evidence"] = "not present"
    parsed = validate_critic_response(json.dumps(unsupported), test_source)
    assert parsed["issues"] == []
    assert len(parsed["unsupported_issues"]) == 1
    unsupported["score"] = 20
    parsed = validate_critic_response(json.dumps(unsupported), test_source)
    assert parsed["score"] == 88
    assert parsed["reported_score"] == 20
    assert parsed["score_consistent"] is False


def test_critic_contract_omits_global_score_and_python_calculates_it():
    from tools.critic_schema import critic_response_json_schema

    schema = critic_response_json_schema()
    assert "score" not in schema["properties"]
    response = {"dimensions": {"contract": 25, "assertions": 20, "edge_cases": 18, "independence": 22},
                "issues": [], "summary": "Evidence supports the checks.", "feedback_for_generator": [],
                "feedback_for_analyst": [], "next_iteration_strategy": "Use remaining branch evidence."}
    result = validate_critic_response(json.dumps(response), "def test_value():\n    assert value() == 2\n")
    assert result["score"] == 85
    assert result["reported_score"] is None
    assert result["score_consistent"] is True


def test_deterministic_branch_plan_does_not_require_literal_argument_shape():
    from agents.generic_pipeline import _deterministic_plan_gaps

    source = "def classify(value):\n    if value == 2:\n        return 'two'\n    return 'other'\n"
    plan = {"test_plan": [{"scenario_id": "classify-two", "category": "branch", "test_type": "unit",
                           "target": "solution.py::classify", "inputs": '{"value": 2}'}]}
    intelligence = {"architecture": {"modules": [{"file": "solution.py", "declarations": [
        {"name": "classify", "qualified_name": "classify", "signature": "classify(value)"}]}]}}
    generated = "def test_computed_value():\n    value = 1 + 1\n    assert classify(value) == 'two'\n"
    assert _deterministic_plan_gaps(generated, plan, intelligence) == []


def test_inconsistent_critic_score_fails_closed_with_execution_evidence(tmp_path, monkeypatch):
    response = json.dumps({
        "score": 18,
        "dimensions": {"contract": 25, "assertions": 25, "edge_cases": 25, "independence": 25},
        "issues": [], "summary": "Contradictory scores", "feedback_for_generator": [],
        "feedback_for_analyst": [], "next_iteration_strategy": "No new evidence.",
    })
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: response)
    result = critic_node({
        "run_dir": str(tmp_path), "iteration": 0,
        "generated_tests": "def test_value():\n    assert value() == 4\n",
        "source_context": "def value(): return 4\n", "task_context": "value returns 4",
        "execution_result": {"execution_status": "passed", "exit_code": 0,
                             "generated_passed": 1, "generated_failed": 0,
                             "generated_passed_tests": ["test_value"], "generated_failed_tests": [],
                             "coverage": {"totals": {"percent_covered": 100, "percent_branches_covered": 100}}},
        "coverage_available": False, "llm_calls": 0, "max_llm_calls": 2,
    })
    assert result["accepted"] is False
    assert result["critic_result"]["semantic_score"] == 100
    assert result["critic_result"]["critic_reported_score"] == 18
    assert result["critic_result"]["semantic_score_consistent"] is False
    assert result["critic_result"]["assessment_status"] == "uncertain"
    assert any("contradicts the sum" in item for item in result["critic_result"]["feedback"])


def test_critic_rejects_false_claim_about_explicit_value_error_assertion():
    test_source = "import pytest\ndef test_rejects_invalid():\n    with pytest.raises(ValueError):\n        clamp(5, 10, 3)\n"
    response = json.dumps({
        "score": 18,
        "dimensions": {"contract": 10, "assertions": 6, "edge_cases": 2, "independence": 0},
        "issues": [{"test_name": "test_rejects_invalid", "severity": "major", "evidence": "clamp(5, 10, 3)", "reason": "The test does not verify that function raises a ValueError.", "suggestion": "Add an exception assertion."}],
        "summary": "The exception check is absent.",
    })
    parsed = validate_critic_response(response, test_source)
    assert parsed["issues"] == []
    assert len(parsed["refuted_issues"]) == 1


def test_critic_rejects_noop_expected_value_and_existing_zero_division_check():
    test_source = (
        "import pytest\n"
        "def test_divide_positive_values(calculator):\n    assert calculator.divide(10, 2) == 5\n\n"
        "def test_divide_by_zero(calculator):\n    with pytest.raises(ZeroDivisionError):\n        calculator.divide(10, 0)\n"
    )
    response = json.dumps({
        "score": 0,
        "dimensions": {"contract": 0, "assertions": 0, "edge_cases": 0, "independence": 0},
        "issues": [
            {"test_name": "test_divide_positive_values", "severity": "major", "category": "test_defect",
             "evidence": "assert calculator.divide(10, 2) == 5",
             "reason": "Incorrect expected value: the result should be 5, not 5.",
             "suggestion": "Change the expected value to 5."},
            {"test_name": "test_divide_by_zero", "severity": "major", "category": "test_defect",
             "evidence": "with pytest.raises(ZeroDivisionError):",
             "reason": "The test does not verify that a ZeroDivisionError is raised.",
             "suggestion": "Add an assertion for ZeroDivisionError."},
        ],
    })
    parsed = validate_critic_response(response, test_source)
    assert parsed["issues"] == []
    assert len(parsed["refuted_issues"]) == 2
    assert parsed["unsupported_issues"] == []


def test_historical_math_service_critic_false_positives_are_refuted_and_route_to_review(tmp_path, monkeypatch):
    source = ("class Calculator:\n"
              "    def divide(self, numerator: float, denominator: float) -> float:\n"
              "        if denominator == 0:\n            raise ZeroDivisionError('denominator cannot be zero')\n"
              "        return numerator / denominator\n")
    tests = ("import pytest\n"
             "def test_divide_positive_values(calculator):\n    assert calculator.divide(10, 2) == 5\n"
             "def test_divide_negative_values(calculator):\n    assert calculator.divide(-10, -2) == 5\n"
             "def test_divide_by_zero(calculator):\n    with pytest.raises(ZeroDivisionError):\n        calculator.divide(10, 0)\n")
    response = {"score": 15, "dimensions": {"contract": 5, "assertions": 5, "edge_cases": 5, "independence": 0},
                "issues": [
                    {"test_name": "test_divide_positive_values", "severity": "major", "category": "test_defect",
                     "evidence": "assert calculator.divide(10, 2) == 5", "reason": "Incorrect expected value. The function should return 5, not 5.",
                     "suggestion": "Change expected value to 5."},
                    {"test_name": "test_divide_negative_values", "severity": "major", "category": "test_defect",
                     "evidence": "assert calculator.divide(-10, -2) == 5", "reason": "Incorrect expected value. The function should return -5, not 5.",
                     "suggestion": "Change expected value to -5."},
                    {"test_name": "test_divide_by_zero", "severity": "major", "category": "test_defect",
                     "evidence": "with pytest.raises(ZeroDivisionError):", "reason": "Test does not verify the correct exception message.",
                     "suggestion": "Add assertion to check the exception message."},
                ]}
    execution = {"execution_status": "passed", "exit_code": 0, "generated_passed": 3, "generated_failed": 0,
                 "generated_passed_tests": ["test_divide_positive_values", "test_divide_negative_values", "test_divide_by_zero"]}
    parsed = validate_critic_response(json.dumps(response), tests, execution, source_context=source)
    assert {item["test_name"] for item in parsed["refuted_issues"]} == {"test_divide_positive_values", "test_divide_negative_values"}
    assert not any(item["test_name"] in {"test_divide_positive_values", "test_divide_negative_values"} for item in parsed["unsupported_issues"])
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: json.dumps(response))
    review = critic_node({"run_dir": str(tmp_path), "iteration": 0, "generated_tests": tests, "source_context": source,
                          "execution_result": execution, "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8})
    assert review["accepted"] is False
    assert review["critic_uncertain"] is True
    assert review["critic_result"]["assessment_status"] == "uncertain"
    assert review["critic_repair_targets"] == []
    assert "critic_false_diagnostic" in review["critic_result"]["next_iteration_strategy"] or review["critic_result"]["critic_evidence_conflict"]["requires_human_review"]


def test_critic_deterministically_refutes_unsupported_expected_value_change_from_passing_test():
    source = "def test_divide_negative_values(calculator):\n    assert calculator.divide(-10, -2) == 5\n"
    response = json.dumps({
        "score": 20,
        "dimensions": {"contract": 8, "assertions": 4, "edge_cases": 4, "independence": 4},
        "issues": [{"test_name": "test_divide_negative_values", "severity": "major", "category": "test_defect",
                    "evidence": "assert calculator.divide(-10, -2) == 5",
                    "reason": "Incorrect expected value. Function should return 10.",
                    "suggestion": "Change expected value to 10."}],
    })
    parsed = validate_critic_response(response, source, {"generated_passed_tests": ["test_divide_negative_values"]})
    assert parsed["issues"] == []
    assert len(parsed["refuted_issues"]) == 1


def test_critic_rejects_self_contradictory_repair_that_repeats_existing_assertion():
    source = "def test_divide_negative_values(calculator):\n    assert calculator.divide(-10, -2) == 5\n"
    response = json.dumps({
        "score": 18,
        "dimensions": {"contract": 6, "assertions": 6, "edge_cases": 6, "independence": 0},
        "issues": [{"test_name": "test_divide_negative_values", "severity": "major", "category": "test_defect",
                    "evidence": "assert calculator.divide(-10, -2) == 5",
                    "reason": "The test does not assert the correct result for negative inputs.",
                    "suggestion": "Change the assertion to assert calculator.divide(-10, -2) == 5"}],
    })
    parsed = validate_critic_response(response, source, {"generated_passed_tests": ["test_divide_negative_values"]})
    assert parsed["issues"] == []
    assert len(parsed["refuted_issues"]) == 1


def test_critic_accepts_source_grounded_defect_evidence():
    tests = "def test_month_boundary():\n    assert valid_date('01-30-2022')\n"
    source = "def valid_date(value):\n    if month == 2 and day < 1 or day > 29:\n        return False\n"
    response = {
        "dimensions": {"contract": 8, "assertions": 20, "edge_cases": 8, "independence": 25},
        "dimension_justifications": {key: "Evidence reviewed." for key in ("contract", "assertions", "edge_cases", "independence")},
        "issues": [{"test_name": "test_month_boundary", "severity": "major", "category": "source_defect",
                    "evidence": "if month == 2 and day < 1 or day > 29:",
                    "reason": "The visible date contract accepts January 30, but this guard rejects every day above 29.",
                    "suggestion": "Report this source behavior as a defect; do not rewrite the generated oracle."}],
    }
    parsed = validate_critic_response(json.dumps(response), tests, source_context=source,
                                      contract_context="Dates use mm-dd-yyyy and valid calendar dates are accepted.")
    assert len(parsed["issues"]) == 1
    assert parsed["issues"][0]["category"] == "source_defect"
    assert parsed["unsupported_issues"] == []


def test_critic_normalizes_whitespace_for_coverage_execution_evidence():
    tests = "def test_prime_case():\n    assert is_prime(5)\n"
    evidence = json.dumps({"coverage": {"missing_branches": [[27, 30]]}}, separators=(",", ":"))
    response = {"dimensions": {"contract": 20, "assertions": 20, "edge_cases": 10, "independence": 25},
                "dimension_justifications": {key: "Evidence reviewed." for key in ("contract", "assertions", "edge_cases", "independence")},
                "issues": [{"test_name": "test_prime_case", "severity": "minor", "category": "test_defect",
                            "evidence": 'missing_branches [[27, 30]] indicates the branch returning "YES" is never exercised',
                            "reason": "The execution record leaves a branch unvisited.",
                            "suggestion": "If the branch has a specified behavior, add a distinct case."}]}
    parsed = validate_critic_response(json.dumps(response), tests, json.loads(evidence))
    assert len(parsed["issues"]) == 1
    assert parsed["unsupported_issues"] == []


def test_critic_treats_uncontracted_integer_output_claim_as_uncertainty():
    tests = "def test_tri():\n    assert tri(2) == 2.0\n"
    source = "def tri(n):\n    return n / 2 + 1\n"
    response = {"dimensions": {"contract": 5, "assertions": 20, "edge_cases": 15, "independence": 25},
                "dimension_justifications": {key: "Evidence reviewed." for key in ("contract", "assertions", "edge_cases", "independence")},
                "issues": [{"test_name": "test_tri", "severity": "major", "category": "source_defect",
                            "evidence": "return n / 2 + 1", "reason": "The function should return an integer.",
                            "suggestion": "Change division to integer division."}]}
    parsed = validate_critic_response(json.dumps(response), tests, source_context=source,
                                      contract_context="Return 1+n/2.")
    assert parsed["issues"] == []
    assert parsed["unsupported_issues"] == []
    assert parsed["uncertain_issues"][0]["category"] == "contract_uncertainty"
    assert "explicit integer-output contract" in parsed["uncertain_issues"][0]["validation"]


def test_critic_flags_dimension_rationale_conflicts_without_rewriting_scores():
    response = {"dimensions": {"contract": 0, "assertions": 20, "edge_cases": 20, "independence": 25},
                "dimension_justifications": {"contract": "The visible contract is fully satisfied.",
                                             "assertions": "Assertions are meaningful.",
                                             "edge_cases": "Coverage is substantially supported.",
                                             "independence": "Tests are independent."}, "issues": []}
    parsed = validate_critic_response(json.dumps(response), "def test_value():\n    assert 2 == 2\n")
    assert parsed["score_rationale_consistent"] is False
    assert parsed["score_rationale_conflicts"][0]["dimension"] == "contract"
    assert parsed["dimensions"]["contract"] == 0


def test_historical_humaneval_critic_findings_are_grounded_or_marked_uncertain():
    prime_test = "def test_intersection_composite_length_triggers_divisor_branch():\n    assert intersection((0, 10), (1, 10)) == 'NO'\n"
    prime_raw = {
        "dimensions": {"contract": 0, "assertions": 0, "edge_cases": 0, "independence": 0},
        "dimension_justifications": {"contract": "Implementation follows the documented definition and returns according to spec",
                                     "assertions": "No incorrect assertions; logic is sound",
                                     "edge_cases": "Source correctly handles non-overlap and zero-length intersections",
                                     "independence": "Function is pure with no shared state"},
        "issues": [{"test_name": "test_intersection_composite_length_triggers_divisor_branch", "severity": "major",
                    "category": "test_defect",
                    "evidence": 'missing_branches [[27, 30]] indicates the branch returning "YES" is never exercised',
                    "reason": "No generated test exercises a prime-length intersection.",
                    "suggestion": "Add a distinct prime-length intersection case."}],
    }
    parsed_prime = validate_critic_response(json.dumps(prime_raw), prime_test,
        {"coverage": {"missing_branches": [[27, 30]]}, "generated_passed_tests": ["test_intersection_composite_length_triggers_divisor_branch"]})
    assert len(parsed_prime["issues"]) == 1
    assert parsed_prime["issues"][0]["category"] == "test_defect"
    assert parsed_prime["score_rationale_consistent"] is False

    tri_source = "def tri(n):\n    return [i / 2 + 1 for i in range(n + 1)]\n"
    tri_tests = "def test_tri_base_case():\n    assert tri(0) == 1\n"
    tri_raw = {"dimensions": {"contract": 5, "assertions": 3, "edge_cases": 2, "independence": 0},
               "dimension_justifications": {"contract": "source returns floats for even n violating integer contract",
                                            "assertions": "generated tests miss broader assertions",
                                            "edge_cases": "only the base case is covered",
                                            "independence": "tests do not share state or depend on order"},
               "issues": [{"test_name": "tri", "severity": "major", "category": "source_defect",
                           "evidence": "i / 2 + 1", "reason": "division yields float instead of expected int",
                           "suggestion": "use integer division"}]}
    parsed_tri = validate_critic_response(json.dumps(tri_raw), tri_tests, source_context=tri_source,
                                          contract_context="Return 1+n/2.")
    assert parsed_tri["issues"] == []
    assert parsed_tri["unsupported_issues"] == []
    assert parsed_tri["uncertain_issues"][0]["category"] == "contract_uncertainty"


def test_historical_humaneval_127_gap_routes_to_a_repair_despite_score_uncertainty(tmp_path, monkeypatch):
    tests = (
        "import pytest\nfrom solution import intersection\n\n"
        "@pytest.mark.smarttest_unit\n"
        "def test_intersection_composite_length_triggers_divisor_branch():\n"
        "    assert intersection((0, 10), (1, 10)) == 'NO'\n"
    )
    response = {
        "dimensions": {"contract": 0, "assertions": 0, "edge_cases": 0, "independence": 0},
        "dimension_justifications": {"contract": "Implementation follows the documented definition and returns according to spec",
                                     "assertions": "No incorrect assertions; logic is sound",
                                     "edge_cases": "Source correctly handles non-overlap and zero-length intersections",
                                     "independence": "Function is pure with no shared state"},
        "issues": [{"test_name": "test_intersection_composite_length_triggers_divisor_branch", "severity": "major",
                    "category": "test_defect",
                    "evidence": 'missing_branches [[27, 30]] indicates the branch returning "YES" is never exercised',
                    "reason": "No generated test exercises a prime-length intersection.",
                    "suggestion": "Add a distinct prime-length intersection case."}],
    }
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_args, **_kwargs: json.dumps(response))
    review = critic_node({
        "run_dir": str(tmp_path), "iteration": 0, "generated_tests": tests,
        "source_context": "def intersection(left, right):\n    ...\n",
        "execution_result": {"execution_status": "passed", "exit_code": 0,
                             "generated_passed": 1, "generated_failed": 0,
                             "generated_passed_tests": ["test_intersection_composite_length_triggers_divisor_branch"],
                             "generated_failed_tests": [],
                             "coverage": {"totals": {"percent_statements_covered": 93.75,
                                                       "percent_branches_covered": 90.0},
                                          "files": {"solution.py": {"missing_branches": [[27, 30]]}}}},
        "coverage_available": True, "coverage_before": 75.0, "llm_calls": 0, "max_llm_calls": 8,
        "max_iterations": 2,
    })
    assert review["accepted"] is False
    assert review["critic_uncertain"] is True
    assert review["critic_repair_targets"] == ["test_intersection_composite_length_triggers_divisor_branch"]
    assert generic_workflow._retry_or_finish({**review, "repair_attempt": 0, "iteration": 0,
                                              "llm_calls": 1, "max_llm_calls": 8,
                                              "max_repair_attempts": 2, "max_iterations": 2,
                                              "execution_result": {"execution_status": "passed"}}) == "repair"


@pytest.mark.parametrize(("numerator", "denominator", "expected", "false_expected"), [
    (-10, -2, 5, -5), (-10, 2, -5, 5), (10, -2, -5, 5),
])
def test_critic_deterministically_refutes_wrong_division_sign_recommendations(numerator, denominator, expected, false_expected):
    test_source = f"def test_division(calculator):\n    assert calculator.divide({numerator}, {denominator}) == {expected}\n"
    source = "class Calculator:\n    def divide(self, numerator, denominator):\n        return numerator / denominator\n"
    report = {"score": 21, "dimensions": {"contract": 7, "assertions": 7, "edge_cases": 7, "independence": 0},
              "issues": [{"test_name": "test_division", "severity": "major", "category": "test_defect",
                          "evidence": f"assert calculator.divide({numerator}, {denominator}) == {expected}",
                          "reason": f"Incorrect expected value; the function should return {false_expected}.",
                          "suggestion": f"Change assertion to assert calculator.divide({numerator}, {denominator}) == {false_expected}"}]}
    parsed = validate_critic_response(json.dumps(report), test_source, source_context=source)
    assert parsed["issues"] == []
    assert len(parsed["refuted_issues"]) == 1
    assert parsed["uncertain_issues"] == []


def test_critic_supports_a_real_wrong_oracle_from_source_expression():
    source = "def calculate(left, right):\n    return left - right\n"
    tests = "def test_result():\n    assert calculate(9, 4) == 4\n"
    report = {"score": 80, "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20},
              "issues": [{"test_name": "test_result", "severity": "major", "category": "test_defect",
                          "evidence": "assert calculate(9, 4) == 4", "reason": "Incorrect expected value; expected result is 5.",
                          "suggestion": "Change assertion to assert calculate(9, 4) == 5"}]}
    parsed = validate_critic_response(json.dumps(report), tests, source_context=source)
    assert parsed["issues"][0]["category"] == "test_defect"
    assert parsed["issues"][0]["confidence"] == "medium"
    assert parsed["uncertain_issues"] == []


def test_critic_refutes_exception_claim_using_source_branch_and_passing_pytest_evidence():
    source = "def clamp(value, lower, upper):\n    if lower > upper:\n        raise ValueError('invalid bounds')\n    return value\n"
    tests = "import pytest\ndef test_invalid_bounds():\n    with pytest.raises(ValueError):\n        clamp(value=0, lower=1, upper=0)\n"
    report = {"score": 25, "dimensions": {"contract": 0, "assertions": 0, "edge_cases": 0, "independence": 25},
              "issues": [{"test_name": "test_invalid_bounds", "severity": "critical", "category": "test_defect",
                          "evidence": "clamp(value=0, lower=1, upper=0)",
                          "reason": "The function does not raise a ValueError for these test inputs.",
                          "suggestion": "Add an assertion that it raises ValueError."}]}
    parsed = validate_critic_response(json.dumps(report), tests,
                                      {"generated_passed_tests": ["test_invalid_bounds"]}, source_context=source)
    assert parsed["issues"] == []
    assert len(parsed["refuted_issues"]) == 1
    assert "satisfies source condition" in parsed["refuted_issues"][0]["validation"]


def test_low_critic_score_conflicting_with_passed_branch_proof_requires_review_not_rejection(tmp_path, monkeypatch):
    source = "def clamp(value, lower, upper):\n    if lower > upper:\n        raise ValueError('invalid bounds')\n    return value\n"
    tests = "import pytest\ndef test_invalid_bounds():\n    with pytest.raises(ValueError):\n        clamp(value=0, lower=1, upper=0)\n"
    response = {"score": 25, "dimensions": {"contract": 0, "assertions": 0, "edge_cases": 0, "independence": 25},
                "issues": [{"test_name": "test_invalid_bounds", "severity": "critical", "category": "test_defect",
                            "evidence": "clamp(value=0, lower=1, upper=0)",
                            "reason": "The function does not raise a ValueError for these test inputs.",
                            "suggestion": "Add an assertion that it raises ValueError."}]}
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: json.dumps(response))
    review = critic_node({"run_dir": str(tmp_path), "iteration": 0, "generated_tests": tests, "source_context": source,
                          "execution_result": {"execution_status": "passed", "exit_code": 0, "generated_passed": 1,
                                               "generated_failed": 0, "generated_passed_tests": ["test_invalid_bounds"]},
                          "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8})
    assert review["accepted"] is False
    assert review["critic_uncertain"] is True
    assert review["critic_result"]["assessment_status"] == "uncertain"
    assert review["critic_result"]["critic_evidence_conflict"]["requires_human_review"] is True
    assert review["critic_repair_targets"] == []


def test_humaneval127_unsupported_closed_interval_claim_stays_uncertain_without_repair(tmp_path, monkeypatch):
    source = '''def intersection(interval1, interval2):
    """Example: intersection((1, 3), (2, 4)) is (2, 3), whose length is 1, not prime."""
    l = max(interval1[0], interval2[0])
    r = min(interval1[1], interval2[1])
    length = r - l
    if length > 0 and is_prime(length):
        return "YES"
    return "NO"
'''
    tests = '''def test_intersection_prime_length_yes():
    assert intersection((0, 5), (3, 5)) == "YES"
def test_intersection_nonprime_length_no():
    assert intersection((1, 7), (3, 7)) == "NO"
def test_intersection_no_overlap_returns_no():
    assert intersection((1, 2), (3, 4)) == "NO"
    assert intersection((5, 5), (5, 5)) == "NO"
def test_intersection_is_prime_edge_cases():
    assert intersection((0, 1), (2, 3)) == "NO"
    assert intersection((0, 2), (1, 2)) == "NO"
    assert intersection((0, 3), (1, 3)) == "YES"
'''
    response = {
        "dimensions": {"contract": 4, "assertions": 6, "edge_cases": 5, "independence": 20},
        "dimension_justifications": {
            "contract": "Generated tests miss the closed-interval length definition, leaving contract partially unchecked.",
            "assertions": "Tests assert correct outputs for several scenarios but omit the off-by-one case.",
            "edge_cases": "Edge-case test covers negative bounds but not the minimal overlapping interval where start equals end.",
            "independence": "All tests are independent and do not share mutable state.",
        },
        "issues": [{"test_name": "source", "severity": "major", "category": "source_defect",
                    "evidence": "length = r - l", "reason": "Off-by-one error for closed intervals, length should be r - l + 1.",
                    "suggestion": "Change to length = r - l + 1."}],
        "summary": "The passing suite misses the closed-interval definition.",
        "feedback_for_generator": [], "feedback_for_analyst": [], "next_iteration_strategy": "Review the contract.",
    }
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: json.dumps(response))
    execution = {"execution_status": "passed", "exit_code": 0, "collected_tests": 5, "passed_tests": 5,
                 "failed_tests": 0, "generated_passed": 4, "generated_failed": 0,
                 "generated_passed_tests": ["test_intersection_prime_length_yes", "test_intersection_nonprime_length_no",
                                             "test_intersection_no_overlap_returns_no", "test_intersection_is_prime_edge_cases"],
                 "generated_failed_tests": [],
                 "coverage": {"totals": {"percent_statements_covered": 93.75, "percent_branches_covered": 80,
                                           "percent_covered": 88.46, "num_statements": 16, "num_branches": 10,
                                           "missing_lines": 1, "missing_branches": 2}}}
    result = critic_node({"run_dir": str(tmp_path), "iteration": 0, "generated_tests": tests,
                          "source_context": source, "task_context": "The supplied example defines intersection length as r-l.",
                          "execution_result": execution, "baseline_results": {"exit_code": 0},
                          "coverage_before": 75, "coverage_after": 93.75,
                          "branch_coverage_before": 50, "branch_coverage_after": 80,
                          "coverage_available": True, "llm_calls": 0, "max_llm_calls": 8})
    critic = result["critic_result"]
    assert critic["semantic_score"] == 40
    assert critic["score"] == 85
    assert critic["semantic_unsupported_issues"][0]["test_name"] == "source"
    assert critic["issues"] == []
    assert critic["assessment_status"] == "uncertain" and critic["accepted"] is False
    assert result["critic_repair_targets"] == []


def test_critic_repair_attempt_preserves_each_prompt_and_raw_response(tmp_path, monkeypatch):
    responses = [
        {"summary": "first assessment", "dimensions": {"contract": 25, "assertions": 25, "edge_cases": 25, "independence": 25}},
        {"summary": "second assessment", "dimensions": {"contract": 25, "assertions": 25, "edge_cases": 25, "independence": 25}},
    ]
    for response in responses:
        response["dimension_justifications"] = {name: "The supplied test proves this dimension." for name in ("contract", "assertions", "edge_cases", "independence")}
        response.update({"issues": [], "feedback_for_generator": [], "feedback_for_analyst": [],
                         "next_iteration_strategy": "No repair needed."})
    raw_responses = [json.dumps(response) for response in responses]
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: raw_responses.pop(0))
    base = {"run_dir": str(tmp_path), "iteration": 0, "generated_tests": "def test_value():\n    assert value() == 1\n",
            "source_context": "def value():\n    return 1\n", "task_context": "value returns 1",
            "execution_result": {"execution_status": "passed", "exit_code": 0, "generated_passed": 1,
                                 "generated_failed": 0, "generated_passed_tests": ["test_value"]},
            "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8}
    critic_node(base | {"repair_attempt": 0})
    critic_node(base | {"repair_attempt": 1})
    first_prompt = tmp_path / "prompts" / "critic_iteration-0.txt"
    second_prompt = tmp_path / "prompts" / "critic_iteration-0_repair-1.txt"
    first_response = tmp_path / "critic_response_iteration-0.txt"
    second_response = tmp_path / "critic_response_iteration-0_repair-1.txt"
    assert first_prompt.is_file() and second_prompt.is_file()
    assert first_response.read_text(encoding="utf-8") == json.dumps(responses[0])
    assert second_response.read_text(encoding="utf-8") == json.dumps(responses[1])


def test_historical_python_functions_false_branch_critic_requires_review_not_rejection(tmp_path, monkeypatch):
    source = ("def clamp(value, lower, upper):\n"
              "    if lower > upper:\n        raise ValueError('lower must not exceed upper')\n"
              "    return max(lower, min(value, upper))\n")
    tests = ("import pytest\n"
             "def test_smarttest_clamp_branch_1():\n"
             "    with pytest.raises(ValueError):\n"
             "        clamp(value=0, lower=1, upper=0)\n")
    response = {"score": 0, "dimensions": {"contract": 0, "assertions": 0, "edge_cases": 0, "independence": 25},
                "issues": [{"test_name": "test_smarttest_clamp_branch_1", "severity": "critical",
                            "category": "test_defect", "evidence": "clamp(value=0, lower=1, upper=0)",
                            "reason": "The test does not cover the case where the upper bound is less than the lower bound, which is an invalid contract for clamp.",
                            "suggestion": "Remove the test or adjust it to handle the invalid contract."}]}
    execution = {"execution_status": "passed", "exit_code": 0, "generated_passed": 1, "generated_failed": 0,
                 "generated_passed_tests": ["test_smarttest_clamp_branch_1"], "generated_failed_tests": [],
                 "coverage": {"totals": {"percent_covered": 100.0, "percent_branches_covered": 100.0}}}
    parsed = validate_critic_response(json.dumps(response), tests, execution, source_context=source)
    assert parsed["issues"] == []
    assert len(parsed["refuted_issues"]) == 1
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: json.dumps(response))
    review = critic_node({"run_dir": str(tmp_path), "iteration": 0, "generated_tests": tests, "source_context": source,
                          "execution_result": execution, "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8})
    assert review["accepted"] is False
    assert review["critic_uncertain"] is True
    assert review["critic_result"]["assessment_status"] == "uncertain"
    assert review["critic_repair_targets"] == []
    assert review["critic_result"]["critic_evidence_conflict"]["requires_human_review"] is True


def test_historical_python_functions_unsupported_critic_claim_cannot_auto_reject(tmp_path, monkeypatch):
    source = "def clamp(value, lower, upper):\n    if lower > upper:\n        raise ValueError('lower must not exceed upper')\n    return max(lower, min(value, upper))\n"
    tests = ("import pytest\n"
             "def test_smarttest_clamp_branch_1():\n"
             "    with pytest.raises(ValueError):\n"
             "        clamp(value=None, lower=1, upper=0)\n")
    response = {"score": 25, "dimensions": {"contract": 0, "assertions": 0, "edge_cases": 0, "independence": 25},
                "issues": [{"test_name": "test_smarttest_clamp_branch_1", "severity": "critical", "category": "test_defect",
                            "evidence": "The test checks for a ValueError when calling clamp with None as the value, but the function does not raise a ValueError when the value is None.",
                            "reason": "The function does not handle None as a valid input.",
                            "suggestion": "Add a check for None in the function and raise ValueError."}]}
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: json.dumps(response))
    review = critic_node({"run_dir": str(tmp_path), "iteration": 0, "generated_tests": tests, "source_context": source,
                          "execution_result": {"execution_status": "passed", "exit_code": 0, "generated_passed": 1,
                                               "generated_failed": 0, "generated_passed_tests": ["test_smarttest_clamp_branch_1"]},
                          "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8})
    assert review["critic_result"]["semantic_unsupported_issues"]
    assert review["critic_uncertain"] is True
    assert review["critic_result"]["assessment_status"] == "uncertain"
    assert review["accepted"] is False
    assert review["critic_repair_targets"] == []


def test_critic_marks_unproven_expected_value_claim_as_uncertain():
    tests = "def test_result():\n    assert unknown_call() == 4\n"
    report = {"score": 80, "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20},
              "issues": [{"test_name": "test_result", "severity": "major", "category": "test_defect",
                          "evidence": "assert unknown_call() == 4", "reason": "Incorrect expected value; expected result is 5.",
                          "suggestion": "Change expected value to 5"}]}
    parsed = validate_critic_response(json.dumps(report), tests)
    assert parsed["issues"][0]["category"] == "contract_uncertainty"
    assert parsed["issues"][0]["confidence"] == "low"
    assert len(parsed["uncertain_issues"]) == 1


def test_critic_rejects_claim_that_zero_division_scenario_is_missing_when_present():
    tests = ("import pytest\n"
             "def test_divide_by_zero(calculator):\n"
             "    with pytest.raises(ZeroDivisionError):\n        calculator.divide(10, 0)\n"
             "def test_negative(calculator):\n    assert calculator.divide(-10, -2) == 5\n")
    evidence = "def test_negative(calculator):"
    report = {"score": 80, "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20},
              "issues": [{"test_name": "test_negative", "severity": "minor", "category": "test_defect", "evidence": evidence,
                          "reason": "The suite does not cover division by zero.", "suggestion": "Add a zero-denominator test."}]}
    parsed = validate_critic_response(json.dumps(report), tests)
    assert parsed["issues"] == []
    assert len(parsed["refuted_issues"]) == 1


def test_exception_message_suggestion_is_optional_not_a_critical_repair():
    tests = "import pytest\ndef test_zero(calculator):\n    with pytest.raises(ZeroDivisionError):\n        calculator.divide(10, 0)\n"
    report = {"score": 80, "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20},
              "issues": [{"test_name": "test_zero", "severity": "critical", "category": "test_defect",
                          "evidence": "with pytest.raises(ZeroDivisionError):", "reason": "The test does not assert the correct exception message.",
                          "suggestion": "Capture exc_info and assert the message."}]}
    parsed = validate_critic_response(json.dumps(report), tests)
    assert parsed["issues"][0]["severity"] == "minor"
    assert parsed["issues"][0]["confidence"] == "low"


def test_deterministic_independence_uses_function_scope_fixtures_and_detects_coupling():
    independent = "def test_one(calculator):\n    assert calculator.divide(4, 2) == 2\ndef test_two(calculator):\n    assert calculator.divide(-4, -2) == 2\n"
    fixtures = "import pytest\n@pytest.fixture\ndef calculator():\n    return Calculator()\n"
    assert deterministic_independence_score(independent, fixtures) == 25
    shared_fixture = fixtures.replace("@pytest.fixture", '@pytest.fixture(scope="module")')
    assert deterministic_independence_score(independent, shared_fixture) == 0
    dependent = independent + "\ndef test_three():\n    test_one(None)\n"
    assert deterministic_independence_score(dependent, fixtures) == 0


def test_false_positive_critic_finding_does_not_route_generator_repair(tmp_path, monkeypatch):
    source = "class Calculator:\n    def divide(self, numerator, denominator):\n        return numerator / denominator\n"
    tests = "def test_divide_negative(calculator):\n    assert calculator.divide(-10, -2) == 5.0\n"
    response = {"score": 21, "dimensions": {"contract": 7, "assertions": 7, "edge_cases": 7, "independence": 0},
                "issues": [{"test_name": "test_divide_negative", "severity": "major", "category": "test_defect",
                            "evidence": "assert calculator.divide(-10, -2) == 5.0",
                            "reason": "Incorrect expected value; function should return -5.0.",
                            "suggestion": "Change assertion to assert calculator.divide(-10, -2) == -5.0"}],
                "feedback_for_generator": ["Change the expected value."], "feedback_for_analyst": []}
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: json.dumps(response))
    review = critic_node({"run_dir": str(tmp_path), "iteration": 0, "generated_tests": tests, "source_context": source,
                          "execution_result": {"execution_status": "passed", "exit_code": 0, "generated_passed": 1,
                                               "generated_failed": 0, "generated_passed_tests": ["test_divide_negative"]},
                          "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8})
    assert review["critic_repair_targets"] == []
    assert review["actionable_generator_targets"] == []
    assert review["critic_result"]["semantic_refuted_issues"]


def test_unresolved_expected_value_disagreement_stops_as_uncertain_without_repair(tmp_path, monkeypatch):
    response = {"score": 80, "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20},
                "issues": [{"test_name": "test_value", "severity": "major", "category": "test_defect",
                            "evidence": "assert external_value() == 4", "reason": "Incorrect expected value; expected result is 5.",
                            "suggestion": "Change expected value to 5"}]}
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: json.dumps(response))
    review = critic_node({"run_dir": str(tmp_path), "iteration": 0,
                          "generated_tests": "def test_value():\n    assert external_value() == 4\n",
                          "execution_result": {"execution_status": "passed", "exit_code": 0, "generated_passed": 1,
                                               "generated_failed": 0, "generated_passed_tests": ["test_value"]},
                          "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8})
    assert review["critic_uncertain"] is True
    assert review["accepted"] is False
    assert review["critic_repair_targets"] == []
    assert generic_workflow._retry_or_finish({"critic_uncertain": True, "iteration": 0, "max_iterations": 5}) == "finalize"


def test_minor_critic_suggestions_do_not_reject_or_trigger_repair(tmp_path, monkeypatch):
    response = {"score": 80, "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20},
                "issues": [{"test_name": "test_value", "severity": "minor", "category": "test_defect",
                            "evidence": "assert value() == 4", "reason": "Could add a larger input.",
                            "suggestion": "Optionally add a larger input."}]}
    monkeypatch.setattr("agents.generic_pipeline.ask_llm_json", lambda *_a, **_k: json.dumps(response))
    review = critic_node({"run_dir": str(tmp_path), "iteration": 0,
                          "generated_tests": "def test_value():\n    assert value() == 4\n", "source_context": "def value(): return 4",
                          "execution_result": {"execution_status": "passed", "exit_code": 0, "generated_passed": 1,
                                               "generated_failed": 0, "generated_passed_tests": ["test_value"]},
                          "coverage_available": False, "llm_calls": 0, "max_llm_calls": 8})
    assert review["critic_repair_targets"] == []
    assert review["accepted"] is True
    assert next(task for task in review["problem_ledger"] if task["test"] == "test_value")["owner"] == "critic"


def test_ollama_json_client_requests_native_json_response_mode(monkeypatch):
    calls = {}

    def fake_chat_ollama(**kwargs):
        calls.update(kwargs)
        return object()

    monkeypatch.setattr(ollama_json, "ChatOllama", fake_chat_ollama)
    ollama_json.get_json_llm()
    assert calls["format"] == "json"


def test_ollama_critic_uses_constrained_schema_and_strict_single_json_response(monkeypatch):
    from tools.critic_schema import critic_response_json_schema

    calls = {}
    monkeypatch.setattr(ollama_json, "ChatOllama", lambda **kwargs: calls.update(kwargs) or object())
    schema = critic_response_json_schema()
    ollama_json.get_json_llm(json_schema=schema)
    assert calls["format"] == schema
    assert calls["format"]["properties"]["issues"]["maxItems"] == 2
    with pytest.raises(ValueError, match="outside"):
        validate_critic_response(
            'Here is the result: {"score":100,"dimensions":{"contract":25,"assertions":25,"edge_cases":25,"independence":25},"issues":[],"summary":"ok"} trailing',
            "def test_x(): assert True",
        )


def test_saved_run_critic_replay_recomputes_acceptance(tmp_path):
    run_dir = tmp_path / "run"
    tests_dir = run_dir / "generated_tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_generated.py").write_text("def test_answer():\n    assert 2 + 2 == 4\n", encoding="utf-8")
    report = {"iterations": 1, "coverage_before": 50, "coverage_after": 100, "execution": {"exit_code": 0, "generated_passed": 1, "generated_failed": 0}}
    (run_dir / "report.json").write_text(json.dumps(report), encoding="utf-8")
    response = run_dir / "critic_response_iteration-0.txt"
    response.write_text(json.dumps({
        "score": 80,
        "dimensions": {"contract": 20, "assertions": 20, "edge_cases": 20, "independence": 20},
        "issues": [], "summary": "Tests are sound.",
    }), encoding="utf-8")
    replay = review_project_run(run_dir, None, 70)
    assert replay["result"]["status"] == "accepted"
    assert replay["path"].is_file()


def test_zip_materialization_rejects_parent_traversal(tmp_path):
    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as file:
        file.writestr("../escaped.py", "bad = True")
    with pytest.raises(ValueError, match="Unsafe ZIP member"):
        materialize_source(archive, tmp_path / "extract")
    assert not (tmp_path / "escaped.py").exists()


def test_git_source_rejects_embedded_credentials(tmp_path):
    with pytest.raises(ValueError, match="cannot embed"):
        materialize_source("https://user:secret@example.com/org/repo.git", tmp_path / "clone")
    assert not (tmp_path / "clone").exists()


def test_zip_materialization_unpacks_safe_project(tmp_path):
    archive = tmp_path / "project.zip"
    with zipfile.ZipFile(archive, "w") as file:
        file.writestr("sample/src/app.py", "def run(): return 1")
    root, source_kind = materialize_source(archive, tmp_path / "extract")
    assert source_kind == "zip"
    assert (root / "src" / "app.py").is_file()


def test_langgraph_retries_then_accepts_with_iteration_bound(tmp_path, monkeypatch):
    counts = {"generate": 0, "execute": 0, "critic": 0}

    def analyze(_state):
        return {"coverage_before": 50}

    def generate(_state):
        counts["generate"] += 1
        return {"generated_tests": f"iteration {counts['generate']}"}

    def execute(_state):
        counts["execute"] += 1
        return {"execution_result": {"exit_code": 0}}

    def critic(_state):
        counts["critic"] += 1
        return {"accepted": counts["critic"] == 2, "critic_feedback": "repair",
                "critic_repair_targets": ["test_generated"], "actionable_generator_targets": ["test_generated"]}

    def finalize(_state):
        return {"stage": "completed"}

    monkeypatch.setattr(generic_workflow, "analyze_node", analyze)
    monkeypatch.setattr(generic_workflow, "plan_node", lambda _state: {"test_plan": [{"scenario_id": "S1"}]})
    monkeypatch.setattr(generic_workflow, "generate_node", generate)
    monkeypatch.setattr(generic_workflow, "execute_node", execute)
    monkeypatch.setattr(generic_workflow, "critic_node", critic)
    monkeypatch.setattr(generic_workflow, "finalize_node", finalize)
    result = generic_workflow.build_generic_workflow().invoke({
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 0, "max_iterations": 2,
        "max_repair_attempts": 0,
    })
    assert counts == {"generate": 2, "execute": 2, "critic": 2}
    assert result["accepted"] is True
    assert result["iteration"] == 1


def test_langgraph_repairs_actionable_test_inside_same_iteration(tmp_path, monkeypatch):
    counts = {"generate": 0, "execute": 0, "critic": 0}

    def analyze(_state):
        return {"coverage_before": 50}

    def generate(state):
        counts["generate"] += 1
        return {
            "generated_tests": f"candidate {counts['generate']}",
            "execution_result": {}, "generation_error": None,
        }

    def execute(_state):
        counts["execute"] += 1
        if counts["execute"] == 1:
            return {"execution_result": {"exit_code": 1, "generated_failed_tests": ["test_bad"]}}
        return {"execution_result": {"exit_code": 0, "generated_failed_tests": []}}

    def critic(_state):
        counts["critic"] += 1
        if counts["critic"] == 1:
            return {"accepted": False, "actionable_generator_targets": ["test_bad"]}
        return {"accepted": True, "actionable_generator_targets": []}

    monkeypatch.setattr(generic_workflow, "analyze_node", analyze)
    monkeypatch.setattr(generic_workflow, "generate_node", generate)
    monkeypatch.setattr(generic_workflow, "execute_node", execute)
    monkeypatch.setattr(generic_workflow, "critic_node", critic)
    monkeypatch.setattr(generic_workflow, "finalize_node", lambda _state: {"stage": "completed"})
    result = generic_workflow.build_generic_workflow().invoke({
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 0,
        "max_iterations": 1, "max_llm_calls": 6,
    })
    assert counts == {"generate": 2, "execute": 2, "critic": 2}
    assert result["iteration"] == 0
    assert result["repair_attempt"] == 1


def test_langgraph_repeats_repair_when_critic_finding_persists_with_bound(tmp_path, monkeypatch):
    counts = {"generate": 0, "execute": 0, "critic": 0}

    monkeypatch.setattr(generic_workflow, "analyze_node", lambda _state: {"coverage_before": 50})
    def generate(state):
        counts["generate"] += 1
        return {"generated_tests": f"candidate {counts['generate']}", "execution_result": {}, "generation_error": None}
    def execute(_state):
        counts["execute"] += 1
        return {"execution_result": {"exit_code": 0, "generated_failed_tests": []}}
    def critic(_state):
        counts["critic"] += 1
        if counts["critic"] < 3:
            return {"accepted": False, "critic_repair_targets": ["test_value"]}
        return {"accepted": False, "critic_repair_targets": ["test_value"]}
    monkeypatch.setattr(generic_workflow, "generate_node", generate)
    monkeypatch.setattr(generic_workflow, "execute_node", execute)
    monkeypatch.setattr(generic_workflow, "critic_node", critic)
    monkeypatch.setattr(generic_workflow, "finalize_node", lambda _state: {"stage": "completed"})
    result = generic_workflow.build_generic_workflow().invoke({
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 0,
        "max_iterations": 1, "max_llm_calls": 12, "max_repair_attempts": 2,
    })
    assert counts == {"generate": 3, "execute": 3, "critic": 3}
    assert result["repair_attempt"] == 2


def test_langgraph_still_runs_test_cycle_when_baseline_coverage_is_complete(tmp_path, monkeypatch):
    counts = {"generate": 0, "execute": 0, "critic": 0, "finalize": 0}

    def analyze(_state):
        return {"coverage_saturated": True, "coverage_before": 100, "branch_coverage_before": 100}

    def generate(_state):
        counts["generate"] += 1
        return {"generated_tests": "def test_generated(): assert True"}

    def execute(_state):
        counts["execute"] += 1
        return {"execution_result": {"exit_code": 0}}

    def critic(_state):
        counts["critic"] += 1
        return {"accepted": True}

    def finalize(_state):
        counts["finalize"] += 1
        return {"stage": "completed"}

    monkeypatch.setattr(generic_workflow, "analyze_node", analyze)
    monkeypatch.setattr(generic_workflow, "execute_node", execute)
    monkeypatch.setattr(generic_workflow, "critic_node", critic)
    monkeypatch.setattr(generic_workflow, "generate_node", generate)
    monkeypatch.setattr(generic_workflow, "finalize_node", finalize)
    result = generic_workflow.build_generic_workflow().invoke({
        "project_path": str(tmp_path), "run_dir": str(tmp_path / "run"), "iteration": 0, "max_iterations": 3,
    })
    assert counts == {"generate": 1, "execute": 1, "critic": 1, "finalize": 1}
    assert result["iteration"] == 0


def test_docker_runner_stages_tests_and_enforces_container_policy(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    src_package = project / "src" / "sample_package"
    src_package.mkdir(parents=True)
    (src_package / "__init__.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    (project / "tests").mkdir()
    (project / "tests" / "test_app.py").write_text("from sample_package import add\ndef test_add(): assert add(1, 2) == 3\n", encoding="utf-8")
    applied_dir = project / "tests" / "smarttest_generated"
    applied_dir.mkdir()
    applied_test = applied_dir / "test_applied.py"
    applied_test.write_text(
        "import pytest\n@pytest.mark.smarttest_unit\ndef test_generated(): assert True\n",
        encoding="utf-8",
    )
    (project / "pytest.ini").write_text("[pytest]\npython_files = test_*.py\n", encoding="utf-8")
    (project / ".env").write_text("SECRET=hidden\n", encoding="utf-8")
    (project / "templates" / "reports").mkdir(parents=True)
    (project / "templates" / "reports" / "index.html").write_text("<h1>Reports</h1>", encoding="utf-8")
    (project / "experiments").mkdir()
    (project / "experiments" / "analysis.py").write_text("VALUE = 1\n", encoding="utf-8")
    calls = []
    lifecycle = {"started": False, "config_written": False, "pytest_released": False, "exports": []}

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[:2] == ["docker", "build"]:
            return subprocess.CompletedProcess(command, 0, "built", "")
        if command[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(command, 0, "image", "")
        if command[:2] == ["docker", "exec"]:
            assert lifecycle["started"], "Docker exec must happen only after docker run starts the container and mounts tmpfs"
            if command[2] == "-i":
                assert command[4:6] == ["sh", "-c"]
                assert b"[pytest]" in kwargs["input"]
                lifecycle["config_written"] = True
                return subprocess.CompletedProcess(command, 0, b"", b"")
            if command[3] == "test":
                assert lifecycle["pytest_released"]
                return subprocess.CompletedProcess(command, 0, "", "")
            if command[3] == "cat":
                return subprocess.CompletedProcess(command, 0, "0", "")
            if command[3] == "touch":
                assert lifecycle["config_written"], "pytest start gate must follow config creation inside the container"
                lifecycle["pytest_released"] = True
                return subprocess.CompletedProcess(command, 0, "", "")
            if command[3] in {"mkdir", "chmod"}:
                return subprocess.CompletedProcess(command, 0, "", "")
            files = {"pytest.xml": b"<testsuite tests='1'></testsuite>", "coverage.json": b'{"totals":{"percent_covered":100,"percent_branches_covered":100}}', "runner.log": b"2 passed in 0.1s"}
            name = command[-1].rsplit("/", 1)[-1]
            if name in files:
                lifecycle["exports"].append(name)
            return subprocess.CompletedProcess(command, 0 if name in files else 1, files.get(name, b""), b"")
        if command[:3] == ["docker", "rm", "-f"]:
            assert {"pytest.xml", "coverage.json", "runner.log"}.issubset(lifecycle["exports"]), "results must be read before tmpfs/container teardown"
            return subprocess.CompletedProcess(command, 0, "", "")
        assert command[:3] == ["docker", "run", "-d"]
        lifecycle["started"] = True
        env_file_path = Path(command[command.index("--env-file") + 1])
        assert env_file_path.is_file()
        assert "DATABASE_URL=sqlite+aiosqlite:///:memory:" in env_file_path.read_text(encoding="utf-8")
        assert "SECRET_KEY=synthetic-test-value" in env_file_path.read_text(encoding="utf-8")
        assert "synthetic-test-value" not in " ".join(command)
        bind = next(value for value in command if value.startswith("type=bind,source="))
        mounted = Path(bind.split("source=", 1)[1].split(",target=", 1)[0])
        assert (mounted / "pytest.ini").is_file()
        assert list((mounted / "tests" / "smarttest_generated").glob("test_smarttest_ai_*.py"))
        return subprocess.CompletedProcess(command, 0, "container-id", "")

    staging_root = tmp_path / "short-docker-temp"
    monkeypatch.setenv("SMARTTEST_DOCKER_STAGING_DIR", str(staging_root))
    monkeypatch.setattr("sandbox.generic_runner.subprocess.run", fake_run)
    monkeypatch.setattr("tools.project_intelligence.resolve_runner_environment", lambda *_args: {
        "values": {"DATABASE_URL": "sqlite+aiosqlite:///:memory:", "SECRET_KEY": "synthetic-test-value"},
        "status": "ready", "blockers": [],
    })
    run_dir = tmp_path / "run"
    result = run_in_docker(
        project, run_dir,
        "import pytest\n@pytest.mark.smarttest_unit\ndef test_generated(): assert True\n"
        "@pytest.mark.smarttest_unit\ndef test_new_candidate(): assert 1 + 1 == 2\n",
    )

    staged = run_dir / "runtime" / "app"
    candidate_files = list((staged / "tests" / "smarttest_generated").glob("test_smarttest_ai_*.py"))
    assert len(candidate_files) == 1
    assert (staged / "templates" / "reports" / "index.html").is_file()
    assert (staged / "experiments" / "analysis.py").is_file()
    assert (staged / "tests" / "smarttest_generated" / "test_applied.py").read_text(encoding="utf-8") == applied_test.read_text(encoding="utf-8")
    assert result["preexisting_generated_test_files"] == ["tests/smarttest_generated/test_applied.py"]
    assert "previously_applied_test_files" not in result
    assert result["existing_project_test_files"] == ["tests/test_app.py"]
    assert result["project_test_files_detected"] == 2
    assert result["duplicate_generated_tests_skipped"] == ["test_generated"]
    assert not (staged / ".env").exists()
    docker_run = next(call for call in calls if len(call) > 2 and call[1:3] == ["run", "-d"])
    assert docker_run[docker_run.index("--name") + 1].startswith("smarttest-")
    for flag in ("--network", "none", "--read-only", "--cap-drop", "ALL", "--cap-add", "SETUID", "SETGID", "--security-opt", "no-new-privileges", "--memory", "--cpus", "--pids-limit", "--user"):
        assert flag in docker_run
    assert "PYTHONPATH=/opt/project-dependencies:/app/src:/app" in docker_run
    assert "/app" in " ".join(docker_run)
    assert "/tmp/test-results/pytest-config/pytest.ini" in " ".join(docker_run)
    assert "--rootdir=/app" in docker_run[-1]
    container_name = docker_run[docker_run.index("--name") + 1]
    assert any(call[:2] == ["docker", "exec"] and "chmod" in call for call in calls)
    config_index = next(index for index, call in enumerate(calls) if call[:3] == ["docker", "exec", "-i"])
    start_index = next(index for index, call in enumerate(calls) if call[:2] == ["docker", "exec"] and "touch" in call)
    export_index = next(index for index, call in enumerate(calls) if call[:2] == ["docker", "exec"] and call[-1].endswith("pytest.xml"))
    remove_index = next(index for index, call in enumerate(calls) if call[:3] == ["docker", "rm", "-f"])
    assert calls.index(docker_run) < config_index < start_index < export_index < remove_index
    assert calls[config_index][4:6] == ["sh", "-c"]
    assert "/app/smarttest_generated/test_generated.py" not in docker_run
    assert result["exit_code"] == 0
    assert result["runner_environment_names"] == ["DATABASE_URL", "SECRET_KEY"]
    assert result["runner_environment_values_persisted"] is False
    assert result["runner_environment_status"] == "ready"
    assert result["container_policy"]["network"] == "none"
    assert "--tmpfs" in docker_run
    assert "/tmp/test-results:rw,noexec,nosuid,size=256m,mode=1777" in docker_run
    assert not any("type=bind" in value and "test-results" in value for value in docker_run)
    assert docker_run[1:3] == ["run", "-d"] and "--rm" not in docker_run
    assert result["coverage"]["totals"]["percent_covered"] == 100
    assert "/app/instance:rw,noexec,nosuid,size=128m,mode=1777" in docker_run
    assert "/app/src/instance:rw,noexec,nosuid,size=128m,mode=1777" in docker_run
    bind = next(value for value in docker_run if value.startswith("type=bind,source="))
    mounted_app = bind.split("source=", 1)[1].split(",target=", 1)[0]
    assert str(staging_root) in mounted_app
    assert str(run_dir) not in mounted_app
    assert result["docker_staging"] == "short_temporary_copy"
    assert result["docker_staging_root"] == str(staging_root)
    assert not Path(mounted_app).exists(), "temporary Docker copy must be cleaned after container teardown"
    marker_option = docker_run[-1]
    assert "smarttest_unit" in marker_option and "smarttest_integration" in marker_option


@pytest.mark.parametrize("empty_file", [False, True])
def test_docker_runner_accepts_preexisting_empty_generated_directory_or_file(tmp_path, monkeypatch, empty_file):
    project = tmp_path / "project-with-empty-generated-dir"
    (project / "tests" / "smarttest_generated").mkdir(parents=True)
    if empty_file:
        (project / "tests" / "smarttest_generated" / "test_smarttest_ai_8d4e2a8000.py").write_text("", encoding="utf-8")
    (project / "tests" / "test_existing.py").write_text("def test_existing(): assert True\n", encoding="utf-8")

    def fake_run(command, **_kwargs):
        if command[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(command, 0, "image", "")
        if command[:3] == ["docker", "run", "-d"]:
            return subprocess.CompletedProcess(command, 0, "container-id", "")
        if command[:2] == ["docker", "exec"]:
            if command[3] == "touch":
                return subprocess.CompletedProcess(command, 0, "", "")
            if command[3] == "test":
                return subprocess.CompletedProcess(command, 0, "", "")
            if command[3] == "cat":
                return subprocess.CompletedProcess(command, 0, "0", "")
            if command[3] in {"mkdir", "chmod"}:
                return subprocess.CompletedProcess(command, 0, "", "")
            name = command[-1].rsplit("/", 1)[-1]
            files = {"pytest.xml": b"<testsuite tests='1'></testsuite>", "runner.log": b"1 passed"}
            return subprocess.CompletedProcess(command, 0 if name in files else 1, files.get(name, b""), b"")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("sandbox.generic_runner.subprocess.run", fake_run)
    result = run_in_docker(project, tmp_path / "run", "def test_new(): assert True\n")
    assert result["execution_status"] == "passed"
    assert result["project_test_files_detected"] == 1 + int(empty_file)
    assert result["preexisting_generated_test_files"] == []
    assert result["empty_generated_test_files"] == (
        ["tests/smarttest_generated/test_smarttest_ai_8d4e2a8000.py"] if empty_file else []
    )
    assert len(list((tmp_path / "run" / "runtime" / "app" / "tests" / "smarttest_generated").glob("*.py"))) == 1 + int(empty_file)


def test_docker_runner_reports_staging_access_failure_as_infrastructure_error(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    staging_root = tmp_path / "short-temp"
    monkeypatch.setenv("SMARTTEST_DOCKER_STAGING_DIR", str(staging_root))

    def fake_docker(command, **_kwargs):
        assert command[:3] == ["docker", "image", "inspect"]
        return subprocess.CompletedProcess(command, 0, "image", "")

    def denied_copy(*_args, **_kwargs):
        raise PermissionError("staging volume is not writable")

    monkeypatch.setattr("sandbox.generic_runner.subprocess.run", fake_docker)
    monkeypatch.setattr("sandbox.generic_runner.shutil.copytree", denied_copy)
    with pytest.raises(RuntimeError, match="isolated Docker staging copy"):
        run_in_docker(project, tmp_path / "run", "")
    assert list(staging_root.iterdir()) == []


def test_docker_runner_classifies_pytest_config_bind_mount_eio_as_runner_error(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / "tests").mkdir(parents=True)
    (project / "tests" / "test_existing.py").write_text("def test_existing(): assert True\n", encoding="utf-8")
    (project / "pytest.ini").write_text("[pytest]\npython_files = test_*.py\n", encoding="utf-8")
    eio = "Traceback (most recent call last):\n  File '_pytest/config/findpaths.py', line 425\nOSError: [Errno 5] Input/output error: '/app/pytest.ini'"

    def fake_run(command, **_kwargs):
        if command[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(command, 0, "image", "")
        if command[:3] == ["docker", "run", "-d"]:
            return subprocess.CompletedProcess(command, 0, "container-id", "")
        if command[:2] == ["docker", "exec"]:
            if command[2] == "-i":
                return subprocess.CompletedProcess(command, 0, b"", b"")
            if command[3] in {"mkdir", "touch", "chmod"}:
                return subprocess.CompletedProcess(command, 0, "", "")
            if command[3] == "test":
                return subprocess.CompletedProcess(command, 0, "", "")
            if command[3] == "cat":
                return subprocess.CompletedProcess(command, 0, "1", "")
            files = {"runner.log": eio}
            name = command[-1].rsplit("/", 1)[-1]
            data = files.get(name, b"")
            return subprocess.CompletedProcess(command, 0 if name in files else 1, data, b"")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("sandbox.generic_runner.subprocess.run", fake_run)
    result = run_in_docker(project, tmp_path / "run", "")
    assert result["execution_status"] == "runner_error"
    assert result["runner_failure_phase"] == "pytest_configuration_mount"
    assert result["runner_failure_category"] == "docker_bind_mount_io"
    assert result["collected"] == 0
    assert result["project_test_files_detected"] == 1


def test_docker_runner_distinguishes_a_project_without_tests_from_collection_failure(tmp_path, monkeypatch):
    project = tmp_path / "empty-project"
    project.mkdir()

    def fake_run(command, **_kwargs):
        if command[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(command, 0, "image", "")
        if command[:3] == ["docker", "run", "-d"]:
            return subprocess.CompletedProcess(command, 0, "container-id", "")
        if command[:2] == ["docker", "exec"]:
            if command[3] == "touch":
                return subprocess.CompletedProcess(command, 0, "", "")
            if command[3] == "test":
                return subprocess.CompletedProcess(command, 0, "", "")
            if command[3] == "cat":
                return subprocess.CompletedProcess(command, 0, "5", "")
            if command[-1].endswith("runner.log"):
                return subprocess.CompletedProcess(command, 0, "no tests ran in 0.01s", "")
            return subprocess.CompletedProcess(command, 1, b"", b"")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("sandbox.generic_runner.subprocess.run", fake_run)
    result = run_in_docker(project, tmp_path / "run", "")
    assert result["execution_status"] == "no_tests_collected"
    assert result["project_test_files_detected"] == 0
    assert result["collected"] == 0


def test_baseline_with_no_existing_tests_may_still_reach_agent_planning():
    state = {"baseline_results": {"execution_status": "no_tests_collected", "project_test_files_detected": 0}}
    assert generic_workflow._after(state) == "generator"
    blocked = {"baseline_results": {"execution_status": "no_tests_collected", "project_test_files_detected": 1}}
    assert generic_workflow._after(blocked) == "finalize"


def test_missing_pydantic_settings_are_classified_as_environment_configuration():
    from sandbox.generic_runner import _pydantic_settings_configuration_error

    message = "pydantic_core._pydantic_core.ValidationError: 2 validation errors for Settings\nDATABASE_URL Field required\nSECRET_KEY Field required"
    assert _pydantic_settings_configuration_error(message, 0)
    assert not _pydantic_settings_configuration_error(message, 1)


def test_project_test_detection_respects_custom_pytest_file_patterns(tmp_path):
    from sandbox.generic_runner import _project_test_file_count

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "checks.py").write_text("def check_contract(): pass\n", encoding="utf-8")
    assert _project_test_file_count(tmp_path, "[pytest]\npython_files = check_*.py\n") == 1


def test_container_result_export_reads_only_bounded_allow_list(tmp_path):
    from sandbox.generic_runner import _export_container_results

    commands = []
    def fake_run(command, **_kwargs):
        commands.append(command)
        name = command[-1].rsplit("/", 1)[-1]
        if name == "coverage.json":
            return subprocess.CompletedProcess(command, 0, b"{}", b"")
        if name == "runner.log":
            return subprocess.CompletedProcess(command, 0, b"ok", b"")
        return subprocess.CompletedProcess(command, 1, b"", b"")

    destination = tmp_path / "results"
    _export_container_results("container-id", destination, fake_run)
    assert (destination / "coverage.json").read_bytes() == b"{}"
    assert (destination / "runner.log").read_bytes() == b"ok"
    assert sorted(command[-1].rsplit("/", 1)[-1] for command in commands) == [".coverage", "coverage.json", "pytest.xml", "runner.log"]
    assert all("docker" == command[0] and command[1:3] == ["exec", "container-id"] for command in commands)


def test_generic_mutation_testing_uses_isolated_source_copies_and_reports_survivors(tmp_path, monkeypatch):
    from pathlib import Path
    from experiments.generic_mutation import run_mutation_testing

    project = tmp_path / "source"
    (project / "src").mkdir(parents=True)
    original = project / "src" / "calculator.py"
    original.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (project / "tests").mkdir()
    (project / "tests" / "conftest.py").write_text("import pytest\n", encoding="utf-8")
    executions = []

    def fake_docker(mutant_project, run_dir, tests_source, **kwargs):
        executions.append((Path(mutant_project), (Path(mutant_project) / "tests" / "conftest.py").is_file(), kwargs.get("environment")))
        mutated = (Path(mutant_project) / "src" / "calculator.py").read_text(encoding="utf-8")
        killed = "a - b" in mutated or "a + 1" in mutated
        return {"exit_code": 1 if killed else 0, "timed_out": False, "collected": 1,
                "execution_status": "completed_with_failures" if killed else "passed",
                "generated_failed_tests": ["test_add"] if killed else [], "failure_details": "assertion" if killed else ""}

    monkeypatch.setattr("sandbox.generic_runner.run_in_docker", fake_docker)
    # generic_mutation imports the function directly, so patch its local binding.
    monkeypatch.setattr("experiments.generic_mutation.run_in_docker", fake_docker)
    result = run_mutation_testing(project, "def test_add(): assert True", tmp_path / "run", image="test", max_mutants=5,
                                 environment={"DATABASE_URL": "sqlite:///:memory:"})
    assert result["status"] == "completed"
    assert result["mutants_generated"] >= 1
    assert result["mutation_score"] is not None
    assert original.read_text(encoding="utf-8") == "def add(a, b):\n    return a + b\n"
    assert all(path != project for path, _has_fixture_file, _environment in executions)
    assert all(has_fixture_file for _path, has_fixture_file, _environment in executions)
    assert all(environment == {"DATABASE_URL": "sqlite:///:memory:"} for _path, _has_fixture_file, environment in executions)
    assert (tmp_path / "run" / "mutation_report.md").is_file()


def test_generic_mutation_marks_fixture_or_collection_failures_invalid(tmp_path, monkeypatch):
    from experiments.generic_mutation import run_mutation_testing

    project = tmp_path / "source"
    project.mkdir()
    (project / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (project / "tests").mkdir()
    (project / "tests" / "conftest.py").write_text("import pytest\n", encoding="utf-8")
    def fake_docker(*_args, **_kwargs):
        return {"exit_code": 1, "timed_out": False, "collected": 0,
                "execution_status": "collection_error", "collection_errors": 1,
                "generated_failed_tests": ["fixture 'calculator' not found"]}
    monkeypatch.setattr("experiments.generic_mutation.run_in_docker", fake_docker)
    result = run_mutation_testing(project, "def test_add(): assert True", tmp_path / "run", image="test", max_mutants=1)
    assert result["mutants"][0]["status"] == "invalid"
    assert result["mutants_executed"] == 0
    assert result["mutation_score"] is None


def test_junit_parser_reports_all_integrated_and_generated_failures(tmp_path):
    report = tmp_path / "pytest.xml"
    report.write_text(
        '<testsuite><testcase classname="tests.test_auth" name="test_login">'
        '<failure message="TypeError">broken API</failure></testcase>'
        '<testcase classname="smarttest_generated.test_generated" name="test_new">'
        '<error message="OSError">read-only runtime directory</error></testcase></testsuite>',
        encoding="utf-8",
    )
    failures = _pytest_test_failures(report)
    assert [failure["name"] for failure in failures] == ["test_login", "test_new"]
    assert [failure["outcome"] for failure in failures] == ["failure", "error"]
    assert "read-only" in failures[1]["detail"]
    report.write_text(
        '<testsuite><testcase classname="tests.test_auth" name="test_ok" />'
        '<testcase classname="tests.smarttest_generated.test_generated" name="test_new">'
        '<failure message="AssertionError">bad</failure></testcase>'
        '<testcase classname="tests.smarttest_generated.test_generated" name="test_fixture_error">'
        '<error message="OSError">read only</error></testcase></testsuite>',
        encoding="utf-8",
    )
    from sandbox.generic_runner import _pytest_metrics
    metrics = _pytest_metrics(report)
    assert metrics["passed"] == 1
    assert metrics["generated_passed"] == 0
    assert metrics["generated_failed"] == 2
    assert metrics["generated_failed_tests"] == ["test_fixture_error", "test_new"]


def test_junit_metrics_use_candidate_file_identity_not_project_folder_name(tmp_path):
    report = tmp_path / "pytest.xml"
    report.write_text(
        '<testsuite>'
        '<testcase classname="smarttest_generated.test_generated" name="test_old_project_case" />'
        '<testcase classname="tests.smarttest_generated.test_smarttest_ai_ab12" name="test_candidate" />'
        '</testsuite>', encoding="utf-8",
    )
    from sandbox.generic_runner import _pytest_metrics
    metrics = _pytest_metrics(report, generated_file_name="test_smarttest_ai_ab12.py")
    assert metrics["passed"] == 2
    assert metrics["generated_passed"] == 1
    assert metrics["generated_passed_tests"] == ["test_candidate"]


def test_junit_collection_error_uses_candidate_test_module_identity_without_classname_or_file(tmp_path):
    report = tmp_path / "pytest.xml"
    report.write_text(
        """<testsuite errors="1"><testcase name="tests.smarttest_generated.test_smarttest_ai_2514ac49aa">
        <error message="collection failure">ImportError while importing test module '/app/tests/smarttest_generated/test_smarttest_ai_2514ac49aa.py'.
        tests/smarttest_generated/test_smarttest_ai_2514ac49aa.py:2: in &lt;module&gt;
            import jwt
        E ModuleNotFoundError: No module named 'jwt'</error></testcase></testsuite>""", encoding="utf-8")
    failures = _pytest_test_failures(report, generated_file_name="test_smarttest_ai_2514ac49aa.py")
    assert failures[0]["generated"] is True
    assert failures[0]["phase"] == "collection"
    assert failures[0]["name"] == "tests.smarttest_generated.test_smarttest_ai_2514ac49aa"
    cases = _pytest_test_cases(report, generated_file_name="test_smarttest_ai_2514ac49aa.py", generated_test_types={"test_smarttest_ai_2514ac49aa": "integration"})
    assert cases[0]["status"] == "collection_error"
    assert cases[0]["generated"] is True
    assert cases[0]["test_type"] == "integration"
    from sandbox.generic_runner import _pytest_metrics
    metrics = _pytest_metrics(report, generated_file_name="test_smarttest_ai_2514ac49aa.py")
    assert metrics["collected"] == 0
    assert metrics["generated_collection_errors"] == 1
    assert metrics["generated_failed"] == 0
    assert metrics["errors"] == 1


def test_docker_runner_timeout_is_reported_and_container_is_cleaned(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("def run(): return 1\n", encoding="utf-8")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        if command[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(command, 0, "image", "")
        if command[:3] == ["docker", "rm", "-f"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[:3] == ["docker", "run", "-d"]:
            return subprocess.CompletedProcess(command, 0, "container-id", "")
        if command[:2] == ["docker", "exec"]:
            if command[3] == "touch":
                return subprocess.CompletedProcess(command, 0, "", "")
            return subprocess.CompletedProcess(command, 1, "", "")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("sandbox.generic_runner.subprocess.run", fake_run)
    result = run_in_docker(project, tmp_path / "run", "", timeout_seconds=1)

    assert result["exit_code"] == 124
    assert result["timed_out"] is True
    run_command = next(command for command, _ in calls if command[:3] == ["docker", "run", "-d"])
    container_name = run_command[run_command.index("--name") + 1]
    assert ["docker", "rm", "-f", container_name] in [command for command, _ in calls]
