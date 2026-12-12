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
    except (OSError, UnicodeError, SyntaxError, ValueError):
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
        else "Generate the smallest complete set of pytest tests justified by the prioritized analyst plan, using the project’s actual fixtures when relevant. Do not impose a test count or invent an oracle."
    )
    return f"""You are Generator-Tests, a senior Python test engineer responsible for producing and repairing only generated pytest tests. This is iteration {iteration + 1}; mode={generation_mode}. You collaborate with Analyst-Couverture, Exécuteur-Validation and Critique-Pertinence through the structured evidence below.
ROLE AND DECISION RULES: implement prioritized scenarios from the analyst plan; use execution tracebacks to distinguish a broken test/import/data setup from a source/environment defect; never weaken an assertion merely to pass, delete a meaningful failing test, or edit application code. Treat supplied tests, conftest and project intelligence only as project-specific evidence: reuse a fixture or setup pattern only when it is visible and applicable to the target. Never assume a web framework, database, route, protocol, model method, request field, response string or status code unless project evidence establishes it. Never import an AST declaration marked `nested_helper`; test its enclosing public callable and reach the helper through that boundary. Avoid imports used only for type annotations; fixture arguments do not need type-only imports. When correcting a failure, make the smallest evidence-backed change and retain all passing tests. If expected behavior is uncertain, avoid inventing an oracle and state the uncertainty only when needed. If the source appears broken, generate independent tests only when imports/setup are valid; let the critic/report expose the source defect. Every generated function must have exactly one explicit marker: `@pytest.mark.smarttest_unit` or `@pytest.mark.smarttest_integration`, matching its analyst scenario. Unit tests isolate one component; integration tests exercise at least two real project components through their actual boundary. Keep integration dependencies local/isolated and do not contact production services.
{task}
Return only Python test code, under 600 tokens. The system checks AST/imports, pytest and coverage in isolation; you have no shell, filesystem, network or source-editing tool. On repair, address named targets, retain passing tests and use concrete oracles. Retained tests: {", ".join((passing_generated_tests or [])[:20]) or "none yet"}. Request visible fixtures by name; define/import only fixtures you create. Use deterministic inputs and avoid duplicate names or behaviors.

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
The complete, compact, prioritized Analyst scenario checklist and visible fixture definitions are supplied at the end of this prompt. Treat each entry as addressed, behaviorally validated, or explicitly deferred with its oracle uncertainty; do not silently omit entries.
Issue/task context (if supplied; source code remains authoritative for visible behavior):
{task_context[:300]}
Source context:
{source[:1500]}
"""


def build_generic_critic_prompt(*, source: str, task_context: str, tests: str, execution: dict | None = None, analysis_plan: dict | None = None, iteration: int = 0, history: list[dict] | None = None, project_intelligence: str = "", require_test_markers: bool = True, context_limits: dict | None = None) -> str:
    limits = {"source": 1_400, "task": 900, "tests": 1_800, "execution": 1_400, "intelligence": 650, "history": 350} | (context_limits or {})
    marker_instruction = (
        "Check that every generated test has an explicit unit/integration marker and that the label matches the observed boundary: unit isolates one component; integration exercises an actual interaction between project components."
        if require_test_markers else
        "Do not require unit/integration pytest markers for this benchmark candidate; assess its behavior and assertions independently of SmartTest-AI UI labeling."
    )
    return f"""You are Critique-Pertinence, a senior independent QA reviewer. Your responsibility is to diagnose and improve the suite, not merely accept/reject it. This is iteration {iteration + 1}. Review code, plan, full execution evidence, optional mutation results and prior changes. Classify each issue as test defect, source defect, environment/dependency defect, or unresolved contract. Preserve passing tests; give the generator exact names/evidence/fixes. Tell the analyst which gaps remain. Never recommend altering production code to make a test pass. {marker_instruction} Passing pytest and increased coverage do not by themselves prove the classification or relevance.
Return compact JSON matching this schema (all keys required; maximum two issues and one feedback item per recipient):
{{"dimensions":{{"contract":0,"assertions":0,"edge_cases":0,"independence":0}},"dimension_justifications":{{"contract":"brief evidence-based reason","assertions":"brief evidence-based reason","edge_cases":"brief evidence-based reason","independence":"brief evidence-based reason"}},"issues":[{{"test_name":"exact generated test name or `test suite`/`pytest collection`/`environment`; source callable allowed only for source_defect","severity":"critical|major|minor","category":"test_defect|source_defect|environment_defect|contract_uncertainty","evidence":"only exact code/source excerpt or execution JSON field/value; no explanatory prose","reason":"short factual issue","suggestion":"short fix"}}],"summary":"short summary","feedback_for_generator":["actionable instruction"],"feedback_for_analyst":["remaining target"],"next_iteration_strategy":"one directive"}}
Each dimension is an integer 0-25 with one evidence-based justification of at most one sentence. Python computes the semantic score as their sum; never return a global score. Calibrate consistently: 0-5 means a specific serious gap; 6-12 a material but bounded gap; 13-19 partial evidence; 20-25 substantial support from supplied evidence. The justification must agree with the value. Evaluate the generated suite's incremental contribution relative to visible/reference tests; do not call behavior missing when an existing test demonstrably exercises it. Keep uncovered branches distinct from functional requirements. A source-defect claim must cite exact source text and explain a requirement visible in source/task/tests; do not infer an output type, protocol or edge-case contract from a coding idiom alone. If the contract is not explicit, classify it as `contract_uncertainty`, never as a confirmed defect. `independence` concerns demonstrated shared state/order dependence; unknown fixture scope is uncertainty, not a defect. Return at most two grounded issues, one concise actionable feedback item per recipient. Existing/reference tests are immutable and must not be requested as generated tests. Every issue cites only an exact substring from generated test/source code or execution evidence. For JSON evidence, quote just the exact field/value, without explanatory prose. For an incorrect expected value, quote the assertion and show source/contract evidence for its actual expected result; otherwise classify it as `contract_uncertainty` and do not route repair. Passing/failing alone does not prove relevance. Optional coverage improvements are minor, not defects. Use surviving mutants only when a concrete assertion can distinguish them; never alter source code.

SOURCE:
{source[:limits['source']]}

ISSUE CONTEXT:
{task_context[:limits['task']]}

GENERATED TESTS:
{tests[:limits['tests']]}

ANALYST PLAN:
{json.dumps(analysis_plan or {}, ensure_ascii=False)[:700]}

DETERMINISTIC PROJECT INTELLIGENCE (visible fixtures, symbols, branches and uncertainty):
{project_intelligence[:limits['intelligence']]}

COMPLETE OBJECTIVE EXECUTION EVIDENCE (JUnit, collection, failures, environment and coverage):
{json.dumps(execution or {}, ensure_ascii=False)[:limits['execution']]}

PRIOR ITERATION RESULTS AND RESOLVED/UNRESOLVED ISSUES:
{json.dumps(history or [], ensure_ascii=False)[:limits['history']]}

When pytest failed or collection produced zero tests, classify that exact blocker; do not claim unexecuted tests passed. `technical_score` and `global_score` are computed outside this response.
"""
