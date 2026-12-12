from typing import Any, TypedDict


class TestingState(TypedDict, total=False):

    # Informations sur le projet
    project_path: str
    project_name: str
    benchmark: str
    mode: str
    run_id: str
    run_dir: str

    # Résultats de l'analyse de couverture
    coverage_before: float
    uncovered_functions: list[str]
    uncovered_lines: list[int]
    uncovered_details: list[dict[str, Any]]
    coverage_report_path: str
    branch_coverage_before: float
    branch_coverage_after: float
    test_exit_code: int

    # Génération des tests
    generated_tests: str
    generated_test_file: str
    generated_test_count: int

    # Résultats de validation
    test_results: dict[str, Any]
    coverage_after: float
    coverage_after_report_path: str

    # Critique des tests
    relevance_score: float
    relevance_feedback: str
    critic_result: dict[str, Any]

    # Gestion du workflow
    validation_status: str
    iteration: int
    max_iterations: int

    # Rapport final
    final_report: dict[str, Any]

    # Generic workflow fields (kept optional for legacy checkout state)
    project_info: dict[str, Any]
    adapter: str
    source_context: str
    existing_test_files: list[str]
    existing_test_names: list[str]
    existing_fixture_names: list[str]
    existing_tests_context: str
    baseline_results: dict[str, Any]
    execution_result: dict[str, Any]
    critic_feedback: str
    critic_repair_targets: list[str]
    critic_uncertain: bool
    accepted: bool
    min_quality_score: float
    min_semantic_score: float
    run_error: str
    run_blocker: dict[str, Any]
    provider_suspension: dict[str, Any]
    errors: list[str]
    stage: str
    task_context: str
    generation_duration_seconds: float
    coverage_before_report: dict[str, Any]
    source_kind: str
    docker_image: str
    timeout_seconds: int
    llm_timeout_seconds: int
    workflow_timeout_seconds: int
    coverage_available: bool
    coverage_saturated: bool
    coverage_status: str
    coverage_goal_met: bool
    best_candidate: dict[str, Any]
    unvalidated_candidate: dict[str, Any]
    scenario_dispositions: list[dict[str, Any]]
    candidate_fingerprints: list[str]
    stagnated: bool
    # Structured agent collaboration state for the generic workflow.
    analysis_plan: dict[str, Any]
    agent_traces: list[dict[str, Any]]
    iteration_history: list[dict[str, Any]]
    critic_feedback_structured: dict[str, Any]
    generation_mode: str
    llm_calls: int
    max_llm_calls: int
    # Runtime policy flags must be part of the LangGraph state schema or
    # invoke() silently drops them before agent nodes can observe them.
    tool_first_enabled: bool
    workflow_started_at: str
    workflow_elapsed_seconds: float
    workflow_session_completed_seconds: float
    project_fingerprint_sha256: str
    run_started_at: str
    final_test_suite: str
    # Explicit, human-readable collaboration aliases used in reports/UI.
    project_context: str
    project_structure: dict[str, Any]
    project_intelligence: dict[str, Any]
    project_intelligence_context: str
    source_analysis: dict[str, Any]
    test_plan: list[dict[str, Any]]
    existing_tests: str
    execution_results: dict[str, Any]
    detailed_failures: list[dict[str, Any]]
    coverage_metrics: dict[str, Any]
    mutation_results: dict[str, Any]
    generator_feedback: list[str]
    analyst_feedback: list[str]
    unresolved_issues: list[str]
    current_iteration: int
    maximum_iterations: int
    # Stable, auditable problem tasks routed between agent nodes.
    problem_ledger: list[dict[str, Any]]
    actionable_generator_targets: list[str]
    repair_attempt: int
    max_repair_attempts: int
    require_test_type_markers: bool
    mutation_testing: bool
    max_mutants: int
    mutation_compare_baseline: bool
    mutation_repair_targets: list[dict[str, Any]]
    # Evaluator-only SWE-bench regression oracle. These paths/results must
    # never be copied into agent prompts or project intelligence.
    benchmark_regression_project_path: str
    benchmark_regression_evidence: dict[str, Any]
    regression_detection_missing: bool
    max_generation_tokens: int
    max_repair_tokens: int
    # Per-role Ollama, prompt, context and generation budgets.
    agent_profiles: dict[str, Any]
