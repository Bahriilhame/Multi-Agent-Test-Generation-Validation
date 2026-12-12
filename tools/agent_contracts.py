"""Validated contracts exchanged by the generic SmartTest-AI agents."""

from __future__ import annotations

import ast
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

if hasattr(BaseModel, "model_validate"):
    from pydantic import ConfigDict

    class _AllowExtra(BaseModel):
        model_config = ConfigDict(extra="allow")
else:  # Pydantic v1 compatibility
    class _AllowExtra(BaseModel):
        class Config:
            extra = "allow"


class TestScenario(_AllowExtra):
    scenario_id: str = ""
    description: str
    target: str = ""
    inputs: str = ""
    expected_behavior: str
    priority: Literal["critical", "high", "medium", "low"] = "medium"
    evidence: str = ""
    category: Literal["normal", "boundary", "invalid", "exception", "branch", "regression", "other"] = "other"
    test_type: Literal["unit", "integration"] = "unit"
    component: str = ""
    dependencies: list[str] = Field(default_factory=list)
    mocking_strategy: str = ""
    coverage_evidence: dict[str, Any] = Field(default_factory=dict)
    oracle_confidence: Literal["source_evaluated", "uncertain"] = "uncertain"


def extract_test_types(source: str) -> dict[str, str]:
    """Read explicit pytest unit/integration markers from test functions."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    result: dict[str, str] = {}
    tests: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            tests.append((node.name, node))
        elif isinstance(node, ast.ClassDef):
            tests.extend((f"{node.name}::{child.name}", child) for child in node.body
                         if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"))
    for identity, node in tests:
        kinds = set()
        for decorator in node.decorator_list:
            name = decorator.func.attr if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) else (
                decorator.attr if isinstance(decorator, ast.Attribute) else ""
            )
            if name in {"unit", "smarttest_unit"}:
                kinds.add("unit")
            elif name in {"integration", "smarttest_integration"}:
                kinds.add("integration")
        if len(kinds) == 1:
            result[identity] = kinds.pop()
    return result


def validate_generated_test_types(source: str) -> dict[str, str]:
    """Require one explicit unit/integration marker on every generated test."""
    tree = ast.parse(source)
    test_names = [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")]
    for class_node in (node for node in tree.body if isinstance(node, ast.ClassDef)):
        test_names.extend(f"{class_node.name}::{node.name}" for node in class_node.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"))
    types = extract_test_types(source)
    missing = sorted(set(test_names) - set(types))
    if missing:
        raise ValueError("Every generated test needs exactly one @pytest.mark.smarttest_unit or @pytest.mark.smarttest_integration marker; unclassified: " + ", ".join(missing))
    test_nodes = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")]
    for class_node in (node for node in tree.body if isinstance(node, ast.ClassDef)):
        test_nodes.extend(child for child in class_node.body if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"))
    for node in test_nodes:
        markers = []
        for decorator in node.decorator_list:
            marker = decorator.func.attr if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) else (decorator.attr if isinstance(decorator, ast.Attribute) else "")
            if marker in {"unit", "smarttest_unit", "integration", "smarttest_integration"}:
                markers.append(marker)
        if len(markers) != 1 or markers[0] not in {"smarttest_unit", "smarttest_integration"}:
            raise ValueError(f"Test {node.name} must have exactly one explicit SmartTest-AI unit/integration marker.")
    return types


class ProjectAnalysis(BaseModel):
    project_summary: str = ""
    modules_analysis: list[dict[str, Any]] = Field(default_factory=list)
    functions_analysis: list[dict[str, Any]] = Field(default_factory=list)
    existing_test_analysis: str = ""
    uncovered_lines: list[dict[str, Any]] = Field(default_factory=list)
    uncovered_branches: list[dict[str, Any]] = Field(default_factory=list)
    edge_cases: list[str] = Field(default_factory=list)
    exception_scenarios: list[str] = Field(default_factory=list)
    testing_priorities: list[str] = Field(default_factory=list)
    test_plan: list[TestScenario] = Field(default_factory=list)
    recommended_test_cases: list[TestScenario] = Field(default_factory=list)
    dependencies_and_constraints: list[str] = Field(default_factory=list)
    validation_warnings: list[str] = Field(default_factory=list)


class AgentTrace(BaseModel):
    agent: Literal["analyst", "generator", "validation", "critic"]
    role: str
    iteration: int = 0
    repair_attempt: int = 0
    status: Literal["completed", "partial", "failed"] = "completed"
    inputs: dict[str, Any] = Field(default_factory=dict)
    tools_used: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    output_summary: dict[str, Any] = Field(default_factory=dict)
    messages: list[dict[str, Any]] = Field(default_factory=list)


class GeneratedSuite(BaseModel):
    code: str
    test_file: str
    test_count: int = Field(ge=0)
    generation_mode: str
    iteration: int = Field(ge=0)


class ProblemTask(BaseModel):
    """Auditable handoff contract for one unresolved workflow problem."""
    id: str
    category: str
    priority: str = "high"
    owner: str
    file: str = ""
    test: str = ""
    diagnosis: str
    context: str = ""
    tools: list[str] = Field(default_factory=list)
    expected_action: str
    action_result: str = ""
    status: Literal["OPEN", "ASSIGNED", "IN_PROGRESS", "FIXED", "VERIFIED", "BLOCKED", "UNRESOLVED"] = "OPEN"
    attempts: int = Field(default=1, ge=1)
    first_iteration: int = Field(default=0, ge=0)
    last_iteration: int = Field(default=0, ge=0)
    verification: str = "not yet verified"
    source: str = "workflow"


class ExecutionResult(_AllowExtra):
    execution_status: str
    exit_code: int
    timed_out: bool = False
    collected_tests: int = Field(default=0, ge=0)
    passed_tests: int = Field(default=0, ge=0)
    failed_tests: int = Field(default=0, ge=0)
    skipped_tests: int = Field(default=0, ge=0)
    collection_errors: list[dict[str, Any]] = Field(default_factory=list)
    environment_errors: list[str] = Field(default_factory=list)
    detailed_failure_reports: list[dict[str, Any]] = Field(default_factory=list)
    repair_recommendations: list[str] = Field(default_factory=list)
    coverage: dict[str, Any] | None = None

class CriticAssessment(_AllowExtra):
    score: float | None = None
    heuristic_score: float | None = None
    semantic_score: float | None = None
    accepted: bool = False
    test_functions: int = Field(default=0, ge=0)
    assertions: int = Field(default=0, ge=0)
    generated_tests_passed: int = Field(default=0, ge=0)
    generated_tests_failed: int = Field(default=0, ge=0)
    feedback: list[str] = Field(default_factory=list)
    issues: list[dict[str, Any]] = Field(default_factory=list)

def validate_project_analysis(value: Any) -> dict[str, Any]:
    """Validate and normalize the analyst's structured result."""
    warnings: list[str] = []
    if isinstance(value, dict):
        value = dict(value)
        for field_name in ("test_plan", "recommended_test_cases"):
            scenarios = value.get(field_name, [])
            if not isinstance(scenarios, list):
                warnings.append(f"{field_name} was not an array and was replaced with an empty array.")
                value[field_name] = []
                continue
            normalized = []
            for index, scenario in enumerate(scenarios):
                if not isinstance(scenario, dict) or not scenario.get("description") or not scenario.get("expected_behavior"):
                    warnings.append(f"Dropped malformed {field_name}[{index}]: description and expected_behavior are required.")
                    continue
                test_type = scenario.get("test_type")
                if test_type is None:
                    scenario["test_type"] = "unit"
                    warnings.append(f"{field_name}[{index}] had no test_type; defaulted to unit for backward compatibility.")
                elif test_type not in {"unit", "integration"}:
                    warnings.append(f"Dropped {field_name}[{index}] with unsupported test_type {test_type!r}.")
                    continue
                if scenario.get("priority", "medium") not in {"critical", "high", "medium", "low"}:
                    scenario["priority"] = "medium"
                    warnings.append(f"{field_name}[{index}] priority was normalized to medium.")
                if scenario.get("category", "other") not in {"normal", "boundary", "invalid", "exception", "branch", "regression", "other"}:
                    scenario["category"] = "other"
                    warnings.append(f"{field_name}[{index}] category was normalized to other.")
                normalized.append(scenario)
            value[field_name] = normalized
        prior_warnings = value.get("validation_warnings", [])
        value["validation_warnings"] = [*prior_warnings, *warnings]
    if isinstance(value, ProjectAnalysis):
        model = value
    elif hasattr(ProjectAnalysis, "model_validate"):
        model = ProjectAnalysis.model_validate(value)
    else:  # Pydantic v1 compatibility
        model = ProjectAnalysis.parse_obj(value)
    if hasattr(model, "model_dump"):
        return model.model_dump(mode="json")
    return model.dict()


def _validated_dict(model_type: type[BaseModel], value: Any) -> dict[str, Any]:
    model = model_type.model_validate(value) if hasattr(model_type, "model_validate") else model_type.parse_obj(value)
    return model.model_dump(mode="json") if hasattr(model, "model_dump") else model.dict()


def validate_execution_result(value: Any) -> dict[str, Any]:
    return _validated_dict(ExecutionResult, value)


def validate_critic_assessment(value: Any) -> dict[str, Any]:
    return _validated_dict(CriticAssessment, value)


def validate_generated_suite(value: Any) -> dict[str, Any]:
    return _validated_dict(GeneratedSuite, value)


__all__ = ["AgentTrace", "CriticAssessment", "ExecutionResult", "GeneratedSuite", "ProblemTask", "ProjectAnalysis", "TestScenario", "ValidationError", "extract_test_types", "validate_generated_test_types", "validate_critic_assessment", "validate_execution_result", "validate_generated_suite", "validate_project_analysis"]
