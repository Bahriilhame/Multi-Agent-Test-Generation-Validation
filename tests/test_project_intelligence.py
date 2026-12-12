import json
import pytest

from adapters import detect_project
from adapters.python import PythonAdapter
from tools.project_intelligence import build_project_intelligence, compact_project_intelligence, resolve_runner_environment, resolve_test_environment


def test_project_model_separates_accessible_and_module_local_fixtures_and_proves_branch_samples(tmp_path):
    (tmp_path / "tests").mkdir()
    source = tmp_path / "service.py"
    source.write_text("def parse(value):\n    if value < 0:\n        raise ValueError('negative')\n    return value + 1\n", encoding="utf-8")
    (tmp_path / "conftest.py").write_text("import pytest\n@pytest.fixture\ndef shared_client(): return object()\n", encoding="utf-8")
    test_path = tmp_path / "tests" / "test_service.py"
    test_path.write_text("import pytest\n@pytest.fixture\ndef private_db(): return object()\ndef test_existing(shared_client, private_db): pass\n", encoding="utf-8")
    info = detect_project(tmp_path).to_dict()

    model = build_project_intelligence(tmp_path, info, [test_path], [{"file": "service.py", "missing_lines": [3]}])
    fixtures = model["fixtures"]
    assert [item["name"] for item in fixtures["accessible_to_generated_suite"]] == ["shared_client"]
    assert [item["name"] for item in fixtures["module_local_not_reusable"]] == ["private_db"]
    branch = model["branches"][0]
    assert branch["target"] == "service.py::parse"
    assert branch["condition_samples"] == {"true": {"value": -1}, "false": {"value": 0}}
    assert branch["then_outcome"]["kind"] == "raise"
    assert branch["else_outcome"]["value_for_sample"] == 1
    from agents.generic_pipeline import _fallback_analysis_plan
    plan = _fallback_analysis_plan({
        "project_path": str(tmp_path), "project_name": "service", "project_info": info,
        "project_intelligence": model, "uncovered_details": [{"file": "service.py", "missing_lines": [3]}],
        "baseline_results": {"collected": 1}, "coverage_available": True,
    })
    assert "Avec {}" not in plan["test_plan"][0]["expected_behavior"]
    assert model["tests"][0]["fixtures"] == ["shared_client", "private_db"]
    assert len(compact_project_intelligence(model, max_chars=7000)) <= 7000


def test_fixture_inventory_classifies_database_and_http_client_resources(tmp_path):
    (tmp_path / "tests").mkdir()
    fixture_file = tmp_path / "tests" / "conftest.py"
    fixture_file.write_text(
        "import pytest\nfrom sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker\n"
        "from httpx import AsyncClient, ASGITransport\n"
        "@pytest.fixture\nasync def test_session() -> AsyncSession:\n"
        "    engine = create_async_engine('sqlite+aiosqlite://')\n"
        "    return async_sessionmaker(engine)()\n"
        "@pytest.fixture\nasync def client() -> AsyncClient:\n"
        "    return AsyncClient(transport=ASGITransport(app=app))\n",
        encoding="utf-8",
    )
    info = detect_project(tmp_path).to_dict()
    model = build_project_intelligence(tmp_path, info, [fixture_file], [])
    resources = {item["name"]: item["resource_kinds"] for item in model["fixtures"]["accessible_to_generated_suite"]}
    assert resources == {"test_session": ["database"], "client": ["http_client"]}


