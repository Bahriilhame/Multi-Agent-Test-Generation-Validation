"""Central, version-controlled LLM prompt templates."""

import json


def build_analyst_prompt(
    *, project_name: str, source: str, existing_tests: str,
    uncovered: list[dict], baseline: dict, previous_plan: dict | None = None,
    iteration: int = 0, previous_execution: dict | None = None, critic_feedback: list[str] | None = None,
    project_intelligence: str = "",
) -> str:
    """Specialist prompt for producing an actionable, evidence-based test plan."""
    phase = "initial project analysis" if iteration == 0 else "iteration re-analysis"
    return f"""You are Analyst-Couverture, a senior Python QA analyst. Your single responsibility is to understand the supplied project evidence and create a prioritized, implementable test plan for the Generator-Tests agent. Do not write test code, edit source code, or claim behavior not supported by source, docs, or observed execution.

PHASE: {phase} (iteration {iteration + 1})
PROJECT: {project_name}
TOOLS/EVIDENCE AVAILABLE: source snapshot, Python AST summaries, pytest/JUnit baseline and current execution, coverage.py line/branch data. No shell or filesystem tool is available to you; use only the evidence below.

WORK: summarize modules and public functions/classes; inspect signatures, docstrings, conditions, exceptions, dependencies and test setup; distinguish documented/visible behavior from uncertainty; identify uncovered lines/branches, edge cases and exception scenarios; avoid duplicating existing tests; prioritize scenarios the generator can implement. Every scenario must have a precise target, input description, expected behavior, priority, category, and evidence. If the source is incomplete or the expected behavior is unknown, explicitly say so rather than inventing an oracle.

OUTPUT: return one compact JSON object. Put `project_summary` and `test_plan` FIRST, before descriptive fields, so the actionable plan is not truncated. Then include modules_analysis, functions_analysis, existing_test_analysis, uncovered_lines, uncovered_branches, edge_cases, exception_scenarios, testing_priorities, recommended_test_cases, and dependencies_and_constraints. Each scenario uses scenario_id, description, target, inputs, expected_behavior, priority (critical/high/medium/low), evidence, category (normal/boundary/invalid/exception/branch/regression/other), test_type (unit or integration), component, dependencies (array), and mocking_strategy. Choose integration only when the scenario exercises a real interaction between project components (for example route→service, service→repository, or module A→module B); otherwise choose unit. Prefer at most 4 concise, ranked scenarios. Do not repeat source inventories already provided.

DETERMINISTIC AST INVENTORY (use as index; do not rediscover names/signatures):
{json.dumps(_compact_static_inventory(source), ensure_ascii=False, separators=(',', ':'))}

SOURCE EXCERPTS FOR BEHAVIORAL REASONING:
{source[:4200]}

EXISTING TESTS AND FIXTURE CONTEXT:
{existing_tests[:1300]}

BASELINE RESULT:
{json.dumps(baseline or {}, ensure_ascii=False)[:1200]}

CURRENT ITERATION EXECUTION:
{json.dumps(previous_execution or {}, ensure_ascii=False)[:2200]}

UNCOVERED COVERAGE DETAILS:
{_compact_uncovered(uncovered, max_chars=1100)}

DETERMINISTIC PROJECT INTELLIGENCE (facts are labeled; do not promote uncertainty into a contract):
{project_intelligence[:5000]}

PREVIOUS PLAN (preserve completed useful work; reprioritize only from new evidence):
{json.dumps(previous_plan or {}, ensure_ascii=False)[:1000]}

CRITIC FEEDBACK FOR ANALYST (only use to reprioritize scenarios; do not repair project code):
{json.dumps(critic_feedback or [], ensure_ascii=False)[:500]}
"""


