import pytest

from adapters import detect_project
from tools.project_intelligence import build_project_intelligence, compact_project_intelligence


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
