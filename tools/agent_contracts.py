"""Validated contracts exchanged by the generic SmartTest-AI agents."""

from __future__ import annotations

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


class TestScenario(BaseModel):
    scenario_id: str = ""
    description: str
    target: str = ""
    inputs: str = ""
    expected_behavior: str
    priority: Literal["critical", "high", "medium", "low"] = "medium"
    evidence: str = ""
    category: Literal["normal", "boundary", "invalid", "exception", "branch", "regression", "other"] = "other"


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
    score: float
    heuristic_score: float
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


__all__ = ["AgentTrace", "CriticAssessment", "ExecutionResult", "GeneratedSuite", "ProblemTask", "ProjectAnalysis", "TestScenario", "ValidationError", "validate_critic_assessment", "validate_execution_result", "validate_generated_suite", "validate_project_analysis"]