def _compact_static_inventory(source: str) -> list[dict[str, str]]:
    """Summarize source declarations from the already-produced Python snapshot."""
    try:
        import ast
        import re

        files = re.findall(r"# Source: ([^\n]+)\n```python\n(.*?)\n```", source, re.DOTALL)
        inventory = []
        for filename, code in files[:20]:
            try:
                tree = ast.parse(code)
            except SyntaxError:
                continue
            declarations = []
            imports = [ast.unparse(node) for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    signature = ""
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        args = [arg.arg for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)]
                        signature = f"({', '.join(args)})"
                    doc_lines = (ast.get_docstring(node) or "").splitlines()
                    doc = doc_lines[0][:100] if doc_lines else ""
                    methods = [child.name for child in node.body if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and not child.name.startswith("_")] if isinstance(node, ast.ClassDef) else []
                    detail = f"{node.name}{signature}" + (f" methods={methods}" if methods else "") + (f" — {doc}" if doc else "")
                    declarations.append(detail)
            if declarations:
                inventory.append({"module": filename, "imports": imports[:24], "declarations": declarations[:24]})
        return inventory
    except Exception:
        return []


def _compact_uncovered(uncovered: list[dict], *, max_chars: int = 1500) -> str:
    """Keep the highest priority coverage facts within a small prompt budget."""
    selected = []
    for item in uncovered[:12]:
        functions = [
            {
                "name": str(function.get("name", ""))[:100],
                "missing_lines": function.get("missing_lines", [])[:8],
                "missing_branches": function.get("missing_branches", [])[:5],
            }
            for function in item.get("functions", [])[:3]
        ]
        compact = {
            "file": str(item.get("file", ""))[:160],
            "missing_lines": item.get("missing_lines", [])[:12],
            "missing_branches": item.get("missing_branches", [])[:8],
            "functions": functions,
        }
        if len(json.dumps(selected + [compact], ensure_ascii=False)) > max_chars:
            break
        selected.append(compact)
    return json.dumps(selected, ensure_ascii=False, separators=(",", ":"))


