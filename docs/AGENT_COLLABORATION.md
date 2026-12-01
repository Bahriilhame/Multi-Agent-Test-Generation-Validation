# SmartTest-AI agent collaboration

## Runtime entry points

`platform_cli.py` and Streamlit use `graph.generic_workflow.build_generic_workflow()`. The historical `graph.workflow.build_workflow()` entry point delegates to the same graph so `main.py` no longer has a separate one-pass pipeline.

The generic graph is:

```text
analyze project + run baseline
  -> Analyst-Couverture (plan)
  -> Générateur-Tests
  -> Exécuteur-Validation (Docker, pytest, JUnit, coverage.py)
  -> Critique-Pertinence
  -> targeted repair -> Générateur-Tests -> Exécuteur-Validation -> Critique-Pertinence
  -> bounded outer retry -> Analyst-Couverture (refresh plan) -> Générateur-Tests ...
  -> finalize
```

The critic routes generated-test execution failures and named critic repair findings through a bounded number of targeted repair cycles in the same iteration (`--repair-attempts`, default 2, allowed 0–5). It then uses acceptance, repeated-candidate stagnation, the iteration bound, the LLM-call bound, or a blocking workflow error to decide whether to stop or replan. Passing generated tests are retained; each repair has separate prompt, suite and Docker artifacts. The best evaluated candidate is ranked by test success, generated-test pass rate, line coverage, branch coverage, then critic score. An unexecuted candidate is never the best evaluated candidate.

## Agent roles and tools

| Agent | Owns | Tools/evidence | Contract |
|---|---|---|---|
| Analyst-Couverture | Source-backed project summary, function/branch analysis, prioritized scenarios; reruns after each critic result | Project detection, Python AST, source/test/config snapshot, baseline and current coverage/JUnit, Ollama JSON planning with deterministic AST fallback | `ProjectAnalysis` and `TestScenario` in `tools/agent_contracts.py` |
| Générateur-Tests | Generated test files only; initial generation, self-repair, targeted repair, quality or coverage improvement | Ollama code generation, project module/export index, pytest fixture and existing-test context, AST/symtable validation | `GeneratedSuite` plus a validated Python test module |
| Exécuteur-Validation | Actual pytest outcomes, failure classification, logs and coverage | Dependency manifests, isolated Docker runner, pytest, exact-file JUnit classification, coverage.py | `ExecutionResult`; each repair attempt has separate logs and coverage |
| Critique-Pertinence | Grounded test-quality findings, issue ownership and routing | AST assertions, baseline/current JUnit signatures, source, test plan, coverage history, Ollama JSON review/repair | `CriticAssessment`; issues are evidence-grounded and converted into persistent `ProblemTask`s |

The validator is intentionally deterministic: it executes tools and reports evidence instead of asking an LLM to interpret process output. The critic then reviews that evidence. This avoids a language model inventing test counts or tracebacks.

## Prompt implementations

Prompts are built and used at runtime in `tools/prompt_templates.py`:

- `build_analyst_prompt`: project/iteration context, actual tests and baseline, current uncovered code and prior plan; requests the structured plan schema.
- `build_generic_generation_prompt`: generation mode, plan, previous tests, passing tests, repair targets, current errors and critic instructions; requests only Python code.
- `build_generic_critic_prompt`: source, plan, generated code, full execution evidence and iteration history; requests a score, grounded issues, generator/analyst feedback and a next-iteration directive.

Each actual prompt and response is written to `run_dir/prompts/`. The run report points to this directory. There is no made-up agent conversation: `events.jsonl` and `agent_traces.jsonl` record the inputs, tools, actions, output summary and handoff emitted by the runtime nodes.

## Shared state and validation

`graph/state.py` holds the graph state. Main collaboration fields are `project_context`, `project_structure`, `source_analysis`, `test_plan`, `existing_tests`, `generated_tests`, `execution_results`, `detailed_failures`, `coverage_metrics`, `critic_feedback`, `generator_feedback`, `analyst_feedback`, `iteration_history`, `unresolved_issues`, `final_test_suite` and `final_report`. Legacy generic aliases remain for compatibility with the existing nodes and report readers.

The Pydantic contracts are `ProjectAnalysis`, `TestScenario`, `GeneratedSuite`, `ExecutionResult`, `CriticAssessment`, `AgentTrace` and `ProblemTask`. Critic issues must refer to a discovered test or a suite-level collection/environment issue and cite exact code or execution evidence. `problem_ledger.json` preserves IDs, categories, owner, diagnostic, context, action, attempt count, status and verification across iterations. An execution failure can be verified by a later passing execution; a semantic critic finding remains open while the same finding is still reported, even if pytest passes, and closes only after a later critic pass clears it while the test passes. The original project is copied into Docker read-only; generated artifacts and run reports are written under the run directory.

## Decision rules and convergence