def test_project_discovery_reads_architecture_docs_configs_and_redacts_secrets(tmp_path):
    (tmp_path / "src" / "shop").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "unit" / "stubs").mkdir(parents=True)
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / "README.md").write_text(
        "# Shop\nArchitecture: application -> domain -> repository.\nRun tests with `pytest`.\n"
        "API_KEY=do-not-share\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "architecture.md").write_text("The OrderService calls the repository interface.\n", encoding="utf-8")
    (tmp_path / "src" / "shop" / "service.py").write_text(
        'import os\nfrom shop.repository import OrderRepository\nclass OrderService:\n'
        '    """Coordinates order validation and persistence."""\n'
        '    token = os.getenv("PAYMENT_TOKEN")\n', encoding="utf-8")
    (tmp_path / "src" / "shop" / "repository.py").write_text("class OrderRepository: pass\n", encoding="utf-8")
    (tmp_path / "tests" / "conftest.py").write_text(
        "import pytest_asyncio\npytest_plugins = ['pytest_asyncio']\n@pytest_asyncio.fixture\nasync def client(): return object()\n", encoding="utf-8")
    (tmp_path / "tests" / "test_service.py").write_text("def check_custom_contract(): pass\n", encoding="utf-8")
    (tmp_path / "tests" / "unit" / "stubs" / "fake_repository.py").write_text(
        "class FakeOrderRepository:\n    def save(self, order): self.saved = order\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="shop"\n[tool.pytest.ini_options]\nasyncio_mode="auto"\npython_functions=["test_*", "check_*"]\n', encoding="utf-8")
    (tmp_path / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text("DATABASE_URL=postgres://example\nAPI_KEY=top-secret-value\n", encoding="utf-8")
    (tmp_path / ".github" / "workflows" / "tests.yml").write_text("- run: pytest -q\n", encoding="utf-8")

    info = detect_project(tmp_path).to_dict()
    model = build_project_intelligence(tmp_path, info, [tmp_path / "tests" / "conftest.py", tmp_path / "tests" / "test_service.py"])
    context = model["project_context"]
    assert "README.md" in info["documentation_files"]
    assert any(item["path"] == "Dockerfile" for item in context["configuration"])
    assert any(item["path"] == ".github/workflows/tests.yml" for item in context["configuration"])
    assert "API_KEY" in context["environment_variable_names"]
    assert "PAYMENT_TOKEN" in context["environment_variable_names"]
    assert "top-secret-value" not in json.dumps(context)
    assert "do-not-share" not in json.dumps(context)
    assert all(item["executed"] is False for item in context["documented_commands"])
    assert any(item["command"].startswith("pytest") for item in context["documented_commands"])
    assert model["test_environment"]["declared_pytest_plugins"] == ["pytest_asyncio"]
    assert any(item["name"] == "check_custom_contract" for item in model["tests"])
    assert model["test_support_modules"][0]["declarations"] == ["FakeOrderRepository"]
    assert "self.saved = order" in json.dumps(compact_project_intelligence(model))
    fixture = model["fixtures"]["accessible_to_generated_suite"][0]
    assert fixture["async"] is True
    assert len(compact_project_intelligence(model, max_chars=7000)) <= 7000
    compact = json.loads(compact_project_intelligence(model))
    assert compact["project_context"]["documentation"]
    assert compact["test_environment"]["declared_pytest_plugins"] == ["pytest_asyncio"]
    assert "shop" in model["architecture"]["internal_import_edges"][0]["to"]
    assert "OrderRepository" in json.dumps(compact["architecture"])
    assert "do-not-share" not in json.dumps(compact)
    assert model["dependencies"]["test_import_roots"] == ["pytest_asyncio"]
    assert model["dependencies"]["test_declarations"] == []


def test_pydantic_settings_and_test_fixtures_become_safe_runner_environment(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "app" / "config.py").write_text(
        "from pydantic_settings import BaseSettings\n"
        "class Settings(BaseSettings):\n"
        "    DATABASE_URL: str\n    SECRET_KEY: str\n    PORT: int = 8080\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "conftest.py").write_text(
        "TEST_DATABASE_URL = 'sqlite+aiosqlite:///:memory:'\n"
        "import pytest\n@pytest.fixture\ndef db():\n    return create_async_engine(TEST_DATABASE_URL)\n",
        encoding="utf-8",
    )
    (tmp_path / ".env.example").write_text("DATABASE_URL=mysql://prod-like\nSECRET_KEY=example-secret\n", encoding="utf-8")
    info = detect_project(tmp_path).to_dict()
    model = build_project_intelligence(tmp_path, info, [])
    fields = model["environment_requirements"]["settings_fields"]
    assert {(item["environment_name"], item["required"], item["annotation"]) for item in fields} == {
        ("DATABASE_URL", True, "str"), ("SECRET_KEY", True, "str"), ("PORT", False, "int")
    }
    assert next(item for item in fields if item["field"] == "PORT")["default_value"] == 8080
    sources = model["environment_requirements"]["variable_sources"]
    assert any(item["environment_name"] == "DATABASE_URL" and item["source"] == "app/config.py" for item in sources)
    assert any(item["environment_name"] == "SECRET_KEY" and item["source"] == ".env.example" for item in sources)
    plan = resolve_test_environment(tmp_path, model, [])
    assert plan["status"] == "ready"
    assert plan["values"]["DATABASE_URL"] == "sqlite+aiosqlite:///:memory:"
    assert plan["decisions"][0]["source_files"] == ["tests/conftest.py"]
    assert plan["values"]["SECRET_KEY"].startswith("smarttest-test-only-")
    assert "prod-like" not in json.dumps(plan)
    assert "example-secret" not in json.dumps(plan)
    assert all(item["value_redacted"] and item["test_only"] for item in plan["decisions"])


def test_runner_environment_is_reconstructed_from_run_artifact_without_checkpoint_values(tmp_path):
    (tmp_path / "service.py").write_text(
        "from pydantic_settings import BaseSettings\n"
        "class Settings(BaseSettings):\n    DATABASE_URL: str\n    SECRET_KEY: str\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "conftest.py").write_text(
        "import pytest\n"
        "@pytest.fixture\n"
        "async def test_session():\n"
        "    TEST_DB_URL = 'sqlite+aiosqlite:///:memory:'\n"
        "    engine = create_async_engine(TEST_DB_URL)\n"
        "    return engine\n",
        encoding="utf-8",
    )
    run = tmp_path / "experiments" / "run-1"
    iteration = run / "iteration-0"
    iteration.mkdir(parents=True)
    preparation = {
        "analyst_interpretation": {"approved_mappings": {"DATABASE_URL": "TEST_DB_URL"}},
        "resolved_variable_names": ["DATABASE_URL", "SECRET_KEY"],
    }
    artifact = run / "environment_preparation.json"
    artifact.write_text(json.dumps(preparation), encoding="utf-8")

    resolved = resolve_runner_environment(tmp_path, iteration)

    assert resolved["status"] == "ready"
    assert resolved["values"] == {
        "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
        "SECRET_KEY": "smarttest-test-only-secret-key-not-for-production",
    }
    assert {item["environment_name"] for item in resolved["decisions"]} == {"DATABASE_URL", "SECRET_KEY"}
    assert "smarttest-test-only-secret-key-not-for-production" not in artifact.read_text(encoding="utf-8")


def test_runner_environment_does_not_guess_required_setting_without_test_evidence(tmp_path):
    (tmp_path / "service.py").write_text("def value(): return 1\n", encoding="utf-8")
    (tmp_path / "settings.py").write_text(
        "from pydantic_settings import BaseSettings\nclass Settings(BaseSettings):\n    DATABASE_URL: str\n",
        encoding="utf-8",
    )
    result = resolve_runner_environment(tmp_path)
    assert result["status"] == "blocked"
    assert result["values"] == {}
    assert result["blockers"][0]["environment_name"] == "DATABASE_URL"


def test_unknown_required_settings_are_blocked_without_reusing_compose_or_example_secrets(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "app" / "config.py").write_text(
        "from pydantic_settings import BaseSettings\nclass Settings(BaseSettings):\n    PAYMENT_API_KEY: str\n",
        encoding="utf-8",
    )
    (tmp_path / ".env.example").write_text("PAYMENT_API_KEY=example-key\n", encoding="utf-8")
    (tmp_path / "docker-compose.yml").write_text("services:\n  app:\n    environment:\n      PAYMENT_API_KEY: real-looking-value\n", encoding="utf-8")
    info = detect_project(tmp_path).to_dict()
    model = build_project_intelligence(tmp_path, info, [])
    plan = resolve_test_environment(tmp_path, model, [])
    assert plan["status"] == "blocked"
    assert plan["blockers"][0]["environment_name"] == "PAYMENT_API_KEY"
    assert "example-key" not in json.dumps(plan)
    assert "real-looking-value" not in json.dumps(plan)


def test_direct_os_environ_and_dynamic_pydantic_aliases_are_reported_as_unresolved(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "config.py").write_text(
        "import os\nfrom pydantic_settings import BaseSettings\nfrom pydantic import Field, AliasChoices\n"
        "TOKEN = os.environ['PAYMENT_TOKEN']\n"
        "class Settings(BaseSettings):\n    SERVICE_URL: str = Field(validation_alias=AliasChoices('SERVICE_URL', 'LEGACY_URL'))\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "conftest.py").write_text("from os import environ as env\nTOKEN = env['FIXTURE_REQUIRED_TOKEN']\n", encoding="utf-8")
    info = detect_project(tmp_path).to_dict()
    model = build_project_intelligence(tmp_path, info, [])
    plan = resolve_test_environment(tmp_path, model, [])
    assert plan["status"] == "blocked"
    assert {item["environment_name"] for item in plan["blockers"]} == {"PAYMENT_TOKEN", "SERVICE_URL", "FIXTURE_REQUIRED_TOKEN"}
    assert any(item.get("alias_expression") for item in model["environment_requirements"]["settings_fields"])


def test_python_adapter_obeys_project_pytest_filename_patterns_and_prunes_generated_trees(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / ".git" / "tests").mkdir(parents=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\npython_files = check_*.py\n", encoding="utf-8")
    expected = tmp_path / "tests" / "check_contract.py"
    expected.write_text("def check_contract(): pass\n", encoding="utf-8")
    (tmp_path / "tests" / "test_default.py").write_text("def test_default(): pass\n", encoding="utf-8")
    (tmp_path / ".git" / "tests" / "check_history.py").write_text("def check_old(): pass\n", encoding="utf-8")
    discovered = PythonAdapter().discover_tests(tmp_path)
    assert expected in discovered
    assert tmp_path / "tests" / "test_default.py" not in discovered
    assert not any(".git" in path.parts for path in discovered)


def test_python_adapter_obeys_project_pytest_filename_patterns_and_prunes_generated_trees(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / ".git" / "tests").mkdir(parents=True)
    (tmp_path / "pytest.ini").write_text("[pytest]\npython_files = check_*.py\n", encoding="utf-8")
    expected = tmp_path / "tests" / "check_contract.py"
    expected.write_text("def check_contract(): pass\n", encoding="utf-8")
    (tmp_path / "tests" / "test_default.py").write_text("def test_default(): pass\n", encoding="utf-8")
    (tmp_path / ".git" / "tests" / "check_history.py").write_text("def check_old(): pass\n", encoding="utf-8")
    discovered = PythonAdapter().discover_tests(tmp_path)
    assert expected in discovered
    assert tmp_path / "tests" / "test_default.py" not in discovered
    assert not any(".git" in path.parts for path in discovered)


def test_project_model_marks_invalid_python_as_unproven(tmp_path):
    (tmp_path / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    info = {"name": "broken", "source_files": ["broken.py"], "config_files": []}
    model = build_project_intelligence(tmp_path, info, [])
    assert model["architecture"]["modules"] == []
    assert model["parse_errors"][0]["file"] == "broken.py"
    assert model["uncertainties"]


def test_methods_keep_qualified_targets_for_same_named_operations(tmp_path):
    source = tmp_path / "service.py"
    source.write_text(
        "class Service:\n    def parse(self, value):\n        if value < 0:\n            return None\n        return value\n",
        encoding="utf-8",
    )
    model = build_project_intelligence(
        tmp_path,
        {"name": "service", "source_files": ["service.py"], "config_files": []},
        [],
    )
    module = model["architecture"]["modules"][0]
    method = next(item for item in module["declarations"] if item.get("name") == "parse")
    assert method["qualified_name"] == "Service.parse"
    assert model["branches"][0]["target"] == "service.py::Service.parse"
    assert model["branches"][0]["condition_samples"]["true"] == {"value": -1}


def test_nested_helper_branches_target_importable_outer_callable(tmp_path):
    source = tmp_path / "solution.py"
    source.write_text(
        "def intersection(left, right):\n"
        "    def is_prime(value):\n"
        "        if value < 2:\n            return False\n"
        "        for divisor in range(2, value):\n"
        "            if value % divisor == 0:\n                return False\n"
        "        return True\n"
        "    return is_prime(len(set(left) & set(right)))\n",
        encoding="utf-8",
    )
    model = build_project_intelligence(
        tmp_path, {"name": "solution", "source_files": ["solution.py"], "config_files": []}, [],
        [{"file": "solution.py", "missing_lines": [4]}],
    )
    nested = next(item for item in model["architecture"]["modules"][0]["declarations"]
                  if item.get("name") == "is_prime")
    nested_branch = next(item for item in model["branches"] if item.get("branch_callable") == "is_prime")
    assert nested["qualified_name"] == "intersection.is_prime"
    assert nested["callable_visibility"] == "nested_helper"
    assert nested["enclosing_public_callable"] == "intersection"
    assert nested_branch["target"] == "solution.py::intersection"
    assert nested_branch["nested_helper"] is True
    assert nested_branch["branch_callable"] == "is_prime"
    from agents.generic_pipeline import _fallback_analysis_plan
    plan = _fallback_analysis_plan({"project_path": str(tmp_path), "project_info": {"source_files": ["solution.py"]},
                                    "project_intelligence": model,
                                    "uncovered_details": [{"file": "solution.py", "missing_lines": [4]}]})
    scenario = plan["test_plan"][0]
    assert scenario["target"] == "solution.py::intersection"
    assert "internes" in scenario["inputs"]
    assert "assert the outer contract" in scenario["expected_behavior"]
    assert scenario["oracle_confidence"] == "uncertain"
    from agents.generic_pipeline import _require_actionable_analyst_plan
    _require_actionable_analyst_plan(plan, plan, model, source.read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="not present in the deterministic AST inventory"):
        _require_actionable_analyst_plan(
            {"test_plan": [{"target": "solution.py::is_prime", "evidence": "value < 2"}]},
            {"test_plan": []}, model, source.read_text(encoding="utf-8"),
        )


def test_name_to_name_comparison_fallback_uses_a_real_branch_sample(tmp_path):
    source = tmp_path / "service.py"
    source.write_text("def clamp(value, lower, upper):\n    if lower > upper:\n        raise ValueError()\n    return max(lower, min(value, upper))\n", encoding="utf-8")
    info = {"name": "service", "source_files": ["service.py"], "config_files": []}
    model = build_project_intelligence(tmp_path, info, [], [{"file": "service.py", "missing_lines": [3]}])
    branch = model["branches"][0]
    assert branch["condition_samples"]["true"] == {"lower": 1, "upper": 0}
    assert branch["sample_evidence"] == "operator_satisfying_candidate_untyped"
    from agents.generic_pipeline import _fallback_analysis_plan
    plan = _fallback_analysis_plan({
        "project_path": str(tmp_path), "project_name": "service", "project_info": info,
        "project_intelligence": model, "uncovered_details": [{"file": "service.py", "missing_lines": [3]}],
        "baseline_results": {"collected": 0}, "coverage_available": True,
    })
    assert plan["test_plan"][0]["inputs"] == '{"lower": 1, "upper": 0}'
    assert "Avec {}" not in plan["test_plan"][0]["expected_behavior"]


def test_regex_branch_gets_bounded_source_evaluated_samples_for_tool_first_planning(tmp_path):
    source = tmp_path / "solution.py"
    source.write_text(
        "import re\ndef valid(text):\n    pattern = '^[a-z]+_[a-z]+$'\n    if re.search(pattern, text):\n        return True\n    return False\n",
        encoding="utf-8",
    )
    info = {"name": "regex_project", "source_files": ["solution.py"], "config_files": []}
    model = build_project_intelligence(tmp_path, info, [], [{"file": "solution.py", "missing_lines": [6]}])
    branch = model["branches"][0]
    assert branch["condition_samples"]["true"] == {"text": "a_a"}
    assert branch["then_outcome"]["value_for_sample"] is True
    assert branch["sample_evidence"] == "stdlib_regex_static_candidate_evaluation"
    from agents.generic_pipeline import _fallback_analysis_plan
    plan = _fallback_analysis_plan({"project_path": str(tmp_path), "project_info": info,
                                    "project_intelligence": model,
                                    "uncovered_details": [{"file": "solution.py", "missing_lines": [6]}]})
    scenario = plan["test_plan"][0]
    assert scenario["oracle_confidence"] == "source_evaluated"
    assert scenario["inputs"] == '{"text": "a"}'


def test_generator_preflight_does_not_require_exact_analyst_sample_literals(tmp_path):
    from agents.generic_pipeline import _deterministic_plan_gaps

    source = tmp_path / "service.py"
    source.write_text("def clamp(value, lower, upper):\n    if lower > upper:\n        raise ValueError()\n    return value\n", encoding="utf-8")
    info = {"name": "service", "source_files": ["service.py"], "config_files": []}
    model = build_project_intelligence(tmp_path, info, [], [{"file": "service.py", "missing_lines": [3]}])
    plan = {"test_plan": [{"scenario_id": "branch-1", "target": "service.py::clamp", "category": "branch", "inputs": '{"lower": 1, "upper": 0}'}]}
    wrong = "def test_clamp():\n    assert clamp(1, 0, 2) == 1\n"
    right = "def test_clamp():\n    with pytest.raises(ValueError):\n        clamp(1, 1, 0)\n"
    # The AST gate checks that the scenario target is exercised. Different
    # literal/computed inputs are judged by pytest behavior and coverage.
    assert _deterministic_plan_gaps(wrong, plan, model) == []
    assert _deterministic_plan_gaps(right, plan, model) == []


def test_non_json_analyst_inputs_do_not_disable_missing_target_diagnostic():
    from agents.generic_pipeline import _deterministic_plan_gaps, _scenario_dispositions

    plan = {"test_plan": [
        {"scenario_id": "repo-not-found", "target": "repository.py::SqlRepository.find_by_id",
         "category": "branch", "test_type": "unit", "inputs": "Aucune entrée sûre déduite.",
         "expected_behavior": "Retourner le résultat observé.", "oracle_confidence": "source_evaluated"},
        {"scenario_id": "uncertain-contract", "target": "repository.py::SqlRepository.find_all",
         "category": "branch", "test_type": "unit", "inputs": "Aucune entrée sûre déduite.",
         "expected_behavior": "L'oracle fonctionnel n'est pas prouvé statiquement.", "oracle_confidence": "uncertain"},
    ]}
    intelligence = {"architecture": {"modules": [{"file": "repository.py", "declarations": [
        {"name": "find_by_id", "qualified_name": "SqlRepository.find_by_id"},
        {"name": "find_all", "qualified_name": "SqlRepository.find_all"},
    ]}]}}
    code = "class SqlRepository:\n    async def find_by_id(self, key): return None\n\ndef test_repo():\n    pass\n"
    gaps = _deterministic_plan_gaps(code, plan, intelligence)
    assert len(gaps) == 1 and "repo-not-found" in gaps[0]
    dispositions = _scenario_dispositions(code, plan)
    assert dispositions[0]["status"] == "not_addressed"
    assert dispositions[1]["status"] == "deferred_uncertain_oracle"


def test_scenario_dispositions_distinguish_same_method_on_different_repository_classes():
    from agents.generic_pipeline import _scenario_dispositions

    plan = {"test_plan": [
        {"scenario_id": "customer-find", "target": "repository.py::SqlAlchemyCustomerRepository.find_by_id", "test_type": "integration", "oracle_confidence": "source_evaluated"},
        {"scenario_id": "order-find", "target": "repository.py::SqlAlchemyOrderRepository.find_by_id", "test_type": "integration", "oracle_confidence": "source_evaluated"},
    ]}
    code = (
        "def test_customer_find():\n    customer_repo = SqlAlchemyCustomerRepository(session)\n"
        "    assert await customer_repo.find_by_id(1) is None\n"
        "def test_order_find():\n    order_repo = SqlAlchemyOrderRepository(session)\n"
        "    assert await order_repo.find_by_id(1) is None\n"
    )
    dispositions = _scenario_dispositions(code, plan)
    assert dispositions[0]["candidate_tests"] == "test_customer_find"
    assert dispositions[1]["candidate_tests"] == "test_order_find"


def test_project_intelligence_extracts_required_sqlalchemy_model_fields_for_generator_context(tmp_path):
    from agents.generic_pipeline import _generator_priority_evidence

    (tmp_path / "models.py").write_text(
        "from datetime import datetime\nfrom sqlalchemy import DateTime, String\nfrom sqlalchemy.orm import Mapped, mapped_column\n"
        "class CustomerModel:\n    name: Mapped[str] = mapped_column(String, nullable=False)\n"
        "    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)\n"
        "    nickname: Mapped[str | None] = mapped_column(String, nullable=True)\n",
        encoding="utf-8",
    )
    model = build_project_intelligence(tmp_path, {"name": "demo", "source_files": ["models.py"], "config_files": []}, [])
    customer = next(item for item in model["data_models"] if item["class"] == "CustomerModel")
    required = {field["name"] for field in customer["fields"] if field["required_for_persistence"]}
    assert required == {"name", "created_at"}
    evidence = _generator_priority_evidence({"project_path": str(tmp_path), "project_intelligence": model})
    assert "created_at" in evidence and "required_fields" in evidence


def test_generator_deterministic_repair_preserves_tests_and_adds_only_proven_raise_branch(tmp_path):
    from agents.generic_pipeline import _deterministic_plan_gaps, _synthesize_simple_exception_branch_test

    source = tmp_path / "service.py"
    source.write_text("def clamp(value, lower, upper):\n    if lower > upper:\n        raise ValueError()\n    return max(lower, min(value, upper))\n", encoding="utf-8")
    info = {"name": "service", "source_files": ["service.py"], "config_files": []}
    model = build_project_intelligence(tmp_path, info, [], [{"file": "service.py", "missing_lines": [3]}])
    plan = {"test_plan": [{"scenario_id": "branch-1", "target": "service.py::clamp", "category": "branch", "inputs": '{"lower": 1, "upper": 0}'}]}
    candidate = "import pytest\nfrom service import clamp\n\ndef test_clamp_other_case():\n    assert clamp(1, 0, 2) == 1\n"
    repaired = _synthesize_simple_exception_branch_test(candidate, {
        "project_path": str(tmp_path), "analysis_plan": plan, "project_intelligence": model,
        "require_test_type_markers": True,
    })
    assert repaired is not None
    assert "test_clamp_other_case" in repaired
    assert "pytest.raises(ValueError)" in repaired
    assert "@pytest.mark.smarttest_unit\ndef test_smarttest_clamp_branch_1" in repaired
    assert "clamp(value=0, lower=1, upper=0)" in repaired
    assert _deterministic_plan_gaps(repaired, plan, model) == []