def build_generic_generation_prompt(
    *, source: str, uncovered: list[dict], existing_tests: str,
    existing_test_names: list[str] | None = None, feedback: str, task_context: str,
    existing_fixture_names: list[str] | None = None, baseline_diagnostics: str = "",
    repair_targets: list[str] | None = None,
    passing_generated_tests: list[str] | None = None,
    analysis_plan: dict | None = None,
    project_intelligence: str = "",
    iteration: int = 0,
    generation_mode: str | None = None,
    full_suite_repair: bool = False,
) -> str:
    repair_mode = bool(repair_targets)
    full_suite_repair = full_suite_repair or (generation_mode == "FAILURE_REPAIR" and not repair_targets)
    generation_mode = generation_mode or ("FAILURE_REPAIR" if repair_mode else "INITIAL_GENERATION" if iteration == 0 else "COVERAGE_IMPROVEMENT")
    task = (
        "Generate a complete corrected replacement pytest module, including corrected imports/fixtures and replacement tests, because the prior generated module failed collection or setup. Do not preserve code that caused collection failure."
        if full_suite_repair
        else
        "Generate only corrected replacement pytest functions for these targeted tests: "
        + ", ".join(repair_targets or [])
        + ". Successful generated tests are kept by the workflow; do not regenerate or rename them."
        if repair_mode
        else "Generate 2-4 concise additional pytest tests using the project’s actual test fixtures and the analyst plan."
    )
    return f"""You are Generator-Tests, a senior Python test engineer responsible for producing and repairing only generated pytest tests. This is iteration {iteration + 1}; mode={generation_mode}. You collaborate with Analyst-Couverture, Exécuteur-Validation and Critique-Pertinence through the structured evidence below.
ROLE AND DECISION RULES: implement prioritized scenarios from the analyst plan; use execution tracebacks to distinguish a broken test/import/data setup from a source/environment defect; never weaken an assertion merely to pass, delete a meaningful failing test, or edit application code. Treat the supplied existing test source and conftest as executable project-specific examples: reuse their fixture setup, database persistence pattern, CSRF/session helpers, route names, request fields and observed status-code conventions. Never invent model methods, endpoint paths, response strings or expected status codes. Avoid imports used only for type annotations; pytest fixture arguments need no FlaskClient import or type annotation. When correcting a failure, make the smallest evidence-backed change and retain all passing tests. If expected behavior is uncertain, avoid inventing an oracle and state the uncertainty in a Python comment only when needed. If the source appears broken, generate independent tests only when their imports/setup are valid; let the critic/report expose the source defect. Every generated function must have exactly one explicit marker: `@pytest.mark.smarttest_unit` or `@pytest.mark.smarttest_integration`, matching its analyst scenario. Unit tests isolate one component; integration tests exercise at least two real project components through their actual boundary. Keep integration dependencies local/isolated and do not contact production services.
{task}
Return only Python test code, under 600 tokens. Available tools used by the system around your work are project AST/import inspection, syntax/name validation, pytest in isolated Docker, and recorded coverage/JUnit output. You have no direct shell, Docker, filesystem-write, network, or production-code editing tool. On retries, address every named failure/critic target, preserve successful tests, explain assertions through concrete expected outputs/exceptions, and avoid repeating the same defective operation. Successful non-targeted generated tests are retained automatically: {", ".join((passing_generated_tests or [])[:20]) or "none yet"}. Do not copy fixtures from existing test modules into this separate generated module; include every import for fixtures you define. Use deterministic data. Avoid duplicate names and behaviors.

Existing tests (avoid duplicating covered behaviors):
Existing test function names (never repeat these): {", ".join((existing_test_names or [])[:100])}
Reusable pytest fixtures from the project (use these; never redefine or shadow them): {", ".join((existing_fixture_names or [])[:50]) or "none discovered"}
Fixture visibility is resolved for the generated module at `tests/smarttest_generated`. Fixtures defined only inside another test module are not reusable from this generated module. If fixture availability is uncertain, avoid depending on it and use a self-contained isolated setup.
Deterministic project inventory and visibility facts:
{project_intelligence[:3500]}
{existing_tests[:4500]}
Baseline failures from pre-existing tests (diagnostic only; never copy, repair, or reproduce them as generated tests):
{baseline_diagnostics[:800] or "none"}
Uncovered source lines/functions (coverage is not a behavior specification):
{_compact_uncovered(uncovered, max_chars=900)}
Critic feedback to address on this iteration:
{feedback[:1100]}
Validated analyst plan (highest priority first; source evidence remains authoritative):
{json.dumps(analysis_plan or {}, ensure_ascii=False)[:1800]}
Issue/task context (if supplied; source code remains authoritative for visible behavior):
{task_context[:300]}
Source context:
{source[:1500]}
"""