- Pytest failures, errors, collection failures and environment failures reach the critic even if zero individual tests ran.
- Existing-suite baseline failures are passed as compact diagnostic context; they do not switch the first generation into repair mode or get routed as generated-test targets. On retries, only generated-suite failures and generated-module collection problems become generator repair context.
- Discovered project fixtures are included in the generator prompt and generated fixtures cannot shadow them, so an isolated generated module cannot silently replace the project's real `app`, `client` or auth fixtures.
- The generator receives the source of `conftest.py` and relevant existing test modules (selected from uncovered source modules) so repairs can follow actual fixture, database, CSRF and request conventions instead of guessing from test names.
- Critic free-text instructions are handed to the generator only when a grounded `test_defect` names an actual generated test. Baseline-only findings remain report diagnostics; raw critic responses and schema errors are persisted for audit.
- If the analyst or critic returns malformed JSON/schema, the workflow records the first output and makes one bounded schema repair call with the validation error and required shape; deterministic planning/critique remains the fallback.
- A generated-module collection failure is attributed by the unique candidate filename, not by a folder name shared with project tests. It marks a full-suite repair; the generator replaces that generated module instead of merging a broken import back into it.
- Named failed tests are replaced while passing tests are retained. Class test methods are merged by class so a failed `unittest.TestCase` method can actually be replaced.
- Reanalysis receives current line/branch coverage and prior execution/critic history before the next generation.
- Acceptance still requires successful execution, a nonempty suite, the minimum score, semantic review, no grounded critic blockers, no coverage regression and the coverage objective. Passing tests alone or line coverage alone cannot establish relevance.
- Default LLM budget is eight calls per configured iteration, allowing schema repairs plus a targeted generator/validator/critic cycle. The report records actual calls and the bound.
- When analysis or critique cannot reach Ollama, deterministic evidence is retained. Missing semantic review cannot yield `ACCEPTED`.
- Mutation testing is currently recorded as `not_run` by the generic workflow. Do not interpret a coverage increase or an LLM score as mutation evidence or proof of functional correctness.

## Controlled collaboration checks

`tests/test_generic_workflow.py` covers controlled scenarios, including repeated critic findings staying open after a passing pytest run and the bounded same-iteration repair limit:

| Scenario | Check |
|---|---|
| A. Incorrect test / collection blocker | Critic receives a real collection traceback; generator is asked to replace the broken module. A separate test replaces only a failed class method. |
| B. Coverage gap | Analyst receives the next iteration's uncovered branch and the previous plan/execution, then emits a validated prioritized scenario. |
| C. Passing but weak assertion | Critic identifies a named weak test; generator receives that target and the concrete correction while retaining unrelated passing tests. |
| D. Real source defect | Generation and Docker staging operate on run artifacts; tests ensure the source file stays unchanged, and the repair policy forbids production edits. |
| E. Environment failure | Validator identifies a missing package as an environment error and does not call it an assertion failure or silently rewrite the suite. |
| F. Project/generated test namespace collision | Candidate tests receive a per-run filename; JUnit counts project files named `test_generated.py` separately. |
| G. Baseline/source failure repeated by generated test | Matching exception signatures create a blocked source task and are excluded from generator repair targets. |
| H. Same-iteration correction | Graph routes actionable execution or critic findings through bounded generator/validator/critic cycles without rerunning the analyst or incrementing the outer iteration. |
| I. Invalid structured output and false-positive names | Analyst schema repair, critic schema repair, and symbol-table-aware local binding validation are regression-tested. |

Most are controlled regression checks with Ollama/Docker calls stubbed where appropriate. Two real runs on `experiments/controlled_projects/math_service` used `qwen2.5-coder:7b` and Docker. The first produced four passing existing/generated tests and coverage of 72.2% lines and 50% branches, but semantic critique rejected it. A later run reached 100% line and branch coverage and passed its generated tests, but the semantic critic returned contradictory findings about correct division expectations. The run was rejected; passing execution alone does not resolve semantic concerns. This exposed the need for ledger closure to depend on a subsequent critic pass, now covered by regression checks. Mutation testing and controlled baseline-versus-multi-agent comparisons remain separate/not integrated into generic runs.

## Run and inspect

```powershell
python platform_cli.py run . --iterations 3 --llm-timeout 600
pytest tests/test_generic_workflow.py -q
```

For any run, inspect `report.json`, `problem_ledger.json`, `iteration_history.json`, `agent_traces.jsonl`, `events.jsonl`, `prompts/`, and each `iteration-N[-repair-N]/logs/pytest-docker.txt` plus `pytest.xml`. The final evaluated suite is `generated_tests/test_generated_final.py`.

## Remaining evaluation boundary

The generic workflow currently uses the deterministic heuristic plus an LLM critic; it does not run `mutmut` or a controlled one-LLM-versus-multi-agent benchmark in each run. `experiments/run_mutation.py` is a separate checkout-specific experiment and does not evaluate a project's generated suite as part of a generic run. The existing HumanEval/MBPP experiment scripts are separate benchmark entry points and should not be described as a same-project, same-condition comparison unless the benchmark report explicitly matches those conditions. A generic LLM cannot prove an unknown behavioral oracle; tests whose expected behavior is unsupported by source or documentation must remain unresolved rather than being called correct.