def build_generic_critic_prompt(*, source: str, task_context: str, tests: str, execution: dict | None = None, analysis_plan: dict | None = None, iteration: int = 0, history: list[dict] | None = None, project_intelligence: str = "", require_test_markers: bool = True, context_limits: dict | None = None) -> str:
    limits = {"source": 2_200, "task": 1_200, "tests": 3_000, "execution": 2_500, "intelligence": 1_000, "history": 600} | (context_limits or {})
    marker_instruction = (
        "Check that every generated test has an explicit unit/integration marker and that the label matches the observed boundary: unit isolates one component; integration exercises an actual interaction between project components."
        if require_test_markers else
        "Do not require unit/integration pytest markers for this benchmark candidate; assess its behavior and assertions independently of SmartTest-AI UI labeling."
    )
    return f"""You are Critique-Pertinence, a senior independent QA reviewer. Your responsibility is to diagnose and improve the suite, not merely accept/reject it. This is iteration {iteration + 1}. Review code, plan, full execution evidence, optional mutation results and prior changes. Classify each issue as test defect, source defect, environment/dependency defect, or unresolved contract. Preserve passing tests; give the generator exact names/evidence/fixes. Tell the analyst which gaps remain. Never recommend altering production code to make a test pass. {marker_instruction} Passing pytest and increased coverage do not by themselves prove the classification or relevance.
Return only compact JSON matching this schema (all keys required):
{{"dimensions":{{"contract":0,"assertions":0,"edge_cases":0,"independence":0}},"dimension_justifications":{{"contract":"brief evidence-based reason","assertions":"brief evidence-based reason","edge_cases":"brief evidence-based reason","independence":"brief evidence-based reason"}},"issues":[{{"test_name":"exact test function name or test suite/pytest collection","severity":"critical|major|minor","category":"test_defect|source_defect|environment_defect|contract_uncertainty","evidence":"exact non-empty substring from test code or execution evidence","reason":"short factual issue","suggestion":"short fix"}}],"summary":"short summary","feedback_for_generator":["actionable instruction"],"feedback_for_analyst":["remaining target"],"next_iteration_strategy":"one directive"}}
Each dimension is an integer 0-25 and needs one concise evidence-based entry in `dimension_justifications`. Python computes the global semantic score as their sum, out of 100; never return a global score. For a generally sound suite, scores should usually be 18-25 per dimension; do not use very low scores for a localized improvement. For every dimension below 10, identify the exact absent behavior or concrete defect in `issues`; do not assign a low number without a checkable explanation. `independence` measures demonstrated shared mutable state or test-order dependence only: score it near 25 when every test creates/receives its own fixtures and no cross-test dependency is visible; score it 0 only with direct evidence of coupling. If fixture scope or runtime isolation is unknown, state uncertainty rather than assume tests are coupled. Report at most three grounded issues. Keep reasons/suggestions brief. When no individual test was collected, classify the exact collection/source/environment failure using `test_name` = `test suite` or `pytest collection`. Existing project tests are immutable: if their failure is not caused by a generated test, use `test_name` = `test suite`, classify the evidence as source/environment/contract uncertainty, and never ask the generator to edit or reproduce that test. Never ask for generated tests to copy or include an existing/reference test. `feedback_for_generator` may contain only actions for tests in GENERATED TESTS or a generation-validation error; leave it empty for baseline-only defects. `feedback_for_analyst` may contain only coverage/scenario planning actions. Every issue must cite an exact substring from the test code or execution evidence. If alleging an incorrect expected value, quote the exact assertion, identify the corresponding source return/contract expression, show the evaluated result for its inputs, then check that the proposed replacement equals that result. If any step is unavailable, classify as `contract_uncertainty`, use low confidence, and do not send a generator repair. Never infer incorrectness merely from a passing/failing result or sign intuition. Classify optional coverage improvements as `minor`; do not frame them as defects. Do not claim a scenario is absent if it is present in generated or existing tests. Passing pytest is not sufficient evidence of relevance. If mutation results are present, inspect surviving mutants and recommend only evidence-backed tests that could distinguish their behavior; do not modify the source to kill a mutant.

SOURCE:
{source[:limits['source']]}

ISSUE CONTEXT:
{task_context[:limits['task']]}

GENERATED TESTS:
{tests[:limits['tests']]}

ANALYST PLAN:
{json.dumps(analysis_plan or {}, ensure_ascii=False)[:1800]}

DETERMINISTIC PROJECT INTELLIGENCE (visible fixtures, symbols, branches and uncertainty):
{project_intelligence[:limits['intelligence']]}

COMPLETE OBJECTIVE EXECUTION EVIDENCE (JUnit, collection, failures, environment and coverage):
{json.dumps(execution or {}, ensure_ascii=False)[:limits['execution']]}

PRIOR ITERATION RESULTS AND RESOLVED/UNRESOLVED ISSUES:
{json.dumps(history or [], ensure_ascii=False)[:limits['history']]}

For every issue, provide `category` in addition to schema fields when possible: test_defect, source_defect, environment_defect, or contract_uncertainty. Also return `feedback_for_generator` (actionable strings), `feedback_for_analyst` (remaining targets), and `next_iteration_strategy` (one short directive). When pytest failed or collection produced zero tests, prioritize fixing/classifying that exact blocker; do not pretend the tests were executed.
"""
